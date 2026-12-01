import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone

from .models import (
    Activity,
    ActivityRevision,
    AppraisalPeriod,
    AppraisalPolicy,
    AppraisalSubmission,
    AppraisalSubmissionSnapshot,
    AuditEvent,
)


def record_activity_revision(*, activity, actor=None, event_type, snapshot=None):
    revision_number = ActivityRevision.objects.filter(activity_id=activity.pk).count() + 1
    payload = snapshot or {
        field: getattr(activity, field)
        for field in [
            "id", "faculty_id", "category", "title", "description", "activity_date", "end_date",
            "organizer", "role_or_level", "authors", "journal_or_venue", "doi", "amount",
            "source", "verification_status", "reviewer_note", "created_at", "updated_at",
        ]
    }
    payload = json.loads(json.dumps(payload, cls=DjangoJSONEncoder))
    return ActivityRevision.objects.create(
        activity_id=activity.pk,
        revision_number=revision_number,
        event_type=event_type,
        snapshot=payload,
        actor=actor,
    )


def scan_uploaded_file(file_obj):
    scanner = getattr(settings, "MALWARE_SCANNER", "disabled").strip().lower()
    if scanner in {"", "disabled", "off", "none"}:
        return True

    file_obj.seek(0)
    payload = file_obj.read()
    file_obj.seek(0)
    if scanner == "clamd":
        host = getattr(settings, "CLAMD_HOST", "127.0.0.1")
        port = getattr(settings, "CLAMD_PORT", 3310)
        timeout = getattr(settings, "CLAMD_TIMEOUT", 5)
        try:
            with socket.create_connection((host, port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                sock.sendall(b"zPING\0")
                try:
                    ping = sock.recv(4096)
                except socket.timeout as exc:
                    raise RuntimeError("Clamd did not respond to a ping request.") from exc
                if b"PONG" not in ping and b"OK" not in ping:
                    raise RuntimeError("Clamd did not return a valid ping response.")
                sock.sendall(b"nINSTREAM\0")
                for start in range(0, len(payload), 1024):
                    chunk = payload[start:start + 1024]
                    sock.sendall(len(chunk).to_bytes(4, byteorder="big", signed=False) + chunk)
                sock.sendall(b"\x00\x00\x00\x00")
                response = b""
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    response += chunk
                    normalized_response = response.rstrip(b"\x00")
                    if (normalized_response.endswith(b"OK") or b"FOUND" in normalized_response
                            or b"ERROR" in normalized_response):
                        break
        except OSError as exc:
            raise RuntimeError("Clamd scan service is not reachable.") from exc
        text = response.decode("utf-8", errors="replace").upper()
        if "FOUND" in text:
            return False
        if "ERROR" in text:
            raise RuntimeError("Clamd scan reported an error.")
        if text.rstrip("\x00").endswith("OK"):
            return True
        raise RuntimeError("Clamd returned an unexpected scan response.")

    if scanner in {"clamscan", "clamav"}:
        binary = shutil.which("clamscan") or shutil.which("clamdscan")
        if binary is None:
            raise RuntimeError("No ClamAV client is installed or available on PATH.")
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            handle.write(payload)
            temp_path = handle.name
        try:
            result = subprocess.run(
                [binary, "--no-summary", "--infected", temp_path],
                capture_output=True,
                text=True,
                timeout=getattr(settings, "CLAMD_TIMEOUT", 5),
            )
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        raise RuntimeError("ClamAV scan reported an error.")

    raise RuntimeError(f"Unsupported malware scanner configuration: {scanner}")


def get_active_appraisal_period():
    """Deterministically returns the single active AppraisalPeriod, or None."""
    active_periods = list(
        AppraisalPeriod.objects.filter(is_active=True).order_by("-start_date", "-id")[:2]
    )
    if not active_periods:
        return None
    if len(active_periods) > 1:
        raise ValidationError(
            "Multiple active appraisal periods detected; contact an administrator."
        )
    return active_periods[0]


def get_approved_policy(period):
    if period is None:
        return None
    return (
        AppraisalPolicy.objects.filter(
            period=period, status=AppraisalPolicy.Status.APPROVED
        )
        .order_by("-version")
        .first()
    )


def calculate_appraisal(faculty, period=None, policy=None):
    if period is not None and policy is None:
        policy = get_approved_policy(period)
    activity_qs = Activity.objects.filter(
        faculty=faculty,
        verification_status=Activity.Verification.VERIFIED,
    )
    if period is not None:
        activity_qs = activity_qs.filter(
            activity_date__gte=period.start_date,
            activity_date__lte=period.end_date,
        )
    rows = []
    total = Decimal("0")
    for category, label in Activity.Category.choices:
        count = activity_qs.filter(category=category).count()
        rule = policy.rules.get(category, {}) if policy else {}
        points = Decimal(str(rule.get("points_per_item", 0)))
        subtotal = points * count
        cap = rule.get("max_points")
        if cap is not None:
            subtotal = min(subtotal, Decimal(str(cap)))
        total += subtotal
        rows.append(
            {
                "category": category,
                "label": label,
                "verified_count": count,
                "points_per_item": str(points),
                "subtotal": str(subtotal),
            }
        )
    return {
        "total_score": str(total),
        "breakdown": rows,
        "policy": {
            "configured": policy is not None,
            "name": policy.period.name if policy else None,
            "version": policy.version if policy else None,
        },
        "note": (
            "Only verified activities are included under the approved period-specific appraisal policy."
            if policy
            else "No approved appraisal policy is configured for this period. Scores are unavailable until an administrator approves a policy."
        ),
    }


def build_score_snapshot(faculty, period, policy=None, *, version_number=1):
    if period is not None and policy is None:
        policy = get_approved_policy(period)
    score_data = calculate_appraisal(faculty, period, policy)
    activity_qs = Activity.objects.filter(
        faculty=faculty,
        verification_status=Activity.Verification.VERIFIED,
    )
    if period is not None:
        activity_qs = activity_qs.filter(
            activity_date__gte=period.start_date,
            activity_date__lte=period.end_date,
        )
    verified_activities = list(
        activity_qs.order_by("id").values("id", "category", "title", "activity_date")
    )
    payload = {
        "version_number": version_number,
        "total_score": score_data["total_score"],
        "breakdown": score_data["breakdown"],
        "policy": {
            "id": policy.pk if policy else None,
            **score_data["policy"],
        },
        "verified_activity_ids": [item["id"] for item in verified_activities],
        "verified_activities": verified_activities,
        "captured_at": timezone.now().isoformat(),
    }
    return json.loads(json.dumps(payload, cls=DjangoJSONEncoder))


def recalculate_submission_score(submission):
    """Recalculates total_score for an editable appraisal submission only."""
    if submission.status not in AppraisalSubmission.EDITABLE_STATUSES:
        return submission
    policy = get_approved_policy(submission.period) or submission.policy
    score_data = calculate_appraisal(submission.faculty, submission.period, policy)
    new_total = Decimal(score_data["total_score"]).quantize(Decimal("0.01"))
    update_fields = []
    if submission.total_score != new_total:
        submission.total_score = new_total
        update_fields.append("total_score")
    if policy is not None and submission.policy_id != policy.pk:
        submission.policy = policy
        update_fields.append("policy")
    if update_fields:
        update_fields.append("updated_at")
        submission.save(update_fields=update_fields)
    return submission


def recalculate_editable_submissions(faculty, dates=None):
    """Recalculates editable appraisal submissions covering the affected activity dates."""
    if not faculty:
        return
    from django.db.models import Q

    qs = AppraisalSubmission.objects.filter(
        faculty=faculty,
        status__in=AppraisalSubmission.EDITABLE_STATUSES,
    ).select_related("period", "policy", "faculty")
    if dates is not None:
        valid_dates = [d for d in dates if d is not None]
        if not valid_dates:
            return
        date_filter = Q()
        for activity_date in valid_dates:
            date_filter |= Q(
                period__start_date__lte=activity_date,
                period__end_date__gte=activity_date,
            )
        qs = qs.filter(date_filter)
    for submission in qs:
        recalculate_submission_score(submission)


def recalculate_editable_submissions_for_period(period):
    """Recalculates editable appraisal submissions when a period's policy changes."""
    if period is None:
        return
    qs = AppraisalSubmission.objects.filter(
        period=period,
        status__in=AppraisalSubmission.EDITABLE_STATUSES,
    ).select_related("period", "policy", "faculty")
    for submission in qs:
        recalculate_submission_score(submission)


@transaction.atomic
def submit_or_resubmit_appraisal(*, faculty, period, policy, faculty_statement=None):
    """
    Submits or resubmits a faculty appraisal, saving an immutable score snapshot
    and locking the submission while preserving prior snapshots and review history.
    Returns (submission, created, submitted_ok).
    """
    from django.db.models import Max

    if period is None or not period.is_active:
        raise ValidationError(
            "Submissions are only allowed for the currently active appraisal period."
        )
    if (
        policy is None
        or policy.period_id != period.pk
        or policy.status != AppraisalPolicy.Status.APPROVED
    ):
        raise ValidationError(
            "An approved appraisal policy for the active period is required."
        )

    submission = (
        AppraisalSubmission.objects.select_for_update()
        .filter(faculty=faculty, period=period)
        .first()
    )
    if submission is not None and submission.status not in AppraisalSubmission.EDITABLE_STATUSES:
        return submission, False, False

    created = submission is None
    next_version = (
        1
        if created
        else (submission.snapshots.aggregate(max_v=Max("version_number"))["max_v"] or 0) + 1
    )
    snapshot_payload = build_score_snapshot(
        faculty,
        period,
        policy,
        version_number=next_version,
    )
    total_decimal = Decimal(snapshot_payload["total_score"]).quantize(Decimal("0.01"))

    if created:
        statement = faculty_statement if faculty_statement is not None else ""
        submission = AppraisalSubmission.objects.create(
            faculty=faculty,
            period=period,
            policy=policy,
            status=AppraisalSubmission.Status.SUBMITTED,
            total_score=total_decimal,
            score_snapshot=snapshot_payload,
            faculty_statement=statement,
        )
    else:
        statement = (
            faculty_statement
            if faculty_statement is not None
            else submission.faculty_statement
        )
        submission.policy = policy
        submission.total_score = total_decimal
        submission.score_snapshot = snapshot_payload
        submission.faculty_statement = statement
        submission.status = AppraisalSubmission.Status.SUBMITTED
        submission.save()

    AppraisalSubmissionSnapshot.objects.create(
        submission=submission,
        version_number=next_version,
        policy=policy,
        total_score=total_decimal,
        score_snapshot=snapshot_payload,
        faculty_statement=submission.faculty_statement,
        submitted_by=faculty,
    )
    return submission, created, True


@transaction.atomic
def record_audit_event(*, actor, event_type, instance, details=None):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [731942018])
    previous = AuditEvent.objects.select_for_update().order_by("-id").first()
    previous_hash = previous.entry_hash if previous else ""
    created_at = timezone.now()
    payload = {
        "actor_id": actor.pk if actor else None,
        "event_type": event_type,
        "object_type": instance._meta.label,
        "object_id": str(instance.pk),
        "details": details or {},
        "previous_hash": previous_hash,
        "created_at": created_at.isoformat(),
    }
    entry_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    return AuditEvent.objects.create(
        actor=actor,
        event_type=event_type,
        object_type=instance._meta.label,
        object_id=str(instance.pk),
        details=details or {},
        previous_hash=previous_hash,
        entry_hash=entry_hash,
        created_at=created_at,
    )


def verify_audit_chain():
    previous_hash = ""
    for event in AuditEvent.objects.order_by("id").iterator():
        payload = {
            "actor_id": event.actor_id,
            "event_type": event.event_type,
            "object_type": event.object_type,
            "object_id": event.object_id,
            "details": event.details,
            "previous_hash": previous_hash,
            "created_at": event.created_at.isoformat(),
        }
        expected = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()
        if event.previous_hash != previous_hash or event.entry_hash != expected:
            return False
        previous_hash = event.entry_hash
    return True
