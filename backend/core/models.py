from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import FileExtensionValidator, RegexValidator
from django.db import models
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
import json
import math
import re
from decimal import Decimal


CUSTOM_CATEGORY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,29}$")


def validate_category_code(value):
    code = str(value or "")
    if not CUSTOM_CATEGORY_RE.fullmatch(code):
        raise ValidationError(
            f"Invalid category identifier '{code}'. Use 2-30 uppercase letters, digits, or underscores starting with a letter."
        )
    return code


def format_category_label(category, custom_label=""):
    cleaned = str(custom_label or "").strip()
    if cleaned:
        return cleaned
    predefined = PREDEFINED_CATEGORY_LABELS.get(category)
    if predefined:
        return predefined
    return str(category or "").replace("_", " ").title()


def validate_policy_rules(rules, *, require_all_predefined=False):
    if not isinstance(rules, dict):
        raise ValidationError({"rules": "Rules must be an object keyed by activity category."})

    known_categories = set(PREDEFINED_CATEGORY_LABELS)
    supported_fields = {"points_per_item", "max_points", "is_enabled", "label"}
    seen_case_insensitive = {}

    for category, rule in rules.items():
        code = str(category) if category is not None else ""
        ci_key = code.strip().upper()
        if ci_key in seen_case_insensitive:
            raise ValidationError(
                {"rules": f"Duplicate category identifier '{code}' conflicts with '{seen_case_insensitive[ci_key]}'."}
            )
        seen_case_insensitive[ci_key] = code

        if not CUSTOM_CATEGORY_RE.fullmatch(code):
            raise ValidationError(
                {"rules": f"Invalid category identifier '{code}'. Use 2-30 uppercase letters, digits, or underscores starting with a letter."}
            )
        if not isinstance(rule, dict):
            raise ValidationError({"rules": f"Invalid appraisal rule for {code}."})
        if set(rule) - supported_fields:
            raise ValidationError({"rules": f"{code} contains unsupported rule fields."})

        if "label" in rule and rule["label"] is not None:
            if not isinstance(rule["label"], str) or len(rule["label"].strip()) > 120:
                raise ValidationError({"rules": f"{code} label must be text up to 120 characters."})

        enabled = rule.get("is_enabled", True)
        if not isinstance(enabled, bool):
            raise ValidationError({"rules": f"{code} is_enabled must be a boolean."})

        points = rule.get("points_per_item")
        if (
            isinstance(points, bool)
            or not isinstance(points, (int, float, Decimal))
            or (isinstance(points, float) and not math.isfinite(points))
            or points < 0
        ):
            raise ValidationError(
                {"rules": f"{code} must have non-negative points_per_item."}
            )

        cap = rule.get("max_points")
        if cap is not None and (
            isinstance(cap, bool)
            or not isinstance(cap, (int, float, Decimal))
            or (isinstance(cap, float) and not math.isfinite(cap))
            or cap < 0
        ):
            raise ValidationError(
                {"rules": f"{code} max_points must be non-negative or null."}
            )

        if (
            enabled
            and cap is not None
            and Decimal(str(points)) > 0
            and Decimal(str(cap)) < Decimal(str(points))
        ):
            raise ValidationError(
                {"rules": f"{code} max_points cannot be less than points_per_item."}
            )

    if require_all_predefined:
        missing = sorted(known_categories - set(rules))
        if missing:
            raise ValidationError(
                {"rules": f"Approved policy must explicitly define every predefined activity category (missing: {', '.join(missing)})."}
            )


class User(AbstractUser):
    class Role(models.TextChoices):
        FACULTY = "FACULTY", "Faculty"
        HOD = "HOD", "HOD / Reviewer"
        ADMIN = "ADMIN", "University Administrator"

    role = models.CharField(max_length=12, choices=Role.choices, default=Role.FACULTY)
    employee_code = models.CharField(max_length=30, unique=True, null=True, blank=True)
    department = models.CharField(max_length=120, blank=True)
    designation = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    orcid_id = models.CharField(
        max_length=19,
        unique=True,
        null=True,
        blank=True,
        validators=[RegexValidator(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")],
    )
    google_scholar_url = models.URLField(max_length=500, blank=True)
    email_verified = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if self.employee_code is not None:
            self.employee_code = self.employee_code.strip() or None
        if self.orcid_id is not None:
            self.orcid_id = self.orcid_id.strip() or None
        if self.is_superuser and self.role == self.Role.FACULTY:
            self.role = self.Role.ADMIN
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.role})"


class OrcidOAuthState(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="orcid_oauth_states")
    state_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class GoogleSSOLoginTicket(models.Model):
    """Short-lived, single-use handoff from Google OAuth to the SPA."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="google_sso_tickets")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class AppraisalPeriod(models.Model):
    name = models.CharField(max_length=120, unique=True)
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start_date", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gt=models.F("start_date")),
                name="appraisal_period_end_after_start",
            ),
            models.UniqueConstraint(
                fields=["is_active"],
                condition=models.Q(is_active=True),
                name="unique_active_appraisal_period",
            ),
        ]

    def clean(self):
        super().clean()
        if self.is_archived and self.is_active:
            raise ValidationError(
                {"is_active": "Archived appraisal periods cannot be active."}
            )
        if self.start_date and self.end_date:
            if self.end_date <= self.start_date:
                raise ValidationError(
                    {"end_date": "End date must be after start date."}
                )
            overlapping = (
                type(self)
                .objects.exclude(pk=self.pk)
                .filter(
                    start_date__lte=self.end_date,
                    end_date__gte=self.start_date,
                )
                .order_by("-start_date", "-id")
            )
            if overlapping.exists():
                conflict = overlapping.first()
                raise ValidationError(
                    {
                        "start_date": (
                            f'Appraisal period overlaps with existing period "{conflict.name}" '
                            f"({conflict.start_date} to {conflict.end_date})."
                        )
                    }
                )

    def validate_constraints(self, exclude=None):
        super_exclude = set(exclude or ())
        if self.is_active:
            super_exclude.add("is_active")
        super().validate_constraints(exclude=super_exclude)

    def save(self, *args, **kwargs):
        from django.db import transaction

        with transaction.atomic():
            self.full_clean()
            if self.is_active:
                type(self).objects.exclude(pk=self.pk).filter(is_active=True).update(
                    is_active=False
                )
            super().save(*args, **kwargs)

    def activate(self):
        self.is_active = True
        self.save()
        return self

    def __str__(self):
        return self.name


class ActivityRevision(models.Model):
    activity_id = models.PositiveBigIntegerField(db_index=True)
    revision_number = models.PositiveIntegerField()
    event_type = models.CharField(max_length=20)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activity_revisions",
    )

    class Meta:
        ordering = ["-revision_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["activity_id", "revision_number"],
                name="unique_activity_revision_number",
            )
        ]


def is_activity_locked_for_faculty(faculty, activity_date):
    """
    Returns True if activities for this faculty and date are locked
    due to an appraisal submission in a non-editable status (SUBMITTED,
    UNDER_REVIEW, APPROVED, REJECTED).
    If status is REVISION or no submission exists, returns False.
    """
    if not faculty or not activity_date:
        return False
    return AppraisalSubmission.objects.filter(
        faculty=faculty,
        status__in=AppraisalSubmission.LOCKED_STATUSES,
        period__start_date__lte=activity_date,
        period__end_date__gte=activity_date,
    ).exists()


class Activity(models.Model):
    class Category(models.TextChoices):
        PUBLICATION = "PUBLICATION", "Research publication"
        BOOK = "BOOK", "Book / Chapter"
        SEMINAR = "SEMINAR", "Seminar / Conference"
        FDP = "FDP", "FDP / Workshop"
        PROJECT = "PROJECT", "Research / Academic project"
        TEACHING = "TEACHING", "Teaching activity"
        PATENT = "PATENT", "Patent"
        AWARD = "AWARD", "Award / Recognition"
        SERVICE = "SERVICE", "Institutional / Community service"
        OTHER = "OTHER", "Other achievement"

    class Verification(models.TextChoices):
        PENDING = "PENDING", "Pending"
        VERIFIED = "VERIFIED", "Verified"
        REJECTED = "REJECTED", "Rejected"

    faculty = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="activities")
    category = models.CharField(max_length=30)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    activity_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    organizer = models.CharField(max_length=250, blank=True)
    role_or_level = models.CharField(max_length=150, blank=True)
    authors = models.CharField(max_length=500, blank=True)
    journal_or_venue = models.CharField(max_length=300, blank=True)
    doi = models.CharField(max_length=250, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    source = models.CharField(max_length=30, default="MANUAL")
    verification_status = models.CharField(max_length=12, choices=Verification.choices, default=Verification.PENDING)
    reviewer_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-activity_date", "-created_at"]

    def get_category_display(self):
        predefined = PREDEFINED_CATEGORY_LABELS.get(self.category)
        if predefined:
            return predefined
        criterion_label = (
            AppraisalCriterion.objects.filter(category=self.category)
            .values_list("label", flat=True)
            .first()
        )
        if criterion_label:
            return format_category_label(self.category, criterion_label)
        for policy in AppraisalPolicy.objects.filter(
            status=AppraisalPolicy.Status.APPROVED
        ).order_by("-approved_at", "-id"):
            rule = policy.rules.get(self.category) if isinstance(policy.rules, dict) else None
            if isinstance(rule, dict) and rule.get("label"):
                return format_category_label(self.category, rule.get("label"))
        return format_category_label(self.category)

    def __str__(self):
        return f"{self.title} ? {self.faculty}"

    def _snapshot(self):
        payload = {
            field: getattr(self, field)
            for field in [
                "id",
                "faculty_id",
                "category",
                "title",
                "description",
                "activity_date",
                "end_date",
                "organizer",
                "role_or_level",
                "authors",
                "journal_or_venue",
                "doi",
                "amount",
                "source",
                "verification_status",
                "reviewer_note",
                "created_at",
                "updated_at",
            ]
        }
        # JSONField accepts only JSON-native values; snapshots include dates and Decimals.
        return json.loads(json.dumps(payload, cls=DjangoJSONEncoder))

    def get_appraisal_period(self):
        """Returns the AppraisalPeriod covering this activity's date, or None."""
        if not self.activity_date:
            return None
        return (
            AppraisalPeriod.objects.filter(
                start_date__lte=self.activity_date,
                end_date__gte=self.activity_date,
            )
            .order_by("-start_date", "-id")
            .first()
        )

    def get_submission(self):
        """Returns the AppraisalSubmission associated with this activity's faculty and period, or None."""
        period = self.get_appraisal_period()
        if not period or not self.faculty_id:
            return None
        return AppraisalSubmission.objects.filter(
            faculty=self.faculty,
            period=period,
        ).first()

    def is_locked(self):
        return is_activity_locked_for_faculty(self.faculty, self.activity_date)

    def _has_submitted_appraisal(self):
        return self.is_locked()

    def save(self, *args, actor=None, **kwargs):
        update_fields = kwargs.get("update_fields")
        is_reviewer_action = update_fields is not None and set(update_fields).issubset(
            {"verification_status", "reviewer_note", "updated_at"}
        )
        is_admin_action = actor is not None and (actor.is_superuser or getattr(actor, "role", None) == "ADMIN")
        if self.pk and self.is_locked() and not is_reviewer_action and not is_admin_action:
            raise ValidationError("This activity is frozen because the faculty appraisal has already been submitted.")
        previous_date = (
            type(self).objects.filter(pk=self.pk).values_list("activity_date", flat=True).first()
            if self.pk
            else None
        )
        super().save(*args, **kwargs)
        revision_number = ActivityRevision.objects.filter(activity_id=self.pk).count() + 1
        event_type = "created" if revision_number == 1 else "updated"
        ActivityRevision.objects.create(
            activity_id=self.pk,
            revision_number=revision_number,
            event_type=event_type,
            snapshot=self._snapshot(),
            actor=actor,
        )
        from .services import recalculate_editable_submissions
        recalculate_editable_submissions(
            self.faculty,
            dates=[d for d in {previous_date, self.activity_date} if d is not None],
        )

    def delete(self, *args, actor=None, **kwargs):
        is_admin_action = actor is not None and (actor.is_superuser or getattr(actor, "role", None) == "ADMIN")
        if self.is_locked() and not is_admin_action:
            raise ValidationError("This activity is frozen because the faculty appraisal has already been submitted.")
        activity_id = self.pk
        faculty = self.faculty
        activity_date = self.activity_date
        snapshot = self._snapshot()
        result = super().delete(*args, **kwargs)
        last_revision = ActivityRevision.objects.filter(activity_id=activity_id).order_by("-revision_number").first()
        revision_number = (last_revision.revision_number + 1) if last_revision else 1
        ActivityRevision.objects.create(
            activity_id=activity_id,
            revision_number=revision_number,
            event_type="deleted",
            snapshot=snapshot,
            actor=actor,
        )
        from .services import recalculate_editable_submissions
        recalculate_editable_submissions(
            faculty,
            dates=[activity_date] if activity_date is not None else None,
        )
        return result


class EvidenceDocument(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="evidence")
    file = models.FileField(upload_to="evidence/%Y/%m/", validators=[FileExtensionValidator(["pdf", "png", "jpg", "jpeg"])])
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.file and not self.original_name:
            import os
            from django.utils.text import get_valid_filename
            self.original_name = get_valid_filename(os.path.basename(self.file.name)) or "evidence"
        super().save(*args, **kwargs)


PREDEFINED_CATEGORY_LABELS = dict(Activity.Category.choices)


class AppraisalCriterion(models.Model):
    category = models.CharField(max_length=30, unique=True)
    label = models.CharField(max_length=120, blank=True)
    points_per_item = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    max_points = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    description = models.CharField(max_length=250, blank=True)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ["category"]

    def get_category_display(self):
        return format_category_label(self.category, self.label)

    def clean(self):
        errors = {}
        self.category = (self.category or "").strip()
        self.label = (self.label or "").strip()
        try:
            validate_category_code(self.category)
        except ValidationError as exc:
            errors["category"] = exc.messages[0]
        if not errors.get("category"):
            conflict = type(self).objects.filter(category__iexact=self.category)
            if self.pk:
                conflict = conflict.exclude(pk=self.pk)
            if conflict.exists():
                errors["category"] = "An appraisal criterion with this category identifier already exists."
        if self.points_per_item is None or self.points_per_item < 0:
            errors["points_per_item"] = "Points per item must be zero or greater."
        if self.max_points is not None and self.max_points < 0:
            errors["max_points"] = "Maximum category score must be zero or greater, or left blank for no limit."
        if (
            "points_per_item" not in errors
            and "max_points" not in errors
            and self.is_enabled
            and self.max_points is not None
            and self.points_per_item is not None
            and self.points_per_item > 0
            and self.max_points < self.points_per_item
        ):
            errors["max_points"] = "Maximum category score cannot be less than points per item for an enabled category."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        cap_suffix = f", max {self.max_points}" if self.max_points is not None else ""
        return f"{self.get_category_display()} ({self.points_per_item} points{cap_suffix})"


class AppraisalPolicy(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        APPROVED = "APPROVED", "Approved"
        RETIRED = "RETIRED", "Retired"

    period = models.ForeignKey(
        AppraisalPeriod, on_delete=models.PROTECT, related_name="policies"
    )
    version = models.PositiveIntegerField(default=1)
    rules = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    is_active = models.BooleanField(default=False)
    activated_at = models.DateTimeField(null=True, blank=True)
    superseded_at = models.DateTimeField(null=True, blank=True)
    superseded_by = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="superseded_policies",
    )
    parent_policy = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="revisions",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_appraisal_policies",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["period", "version"], name="unique_period_policy_version"
            ),
            models.UniqueConstraint(
                fields=["period"],
                condition=models.Q(is_active=True),
                name="unique_active_policy_per_period",
            ),
        ]

    def clean(self):
        if self.version < 1:
            raise ValidationError({"version": "Policy version must be positive."})
        validate_policy_rules(
            self.rules,
            require_all_predefined=(self.status == self.Status.APPROVED),
        )
        if self.status == self.Status.APPROVED and (
            self.approved_by_id is None or self.approved_at is None
        ):
            raise ValidationError(
                "Approved policies require an approving administrator and approval timestamp."
            )

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.get(pk=self.pk)
            if previous.status == self.Status.APPROVED:
                raise ValidationError("Approved appraisal policies are immutable.")
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status == self.Status.APPROVED:
            raise ValidationError("Approved appraisal policies cannot be deleted.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.period.name} ? v{self.version} ({self.status})"


class AuditEvent(models.Model):
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_events",
        editable=False,
    )
    event_type = models.CharField(max_length=80, editable=False)
    object_type = models.CharField(max_length=80, editable=False)
    object_id = models.CharField(max_length=80, editable=False)
    details = models.JSONField(default=dict, editable=False)
    previous_hash = models.CharField(max_length=64, blank=True, editable=False)
    entry_hash = models.CharField(max_length=64, unique=True, editable=False)

    class Meta:
        ordering = ["id"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Audit events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Audit events are append-only.")


class AppraisalSubmission(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = "SUBMITTED", "Submitted"
        UNDER_REVIEW = "UNDER_REVIEW", "Under review"
        REVISION = "REVISION", "Revision requested"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"

    LOCKED_STATUSES = {
        Status.SUBMITTED,
        Status.UNDER_REVIEW,
        Status.APPROVED,
        Status.REJECTED,
    }
    EDITABLE_STATUSES = {
        Status.REVISION,
    }

    faculty = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="submissions")
    period = models.ForeignKey(AppraisalPeriod, on_delete=models.PROTECT, related_name="submissions")
    policy = models.ForeignKey(
        AppraisalPolicy,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submissions",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    total_score = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    score_snapshot = models.JSONField(default=dict, blank=True)
    faculty_statement = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("faculty", "period")
        ordering = ["-submitted_at"]

    def save(self, *args, **kwargs):
        if self.pk:
            previous = (
                type(self)
                .objects.filter(pk=self.pk)
                .values("status", "total_score", "score_snapshot")
                .first()
            )
            if (
                previous
                and previous["status"] in self.LOCKED_STATUSES
                and self.status in self.LOCKED_STATUSES
            ):
                from decimal import Decimal
                current_score = Decimal(str(self.total_score)).quantize(Decimal("0.01"))
                if (
                    current_score != previous["total_score"]
                    or self.score_snapshot != previous["score_snapshot"]
                ):
                    raise ValidationError(
                        "Submitted appraisal scores cannot be modified while the appraisal is locked."
                    )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.faculty} ? {self.period}"


class AppraisalSubmissionSnapshot(models.Model):
    submission = models.ForeignKey(
        AppraisalSubmission,
        on_delete=models.CASCADE,
        related_name="snapshots",
    )
    version_number = models.PositiveIntegerField()
    policy = models.ForeignKey(
        AppraisalPolicy,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submission_snapshots",
    )
    total_score = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    score_snapshot = models.JSONField(default=dict)
    faculty_statement = models.TextField(blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submitted_appraisal_snapshots",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "version_number"],
                name="unique_submission_snapshot_version",
            )
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Appraisal submission snapshots are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Appraisal submission snapshots are immutable.")

    def __str__(self):
        return f"{self.submission} ? snapshot v{self.version_number}"


class Review(models.Model):
    submission = models.ForeignKey(AppraisalSubmission, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="appraisal_reviews")
    decision = models.CharField(max_length=20, choices=[("UNDER_REVIEW", "Under review"), ("REVISION", "Revision requested"), ("APPROVED", "Approved"), ("REJECTED", "Rejected")])
    comments = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Appraisal review history records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Appraisal review history records are immutable.")


class Notification(models.Model):
    class Type(models.TextChoices):
        GENERAL = "GENERAL", "General update"
        ACTIVITY_VERIFICATION = "ACTIVITY_VERIFICATION", "Activity verification"
        APPRAISAL_SUBMITTED = "APPRAISAL_SUBMITTED", "Appraisal submission"
        REVIEW_PENDING = "REVIEW_PENDING", "Review request"
        APPRAISAL_REVIEW = "APPRAISAL_REVIEW", "Appraisal decision"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    notification_type = models.CharField(
        max_length=32,
        choices=Type.choices,
        default=Type.GENERAL,
    )
    message = models.CharField(max_length=300)
    activity = models.ForeignKey(
        Activity,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
    )
    submission = models.ForeignKey(
        AppraisalSubmission,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
    )
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
