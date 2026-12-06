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
from django.db.models import Q
from django.utils import timezone

from .models import (
    Activity,
    ActivityRevision,
    AppraisalCriterion,
    AppraisalPeriod,
    AppraisalPolicy,
    AppraisalSubmission,
    AppraisalSubmissionSnapshot,
    AuditEvent,
    PREDEFINED_CATEGORY_LABELS,
    format_category_label,
    validate_policy_rules,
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


def get_effective_policy(period):
    """
    Single shared resolver for a period's effective approved policy.
    Strictly scoped to the given AppraisalPeriod; never reuses policies from other periods.
    """
    if period is None:
        return None
    active = (
        AppraisalPolicy.objects.filter(
            period=period,
            status=AppraisalPolicy.Status.APPROVED,
            is_active=True,
        )
        .order_by("-version", "-id")
        .first()
    )
    if active is not None:
        return active
    return (
        AppraisalPolicy.objects.filter(
            period=period,
            status=AppraisalPolicy.Status.APPROVED,
            superseded_at__isnull=True,
        )
        .order_by("-version", "-id")
        .first()
    )


get_approved_policy = get_effective_policy


def synchronize_period_effective_policy(period, *, now=None):
    """
    Reconcile a period's approved policies inside a transaction so at most one
    approved policy is active and all others for that period are superseded.
    Does not create drafts or borrow policies from other periods.
    """
    if period is None:
        return None
    now = now or timezone.now()
    approved = list(
        AppraisalPolicy.objects.select_for_update()
        .filter(period=period, status=AppraisalPolicy.Status.APPROVED)
        .order_by("-is_active", "-version", "-id")
    )
    if not approved:
        return None

    effective = next((p for p in approved if p.is_active), None)
    if effective is None:
        effective = next((p for p in approved if p.superseded_at is None), None)
    if effective is None:
        return None

    other_ids = [
        p.pk
        for p in approved
        if p.pk != effective.pk and (p.is_active or p.superseded_at is None)
    ]
    if other_ids:
        AppraisalPolicy.objects.filter(pk__in=other_ids).update(
            is_active=False,
            superseded_at=now,
            superseded_by=effective,
        )

    updates = {}
    if not effective.is_active:
        updates["is_active"] = True
    if effective.superseded_at is not None:
        updates["superseded_at"] = None
    if effective.superseded_by_id is not None:
        updates["superseded_by"] = None
    if period.is_active and effective.activated_at is None:
        updates["activated_at"] = now
    if updates:
        AppraisalPolicy.objects.filter(pk=effective.pk).update(**updates)
        effective.refresh_from_db()

    return effective


@transaction.atomic
def activate_appraisal_period(*, period_id, actor):
    """
    Atomically activates an AppraisalPeriod, deactivates any previously active period,
    resolves/synchronizes the period's effective approved policy without creating drafts
    or borrowing from other periods, and recalculates editable submissions for that period.
    Returns (period, effective_policy, already_active).
    """
    locked_periods = list(AppraisalPeriod.objects.select_for_update().order_by("pk"))
    period = next((p for p in locked_periods if p.pk == period_id), None)
    if period is None:
        raise AppraisalPeriod.DoesNotExist(f"AppraisalPeriod {period_id} does not exist.")
    if period.is_archived:
        raise ValidationError("Archived appraisal periods cannot be activated.")

    other_active_ids = [p.pk for p in locked_periods if p.is_active and p.pk != period.pk]
    now = timezone.now()

    if period.is_active and not other_active_ids:
        effective = synchronize_period_effective_policy(period, now=now)
        return period, effective, True

    if other_active_ids:
        AppraisalPeriod.objects.filter(pk__in=other_active_ids).update(is_active=False)

    AppraisalPeriod.objects.filter(pk=period.pk).update(is_active=True)
    period.refresh_from_db()

    effective = synchronize_period_effective_policy(period, now=now)
    if effective is not None:
        recalculate_editable_submissions_for_period(period)

    record_audit_event(
        actor=actor,
        event_type="appraisal_period_activated",
        instance=period,
        details={
            "is_active": True,
            "previous_active_period_ids": other_active_ids,
            "effective_policy_id": effective.pk if effective else None,
            "effective_policy_version": effective.version if effective else None,
            "has_effective_policy": effective is not None,
        },
    )
    return period, effective, False


@transaction.atomic
def delete_or_archive_appraisal_period(
    *,
    period_id,
    actor,
    replacement_period_id=None,
    confirm_no_active_period=False,
):
    """
    Permanently delete unused appraisal periods, or safely archive periods referenced by
    existing submissions or policies so historical records remain intact. If deleting or
    archiving the active period, requires either a replacement non-archived period or
    explicit confirmation that no period will remain active.
    """
    locked_periods = list(AppraisalPeriod.objects.select_for_update().order_by("pk"))
    period = next((p for p in locked_periods if p.pk == period_id), None)
    if period is None:
        raise AppraisalPeriod.DoesNotExist(f"AppraisalPeriod {period_id} does not exist.")

    was_active = bool(period.is_active)
    submission_count = AppraisalSubmission.objects.filter(period=period).count()
    policy_count = AppraisalPolicy.objects.filter(period=period).count()
    is_referenced = submission_count > 0 or policy_count > 0

    if period.is_archived and is_referenced:
        raise ValidationError(
            "This appraisal period is already archived because existing submissions or policies reference it."
        )

    replacement = None
    if replacement_period_id not in (None, ""):
        try:
            rep_pk = int(replacement_period_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Invalid replacement appraisal period identifier.") from exc
        replacement = next(
            (p for p in locked_periods if p.pk == rep_pk and p.pk != period.pk and not p.is_archived),
            None,
        )
        if replacement is None:
            raise ValidationError(
                "Replacement period must be another non-archived appraisal period."
            )

    if was_active and replacement is None and not confirm_no_active_period:
        raise ValidationError(
            "Deleting or archiving the active appraisal period requires selecting a replacement period or confirming that no period will remain active."
        )

    now = timezone.now()
    period_pk = period.pk
    period_name = period.name

    if is_referenced:
        AppraisalPeriod.objects.filter(pk=period_pk).update(
            is_archived=True,
            archived_at=period.archived_at or now,
            is_active=False,
        )
        action = "archived"
        detail = (
            f'Appraisal period "{period_name}" was archived because existing submissions or policies reference it.'
        )
        event_type = "appraisal_period_archived"
    else:
        if was_active:
            AppraisalPeriod.objects.filter(pk=period_pk).update(is_active=False)
        record_audit_event(
            actor=actor,
            event_type="appraisal_period_deleted",
            instance=period,
            details={
                "period_id": period_pk,
                "name": period_name,
                "was_active": was_active,
                "replacement_period_id": replacement.pk if replacement is not None else None,
            },
        )
        AppraisalPeriod.objects.filter(pk=period_pk).delete()
        action = "deleted"
        detail = f'Appraisal period "{period_name}" was permanently deleted.'
        event_type = None

    if replacement is not None:
        other_active_ids = [
            p.pk for p in locked_periods if p.is_active and p.pk not in (period_pk, replacement.pk)
        ]
        if other_active_ids:
            AppraisalPeriod.objects.filter(pk__in=other_active_ids).update(is_active=False)
        AppraisalPeriod.objects.filter(pk=replacement.pk).update(is_active=True)
        replacement.refresh_from_db()
        effective = synchronize_period_effective_policy(replacement, now=now)
        if effective is not None:
            recalculate_editable_submissions_for_period(replacement)

    if event_type is not None:
        record_audit_event(
            actor=actor,
            event_type=event_type,
            instance=period,
            details={
                "period_id": period_pk,
                "name": period_name,
                "was_active": was_active,
                "submission_count": submission_count,
                "policy_count": policy_count,
                "replacement_period_id": replacement.pk if replacement is not None else None,
            },
        )

    return {
        "action": action,
        "detail": detail,
        "period_id": period_pk,
        "replacement_period_id": replacement.pk if replacement is not None else None,
        "submission_count": submission_count,
        "policy_count": policy_count,
    }


def get_policy_lifecycle(policy, active_period=None):
    """Return (code, label) describing a policy's lifecycle state."""
    if policy.status == AppraisalPolicy.Status.DRAFT:
        return "DRAFT", "Draft"
    if policy.status == AppraisalPolicy.Status.RETIRED:
        return "RETIRED", "Archived"
    if policy.superseded_at is not None:
        return "SUPERSEDED", "Approved / Superseded"
    period = policy.period
    if period is not None and period.is_active:
        if policy.is_active:
            return "ACTIVE", "Active"
        other_active = (
            AppraisalPolicy.objects.filter(
                period=period,
                status=AppraisalPolicy.Status.APPROVED,
            )
            .exclude(pk=policy.pk)
            .filter(Q(is_active=True) | Q(version__gt=policy.version))
            .exists()
        )
        return ("SUPERSEDED", "Approved / Superseded") if other_active else ("ACTIVE", "Active")
    if (
        active_period is not None
        and period is not None
        and period.start_date > active_period.start_date
        and policy.is_active
    ):
        return "SCHEDULED", "Scheduled"
    if policy.is_active:
        return "APPROVED", "Approved"
    has_newer_for_period = (
        AppraisalPolicy.objects.filter(
            period=period,
            status=AppraisalPolicy.Status.APPROVED,
        )
        .exclude(pk=policy.pk)
        .filter(Q(is_active=True) | Q(version__gt=policy.version))
        .exists()
    )
    return ("SUPERSEDED", "Approved / Superseded") if has_newer_for_period else ("APPROVED", "Approved")


@transaction.atomic
def approve_and_activate_policy(*, policy_id, actor, rules=None):
    """
    Atomically validates, approves, locks, and activates an appraisal policy.
    Policies for the current active period become active immediately and supersede
    prior active/approved policies for that period without altering submitted scores.
    Future-period policies remain scheduled for their period without replacing the current active policy.
    """
    policy = (
        AppraisalPolicy.objects.select_for_update()
        .select_related("period")
        .get(pk=policy_id)
    )
    period = AppraisalPeriod.objects.select_for_update().get(pk=policy.period_id)

    if policy.status != AppraisalPolicy.Status.DRAFT:
        raise ValidationError("Only draft policies can be approved.")

    active_period = get_active_appraisal_period()
    is_current_active_period = bool(
        period.is_active or (active_period is not None and period.pk == active_period.pk)
    )
    is_future_period = bool(
        active_period is not None
        and period.pk != active_period.pk
        and period.start_date > active_period.start_date
    )

    if rules is not None:
        validate_policy_rules(rules, require_all_predefined=False)
        policy.rules = rules

    now = timezone.now()
    prev_ids = list(
        AppraisalPolicy.objects.select_for_update()
        .filter(period=period, status=AppraisalPolicy.Status.APPROVED)
        .exclude(pk=policy.pk)
        .filter(Q(is_active=True) | Q(superseded_at__isnull=True))
        .values_list("pk", flat=True)
    )
    if prev_ids:
        AppraisalPolicy.objects.filter(pk__in=prev_ids).update(
            is_active=False,
            superseded_at=now,
        )

    policy.status = AppraisalPolicy.Status.APPROVED
    policy.approved_by = actor
    policy.approved_at = now
    policy.is_active = True
    policy.activated_at = now if is_current_active_period else None
    policy.save()

    if prev_ids:
        AppraisalPolicy.objects.filter(pk__in=prev_ids).update(superseded_by=policy)

    if is_current_active_period:
        recalculate_editable_submissions_for_period(period)

    record_audit_event(
        actor=actor,
        event_type="appraisal_policy_approved",
        instance=policy,
        details={
            "period_id": policy.period_id,
            "version": policy.version,
            "activated": is_current_active_period,
            "scheduled": is_future_period,
            "superseded_policy_ids": prev_ids,
        },
    )
    return policy


@transaction.atomic
def create_policy_revision(*, source_policy_id, actor):
    """
    Create a new editable draft policy linked to an existing policy without altering
    the original approved/active/superseded policy or any historical submissions.
    """
    from copy import deepcopy
    from django.db.models import Max

    source = (
        AppraisalPolicy.objects.select_for_update()
        .select_related("period")
        .get(pk=source_policy_id)
    )
    if source.status == AppraisalPolicy.Status.DRAFT:
        raise ValidationError("Draft policies can be edited directly without creating a revision.")
    if source.status == AppraisalPolicy.Status.RETIRED:
        raise ValidationError("Archived policies cannot be revised directly; create a new draft or revise an approved policy.")

    period = AppraisalPeriod.objects.select_for_update().get(pk=source.period_id)
    next_version = (period.policies.aggregate(max_v=Max("version"))["max_v"] or 0) + 1
    revision = AppraisalPolicy(
        period=period,
        version=next_version,
        rules=deepcopy(source.rules or {}),
        status=AppraisalPolicy.Status.DRAFT,
        is_active=False,
        parent_policy=source,
    )
    revision.save()
    record_audit_event(
        actor=actor,
        event_type="appraisal_policy_revision_created",
        instance=revision,
        details={
            "period_id": period.pk,
            "version": revision.version,
            "parent_policy_id": source.pk,
            "parent_version": source.version,
        },
    )
    return revision


@transaction.atomic
def delete_or_archive_policy(
    *,
    policy_id,
    actor,
    replacement_policy_id=None,
    confirm_no_effective_policy=False,
):
    """
    Permanently delete unused policies, or archive policies referenced by existing
    appraisal submissions so historical records remain intact. If the policy is currently
    active, requires either a replacement approved policy in the same period or explicit confirmation.
    """
    policy = (
        AppraisalPolicy.objects.select_for_update()
        .select_related("period")
        .get(pk=policy_id)
    )
    period = AppraisalPeriod.objects.select_for_update().get(pk=policy.period_id)
    was_active = bool(policy.is_active)
    is_referenced = AppraisalSubmission.objects.filter(policy=policy).exists()

    if policy.status == AppraisalPolicy.Status.RETIRED and is_referenced:
        raise ValidationError("This policy is already archived because existing submissions reference it.")

    replacement = None
    if replacement_policy_id not in (None, ""):
        replacement = (
            AppraisalPolicy.objects.select_for_update()
            .filter(
                pk=replacement_policy_id,
                period=period,
                status=AppraisalPolicy.Status.APPROVED,
            )
            .exclude(pk=policy.pk)
            .first()
        )
        if replacement is None:
            raise ValidationError(
                "Replacement policy must be another approved policy in the same appraisal period."
            )

    if was_active and replacement is None and not confirm_no_effective_policy:
        raise ValidationError(
            "Deleting or archiving an active policy requires selecting a replacement policy or confirming that the period will have no effective policy."
        )

    now = timezone.now()
    policy_pk = policy.pk
    policy_version = policy.version

    if is_referenced:
        AppraisalPolicy.objects.filter(pk=policy_pk).update(
            status=AppraisalPolicy.Status.RETIRED,
            is_active=False,
            superseded_at=policy.superseded_at or now,
            superseded_by=replacement if replacement is not None else policy.superseded_by,
        )
        action = "archived"
        detail = f"Policy Version {policy_version} was archived because existing appraisal submissions reference it."
        event_type = "appraisal_policy_archived"
    else:
        if was_active:
            AppraisalPolicy.objects.filter(pk=policy_pk).update(is_active=False)
        AppraisalPolicy.objects.filter(pk=policy_pk).delete()
        action = "deleted"
        detail = f"Policy Version {policy_version} was permanently deleted."
        event_type = "appraisal_policy_deleted"

    if replacement is not None:
        AppraisalPolicy.objects.filter(
            period=period,
            is_active=True,
        ).exclude(pk=replacement.pk).update(is_active=False)
        AppraisalPolicy.objects.filter(pk=replacement.pk).update(
            is_active=True,
            activated_at=replacement.activated_at or (now if period.is_active else None),
            superseded_at=None,
            superseded_by=None,
        )

    if was_active and period.is_active:
        recalculate_editable_submissions_for_period(period)

    record_audit_event(
        actor=actor,
        event_type=event_type,
        instance=period,
        details={
            "policy_id": policy_pk,
            "period_id": period.pk,
            "version": policy_version,
            "was_active": was_active,
            "referenced_by_submissions": is_referenced,
            "replacement_policy_id": replacement.pk if replacement is not None else None,
        },
    )
    return {
        "action": action,
        "detail": detail,
        "policy_id": policy_pk,
        "replacement_policy_id": replacement.pk if replacement is not None else None,
    }


def _fmt_score_decimal(value):
    dec = Decimal(str(value))
    if dec == 0:
        return "0"
    return format(dec.normalize(), "f")


def get_available_categories(period=None, policy=None):
    """Return ordered predefined categories followed by configured custom categories."""
    categories = [
        {"category": code, "label": label, "is_custom": False}
        for code, label in Activity.Category.choices
    ]
    custom_labels = {}

    for criterion in AppraisalCriterion.objects.all().order_by("category"):
        if criterion.category not in PREDEFINED_CATEGORY_LABELS:
            custom_labels[criterion.category] = format_category_label(
                criterion.category, criterion.label
            )

    policy_candidates = []
    if policy is not None:
        policy_candidates.append(policy)
    elif period is not None:
        active_policy = get_approved_policy(period)
        if active_policy is not None:
            policy_candidates.append(active_policy)
    else:
        policy_candidates.extend(
            AppraisalPolicy.objects.filter(status=AppraisalPolicy.Status.APPROVED).order_by(
                "-approved_at", "-id"
            )
        )

    for candidate in policy_candidates:
        if not isinstance(getattr(candidate, "rules", None), dict):
            continue
        for code, rule in candidate.rules.items():
            if code in PREDEFINED_CATEGORY_LABELS or not isinstance(rule, dict):
                continue
            label = format_category_label(code, rule.get("label"))
            if code not in custom_labels or rule.get("label"):
                custom_labels[code] = label

    for code in sorted(custom_labels):
        categories.append(
            {"category": code, "label": custom_labels[code], "is_custom": True}
        )
    return categories


def build_rules_from_criteria(criteria_qs=None):
    criteria = list(criteria_qs if criteria_qs is not None else AppraisalCriterion.objects.all())
    by_cat = {c.category: c for c in criteria}
    ordered_codes = [category for category, _ in Activity.Category.choices]
    for code in sorted(by_cat):
        if code not in PREDEFINED_CATEGORY_LABELS:
            ordered_codes.append(code)
    rules = {}
    for category in ordered_codes:
        item = by_cat.get(category)
        if item is None or not item.is_enabled:
            rule = {
                "points_per_item": 0,
                "max_points": None,
                "is_enabled": False if item is not None else True,
            }
        else:
            pts = float(item.points_per_item) if item.points_per_item % 1 else int(item.points_per_item)
            cap = (
                None
                if item.max_points is None
                else (float(item.max_points) if item.max_points % 1 else int(item.max_points))
            )
            rule = {
                "points_per_item": pts,
                "max_points": cap,
                "is_enabled": True,
            }
        if item is not None and (item.label or category not in PREDEFINED_CATEGORY_LABELS):
            rule["label"] = item.get_category_display()
        rules[category] = rule
    return rules


def calculate_appraisal(faculty, period=None, policy=None):
    if period is not None and policy is None:
        policy = get_approved_policy(period)

    criteria_by_cat = {}
    using_criteria_fallback = False
    if policy is None:
        criteria_rows = list(AppraisalCriterion.objects.all())
        if criteria_rows:
            using_criteria_fallback = True
            criteria_by_cat = {c.category: c for c in criteria_rows}

    activity_qs = Activity.objects.filter(
        faculty=faculty,
        verification_status=Activity.Verification.VERIFIED,
    )
    if period is not None:
        activity_qs = activity_qs.filter(
            activity_date__gte=period.start_date,
            activity_date__lte=period.end_date,
        )

    ordered_categories = list(Activity.Category.choices)
    seen_codes = {code for code, _ in ordered_categories}
    if policy is not None and isinstance(policy.rules, dict):
        for code, rule in policy.rules.items():
            if code not in seen_codes and isinstance(rule, dict):
                ordered_categories.append((code, format_category_label(code, rule.get("label"))))
                seen_codes.add(code)
    elif using_criteria_fallback:
        for code in sorted(criteria_by_cat):
            if code not in seen_codes:
                crit = criteria_by_cat[code]
                ordered_categories.append((code, crit.get_category_display()))
                seen_codes.add(code)

    rows = []
    total = Decimal("0")
    for category, default_label in ordered_categories:
        count = activity_qs.filter(category=category).count()
        label = default_label
        is_enabled = True
        cap_decimal = None
        if policy is not None:
            rule = policy.rules.get(category, {}) if isinstance(policy.rules, dict) else {}
            if isinstance(rule, dict) and rule.get("label"):
                label = format_category_label(category, rule.get("label"))
            is_enabled = bool(rule.get("is_enabled", True))
            points = Decimal(str(rule.get("points_per_item", 0))) if is_enabled else Decimal("0")
            cap = rule.get("max_points")
            if cap is not None and is_enabled:
                cap_decimal = Decimal(str(cap))
        elif using_criteria_fallback:
            crit = criteria_by_cat.get(category)
            if crit is None or not crit.is_enabled:
                is_enabled = False if crit is not None else True
                points = Decimal("0")
            else:
                label = crit.get_category_display()
                points = Decimal(str(crit.points_per_item))
                if crit.max_points is not None:
                    cap_decimal = Decimal(str(crit.max_points))
        else:
            points = Decimal("0")

        raw_subtotal = points * count
        subtotal = min(raw_subtotal, cap_decimal) if cap_decimal is not None else raw_subtotal
        total += subtotal
        rows.append(
            {
                "category": category,
                "label": label,
                "verified_count": count,
                "points_per_item": _fmt_score_decimal(points),
                "raw_subtotal": _fmt_score_decimal(raw_subtotal),
                "max_points": _fmt_score_decimal(cap_decimal) if cap_decimal is not None else None,
                "is_capped": bool(cap_decimal is not None and raw_subtotal > cap_decimal),
                "is_enabled": is_enabled,
                "subtotal": _fmt_score_decimal(subtotal),
            }
        )
    configured = policy is not None or using_criteria_fallback
    return {
        "total_score": _fmt_score_decimal(total),
        "breakdown": rows,
        "policy": {
            "id": policy.pk if policy else None,
            "period_id": period.pk if period else (policy.period_id if policy else None),
            "configured": configured,
            "has_approved_policy": policy is not None,
            "name": (
                policy.period.name
                if policy
                else (period.name if using_criteria_fallback and period else ("University criteria" if using_criteria_fallback else None))
            ),
            "version": policy.version if policy else None,
        },
        "note": (
            "Only verified activities are included under the approved period-specific appraisal policy."
            if policy
            else (
                "Only verified activities are included under the configured university appraisal criteria."
                if using_criteria_fallback
                else "No approved appraisal policy is configured for this period. Scores are unavailable until an administrator approves a policy."
            )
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


def build_institutional_analytics(*, submissions_qs, faculty_qs):
    """
    Aggregates submission status counts, department-wise statistics, and
    category-wise verified score breakdown using DB aggregation and stored
    score snapshots (falling back to calculate_appraisal without duplicating logic).
    """
    from django.db.models import Avg, Count, Q, Sum

    agg = submissions_qs.aggregate(
        total=Count("id"),
        submitted=Count("id", filter=Q(status=AppraisalSubmission.Status.SUBMITTED)),
        under_review=Count("id", filter=Q(status=AppraisalSubmission.Status.UNDER_REVIEW)),
        revision=Count("id", filter=Q(status=AppraisalSubmission.Status.REVISION)),
        approved=Count("id", filter=Q(status=AppraisalSubmission.Status.APPROVED)),
        rejected=Count("id", filter=Q(status=AppraisalSubmission.Status.REJECTED)),
        pending=Count(
            "id",
            filter=~Q(
                status__in=[
                    AppraisalSubmission.Status.APPROVED,
                    AppraisalSubmission.Status.REJECTED,
                ]
            ),
        ),
        score_sum=Sum("total_score"),
        score_avg=Avg("total_score"),
    )

    total_score_dec = Decimal(str(agg["score_sum"] or 0)).quantize(Decimal("0.01"))
    avg_score_dec = Decimal(str(agg["score_avg"] or 0)).quantize(Decimal("0.01"))

    faculty_by_dept = {}
    for row in faculty_qs.values("department").annotate(cnt=Count("id")):
        dept_label = (row["department"] or "").strip() or "Unassigned"
        faculty_by_dept[dept_label] = faculty_by_dept.get(dept_label, 0) + row["cnt"]

    dept_sub_rows = submissions_qs.values("faculty__department").annotate(
        submission_count=Count("id"),
        submitted_count=Count("id", filter=Q(status=AppraisalSubmission.Status.SUBMITTED)),
        under_review_count=Count("id", filter=Q(status=AppraisalSubmission.Status.UNDER_REVIEW)),
        revision_count=Count("id", filter=Q(status=AppraisalSubmission.Status.REVISION)),
        approved_count=Count("id", filter=Q(status=AppraisalSubmission.Status.APPROVED)),
        rejected_count=Count("id", filter=Q(status=AppraisalSubmission.Status.REJECTED)),
        pending_count=Count(
            "id",
            filter=~Q(
                status__in=[
                    AppraisalSubmission.Status.APPROVED,
                    AppraisalSubmission.Status.REJECTED,
                ]
            ),
        ),
        dept_score_sum=Sum("total_score"),
    )

    dept_map = {}
    for dept_name, f_cnt in faculty_by_dept.items():
        dept_map[dept_name] = {
            "department": dept_name,
            "faculty_count": f_cnt,
            "submission_count": 0,
            "submitted_count": 0,
            "under_review_count": 0,
            "pending_count": 0,
            "revision_count": 0,
            "approved_count": 0,
            "rejected_count": 0,
            "total_score": "0",
            "average_score": "0",
        }

    for row in dept_sub_rows:
        dept_label = (row["faculty__department"] or "").strip() or "Unassigned"
        entry = dept_map.setdefault(
            dept_label,
            {
                "department": dept_label,
                "faculty_count": 0,
                "submission_count": 0,
                "submitted_count": 0,
                "under_review_count": 0,
                "pending_count": 0,
                "revision_count": 0,
                "approved_count": 0,
                "rejected_count": 0,
                "total_score": "0",
                "average_score": "0",
            },
        )
        entry["submission_count"] += row["submission_count"]
        entry["submitted_count"] += row["submitted_count"]
        entry["under_review_count"] += row["under_review_count"]
        entry["pending_count"] += row["pending_count"]
        entry["revision_count"] += row["revision_count"]
        entry["approved_count"] += row["approved_count"]
        entry["rejected_count"] += row["rejected_count"]
        d_tot = (
            Decimal(str(entry["total_score"])) + Decimal(str(row["dept_score_sum"] or 0))
        ).quantize(Decimal("0.01"))
        d_avg = (
            (d_tot / Decimal(entry["submission_count"])).quantize(Decimal("0.01"))
            if entry["submission_count"] > 0
            else Decimal("0")
        )
        entry["total_score"] = _fmt_score_decimal(d_tot)
        entry["average_score"] = _fmt_score_decimal(d_avg)

    department_stats = [dept_map[k] for k in sorted(dept_map.keys())]

    cat_totals = {
        cat: {
            "category": cat,
            "label": label,
            "verified_count": 0,
            "points_dec": Decimal("0"),
            "contributing_submissions": 0,
        }
        for cat, label in Activity.Category.choices
    }

    for sub in submissions_qs.select_related("faculty", "period", "policy__period").iterator(chunk_size=200):
        snap_breakdown = (
            sub.score_snapshot.get("breakdown")
            if isinstance(sub.score_snapshot, dict)
            and sub.status not in AppraisalSubmission.EDITABLE_STATUSES
            else None
        )
        breakdown_rows = (
            snap_breakdown
            if isinstance(snap_breakdown, list) and snap_breakdown
            else calculate_appraisal(sub.faculty, sub.period, sub.policy)["breakdown"]
        )
        for item in breakdown_rows:
            cat = item.get("category")
            if not cat:
                continue
            if cat not in cat_totals:
                cat_totals[cat] = {
                    "category": cat,
                    "label": item.get("label") or format_category_label(cat),
                    "verified_count": 0,
                    "points_dec": Decimal("0"),
                    "contributing_submissions": 0,
                }
            v_cnt = int(item.get("verified_count") or 0)
            pts = Decimal(str(item.get("subtotal") or 0))
            cat_totals[cat]["verified_count"] += v_cnt
            cat_totals[cat]["points_dec"] += pts
            if pts > 0:
                cat_totals[cat]["contributing_submissions"] += 1

    grand_cat_points = sum((v["points_dec"] for v in cat_totals.values()), Decimal("0"))
    category_breakdown = []
    for cat in cat_totals:
        entry = cat_totals[cat]
        pts_dec = entry["points_dec"].quantize(Decimal("0.01"))
        share = (
            float((pts_dec * Decimal("100") / grand_cat_points).quantize(Decimal("0.1")))
            if grand_cat_points > 0
            else 0.0
        )
        category_breakdown.append(
            {
                "category": entry["category"],
                "label": entry["label"],
                "verified_count": entry["verified_count"],
                "total_points": _fmt_score_decimal(pts_dec),
                "contributing_submissions": entry["contributing_submissions"],
                "share_percent": share,
            }
        )

    status_counts = {
        "total": agg["total"] or 0,
        "submitted": agg["submitted"] or 0,
        "under_review": agg["under_review"] or 0,
        "awaiting_reviewer": (agg["submitted"] or 0) + (agg["under_review"] or 0),
        "revision": agg["revision"] or 0,
        "pending": agg["pending"] or 0,
        "approved": agg["approved"] or 0,
        "rejected": agg["rejected"] or 0,
    }

    return {
        "status_counts": status_counts,
        "score_summary": {
            "total_score": _fmt_score_decimal(total_score_dec),
            "average_score": _fmt_score_decimal(avg_score_dec),
        },
        "department_stats": department_stats,
        "category_breakdown": category_breakdown,
    }
