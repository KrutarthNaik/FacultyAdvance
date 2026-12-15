import re
from django.contrib.auth import get_user_model, password_validation
from django.urls import reverse
from urllib.parse import urlparse, parse_qs
from rest_framework import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Max
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import (
    Activity,
    EvidenceDocument,
    AppraisalPeriod,
    AppraisalSubmission,
    AppraisalSubmissionSnapshot,
    Review,
    Notification,
    AppraisalCriterion,
    AppraisalPolicy,
    ActivityRevision,
    PREDEFINED_CATEGORY_LABELS,
    validate_category_code,
    validate_policy_rules,
)
from .services import get_active_appraisal_period, get_effective_policy, get_policy_lifecycle

User = get_user_model()

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "email_verified",
            "first_name",
            "last_name",
            "role",
            "employee_code",
            "department",
            "designation",
            "phone",
            "orcid_id",
            "google_scholar_url",
        ]
        read_only_fields = [
            "id",
            "username",
            "email_verified",
            "role",
            "employee_code",
            "department",
            "designation",
        ]
        extra_kwargs = {
            "orcid_id": {"validators": []},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if (
            not self.context.get("self_service")
            and user
            and user.is_authenticated
            and (user.is_superuser or getattr(user, "role", None) in ("ADMIN", User.Role.ADMIN))
        ):
            for field in ["role", "employee_code", "department", "designation"]:
                if field in self.fields:
                    self.fields[field].read_only = False

    def validate_first_name(self, value):
        cleaned = (value or "").strip()
        if self.context.get("self_service") and not cleaned:
            raise serializers.ValidationError("First name cannot be blank.")
        return cleaned

    def validate_last_name(self, value):
        cleaned = (value or "").strip()
        if self.context.get("self_service") and not cleaned:
            raise serializers.ValidationError("Last name cannot be blank.")
        return cleaned

    def validate_email(self, value):
        cleaned = (value or "").strip()
        if self.context.get("self_service") and not cleaned:
            raise serializers.ValidationError("Official email address cannot be blank.")
        if cleaned:
            qs = User.objects.filter(email__iexact=cleaned)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("An account with this email address already exists.")
        return cleaned

    def validate_phone(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        digits = [ch for ch in cleaned if ch.isdigit()]
        if not re.fullmatch(r"[0-9+\-() ]{7,20}", cleaned) or len(digits) < 7 or len(digits) > 15:
            raise serializers.ValidationError(
                "Enter a valid phone number (7 to 15 digits; +, -, spaces, and parentheses allowed)."
            )
        return cleaned

    def validate_employee_code(self, value):
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        qs = User.objects.filter(employee_code__iexact=cleaned)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("An account with this employee code already exists.")
        return cleaned

    def validate_orcid_id(self, value):
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", cleaned):
            raise serializers.ValidationError(
                "Enter a valid ORCID iD in the format 0000-0002-1825-0097."
            )
        qs = User.objects.filter(orcid_id=cleaned)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This ORCID iD is already linked to another account.")
        return cleaned

    def validate_google_scholar_url(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        parsed = urlparse(cleaned)
        if (parsed.scheme != "https" or parsed.hostname != "scholar.google.com"
                or parsed.path.rstrip("/") != "/citations" or not parse_qs(parsed.query).get("user")):
            raise serializers.ValidationError(
                "Enter your public Google Scholar profile URL (https://scholar.google.com/citations?user=...)."
            )
        return cleaned

class RegisterSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=True)
    first_name = serializers.CharField(required=True, max_length=150)
    last_name = serializers.CharField(required=True, max_length=150)
    employee_code = serializers.CharField(required=True, max_length=30)
    department = serializers.CharField(required=True, max_length=120)
    password = serializers.CharField(write_only=True, min_length=12, trim_whitespace=False)

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "first_name",
            "last_name",
            "password",
            "employee_code",
            "department",
            "designation",
            "phone",
            "orcid_id",
        ]
        extra_kwargs = {
            "username": {"validators": []},
            "orcid_id": {"validators": []},
        }

    def validate_username(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("Username is required.")
        username_field = User._meta.get_field("username")
        errors = []
        for validator in username_field.validators:
            try:
                validator(cleaned)
            except DjangoValidationError as exc:
                errors.extend(exc.messages)
        if errors:
            raise serializers.ValidationError(errors)
        if User.objects.filter(username__iexact=cleaned).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return cleaned

    def validate_email(self, value):
        cleaned = (value or "").strip().lower()
        if not cleaned:
            raise serializers.ValidationError("Official email address is required.")
        if User.objects.filter(email__iexact=cleaned).exists():
            raise serializers.ValidationError("An account with this email address already exists.")
        return cleaned

    def validate_first_name(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("First name is required.")
        return cleaned

    def validate_last_name(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("Last name is required.")
        return cleaned

    def validate_employee_code(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("Employee code is required.")
        if User.objects.filter(employee_code__iexact=cleaned).exists():
            raise serializers.ValidationError("An account with this employee code already exists.")
        return cleaned

    def validate_department(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("Department is required.")
        return cleaned

    def validate_designation(self, value):
        return (value or "").strip()

    def validate_phone(self, value):
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        digits = [ch for ch in cleaned if ch.isdigit()]
        if not re.fullmatch(r"[0-9+\-() ]{7,20}", cleaned) or len(digits) < 7 or len(digits) > 15:
            raise serializers.ValidationError(
                "Enter a valid phone number (7 to 15 digits; +, -, spaces, and parentheses allowed)."
            )
        return cleaned

    def validate_orcid_id(self, value):
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", cleaned):
            raise serializers.ValidationError(
                "Enter a valid ORCID iD in the format 0000-0002-1825-0097."
            )
        if User.objects.filter(orcid_id=cleaned).exists():
            raise serializers.ValidationError("This ORCID iD is already linked to another account.")
        return cleaned

    def validate(self, attrs):
        candidate = User(
            username=attrs.get("username", ""),
            email=attrs.get("email", ""),
            first_name=attrs.get("first_name", ""),
            last_name=attrs.get("last_name", ""),
        )
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password")
        for protected_field in ("role", "is_staff", "is_superuser", "email_verified"):
            validated_data.pop(protected_field, None)
        return User.objects.create_user(
            password=password,
            role=User.Role.FACULTY,
            is_staff=False,
            is_superuser=False,
            email_verified=False,
            **validated_data,
        )

class StrongTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        validated = super().validate(attrs)
        if not self.user.email_verified:
            raise serializers.ValidationError(
                {"detail": "Verify your email address before signing in."}
            )
        return validated


EVIDENCE_MEDIA_TYPES = {
    "pdf": ("PDF", "application/pdf", True),
    "png": ("PNG", "image/png", True),
    "jpg": ("JPEG", "image/jpeg", True),
    "jpeg": ("JPEG", "image/jpeg", True),
}


class EvidenceSerializer(serializers.ModelSerializer):
    file = serializers.SerializerMethodField()
    preview_url = serializers.SerializerMethodField()
    file_type = serializers.SerializerMethodField()
    content_type = serializers.SerializerMethodField()
    previewable = serializers.SerializerMethodField()

    class Meta:
        model = EvidenceDocument
        fields = [
            "id",
            "original_name",
            "file_type",
            "content_type",
            "previewable",
            "file",
            "preview_url",
            "uploaded_at",
        ]
        read_only_fields = fields

    def _ext_info(self, obj):
        name = obj.original_name or (obj.file.name if obj.file else "")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        return EVIDENCE_MEDIA_TYPES.get(ext, (ext.upper() or "FILE", "application/octet-stream", False))

    def get_file(self, obj):
        path = reverse("evidence-download", kwargs={"evidence_id": obj.pk})
        request = self.context.get("request")
        return request.build_absolute_uri(path) if request else path

    def get_preview_url(self, obj):
        if not self._ext_info(obj)[2]:
            return None
        path = reverse("evidence-preview", kwargs={"evidence_id": obj.pk})
        request = self.context.get("request")
        return request.build_absolute_uri(path) if request else path

    def get_file_type(self, obj):
        return self._ext_info(obj)[0]

    def get_content_type(self, obj):
        return self._ext_info(obj)[1]

    def get_previewable(self, obj):
        return self._ext_info(obj)[2]



class ActivityRevisionSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.get_full_name", read_only=True)

    class Meta:
        model = ActivityRevision
        fields = ["id", "activity_id", "revision_number", "event_type", "snapshot", "actor", "actor_name", "created_at"]
        read_only_fields = ["id", "activity_id", "revision_number", "event_type", "snapshot", "actor", "actor_name", "created_at"]

class ActivitySerializer(serializers.ModelSerializer):
    evidence = EvidenceSerializer(many=True, read_only=True)
    faculty_name = serializers.CharField(source="faculty.get_full_name", read_only=True)
    category_label = serializers.SerializerMethodField()
    is_locked = serializers.BooleanField(read_only=True)

    class Meta:
        model = Activity
        fields = ["id", "faculty", "faculty_name", "category", "category_label", "title", "description", "activity_date", "end_date", "organizer", "role_or_level", "authors", "journal_or_venue", "doi", "amount", "source", "verification_status", "reviewer_note", "evidence", "is_locked", "created_at"]
        read_only_fields = ["faculty", "verification_status", "reviewer_note", "source", "is_locked", "created_at"]

    def get_category_label(self, obj):
        return obj.get_category_display()

    def validate_category(self, value):
        code = (value or "").strip()
        try:
            validate_category_code(code)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        if code in PREDEFINED_CATEGORY_LABELS:
            return code
        if AppraisalCriterion.objects.filter(category=code).exists():
            return code
        for policy in AppraisalPolicy.objects.filter(status=AppraisalPolicy.Status.APPROVED):
            if isinstance(policy.rules, dict) and code in policy.rules:
                return code
        raise serializers.ValidationError(
            f"Unknown or unconfigured activity category '{code}'. Configure it in an appraisal policy or criteria first."
        )

class PeriodSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(required=False, default=False)
    is_archived = serializers.BooleanField(read_only=True)
    archived_at = serializers.DateTimeField(read_only=True)
    submission_count = serializers.SerializerMethodField()
    policy_count = serializers.SerializerMethodField()
    effective_policy_id = serializers.SerializerMethodField()
    effective_policy_version = serializers.SerializerMethodField()
    effective_policy_activated_at = serializers.SerializerMethodField()
    has_effective_policy = serializers.SerializerMethodField()
    policy_warning = serializers.SerializerMethodField()

    class Meta:
        model = AppraisalPeriod
        fields = [
            "id",
            "name",
            "start_date",
            "end_date",
            "is_active",
            "is_archived",
            "archived_at",
            "submission_count",
            "policy_count",
            "effective_policy_id",
            "effective_policy_version",
            "effective_policy_activated_at",
            "has_effective_policy",
            "policy_warning",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "is_archived",
            "archived_at",
            "submission_count",
            "policy_count",
            "effective_policy_id",
            "effective_policy_version",
            "effective_policy_activated_at",
            "has_effective_policy",
            "policy_warning",
            "created_at",
        ]

    def _effective_policy(self, obj):
        cache = self.context.setdefault("_effective_policies", {})
        if obj.pk not in cache:
            cache[obj.pk] = get_effective_policy(obj)
        return cache[obj.pk]

    def get_submission_count(self, obj):
        if "submission_count" in obj.__dict__:
            return obj.__dict__["submission_count"]
        return obj.submissions.count()

    def get_policy_count(self, obj):
        if "policy_count" in obj.__dict__:
            return obj.__dict__["policy_count"]
        return obj.policies.count()

    def get_effective_policy_id(self, obj):
        policy = self._effective_policy(obj)
        return policy.pk if policy is not None else None

    def get_effective_policy_version(self, obj):
        policy = self._effective_policy(obj)
        return policy.version if policy is not None else None

    def get_effective_policy_activated_at(self, obj):
        policy = self._effective_policy(obj)
        return policy.activated_at if policy is not None else None

    def get_has_effective_policy(self, obj):
        return self._effective_policy(obj) is not None

    def get_policy_warning(self, obj):
        if self._effective_policy(obj) is not None:
            return None
        return (
            f"No approved appraisal policy is configured for {obj.name}. "
            "Create and approve one on the Criteria page."
        )

    def validate(self, attrs):
        if self.instance is not None and self.instance.is_archived and attrs.get("is_active"):
            raise serializers.ValidationError(
                {"is_active": "Archived appraisal periods cannot be active."}
            )
        start_date = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end_date = attrs.get("end_date", getattr(self.instance, "end_date", None))
        if start_date and end_date and end_date <= start_date:
            raise serializers.ValidationError(
                {"end_date": "End date must be after start date."}
            )
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                period = validated_data.get("period")
                if period is not None:
                    locked_period = AppraisalPeriod.objects.select_for_update().get(pk=period.pk)
                    if not hasattr(self, "initial_data") or self.initial_data.get("version") in (None, ""):
                        max_version = locked_period.policies.aggregate(max_v=Max("version"))["max_v"] or 0
                        validated_data["version"] = max_version + 1
                return super().create(validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

class CriterionSerializer(serializers.ModelSerializer):
    category_label = serializers.CharField(source="get_category_display", read_only=True)
    max_points = serializers.DecimalField(
        max_digits=7, decimal_places=2, required=False, allow_null=True
    )

    class Meta:
        model = AppraisalCriterion
        fields = [
            "id",
            "category",
            "label",
            "category_label",
            "points_per_item",
            "max_points",
            "description",
            "is_enabled",
        ]
        read_only_fields = ["id", "category_label"]
        extra_kwargs = {
            "category": {"validators": []},
        }

    def validate_category(self, value):
        code = (value or "").strip()
        try:
            validate_category_code(code)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        qs = AppraisalCriterion.objects.filter(category__iexact=code)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("An appraisal criterion with this category identifier already exists.")
        return code

    def validate(self, attrs):
        points = attrs.get(
            "points_per_item",
            getattr(self.instance, "points_per_item", None),
        )
        max_points = (
            attrs["max_points"]
            if "max_points" in attrs
            else getattr(self.instance, "max_points", None)
        )
        is_enabled = attrs.get(
            "is_enabled",
            getattr(self.instance, "is_enabled", True),
        )
        errors = {}
        if points is not None and points < 0:
            errors["points_per_item"] = "Points per item must be zero or greater."
        if max_points is not None and max_points < 0:
            errors["max_points"] = "Maximum category score must be zero or greater, or null for no limit."
        if (
            not errors
            and is_enabled
            and max_points is not None
            and points is not None
            and points > 0
            and max_points < points
        ):
            errors["max_points"] = "Maximum category score cannot be less than points per item for an enabled category."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                period = validated_data.get("period")
                if period is not None:
                    locked_period = AppraisalPeriod.objects.select_for_update().get(pk=period.pk)
                    if not hasattr(self, "initial_data") or self.initial_data.get("version") in (None, ""):
                        max_version = locked_period.policies.aggregate(max_v=Max("version"))["max_v"] or 0
                        validated_data["version"] = max_version + 1
                return super().create(validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

class AppraisalPolicySerializer(serializers.ModelSerializer):
    period = serializers.PrimaryKeyRelatedField(
        queryset=AppraisalPeriod.objects.all(), required=False
    )
    version = serializers.IntegerField(min_value=1, required=False)
    rules = serializers.JSONField(required=False)
    period_name = serializers.CharField(source="period.name", read_only=True)
    period_is_active = serializers.BooleanField(source="period.is_active", read_only=True)
    approved_by_name = serializers.SerializerMethodField()
    submission_count = serializers.SerializerMethodField()
    lifecycle_status = serializers.SerializerMethodField()
    lifecycle_label = serializers.SerializerMethodField()

    class Meta:
        model = AppraisalPolicy
        fields = [
            "id",
            "period",
            "period_name",
            "period_is_active",
            "version",
            "rules",
            "status",
            "is_active",
            "activated_at",
            "superseded_at",
            "superseded_by",
            "parent_policy",
            "submission_count",
            "approved_by",
            "approved_by_name",
            "approved_at",
            "lifecycle_status",
            "lifecycle_label",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "period_name",
            "period_is_active",
            "status",
            "is_active",
            "activated_at",
            "superseded_at",
            "superseded_by",
            "parent_policy",
            "submission_count",
            "approved_by",
            "approved_by_name",
            "approved_at",
            "lifecycle_status",
            "lifecycle_label",
            "created_at",
        ]
        validators = []

    def _active_period(self):
        if "active_period" not in self.context:
            try:
                self.context["active_period"] = get_active_appraisal_period()
            except DjangoValidationError:
                self.context["active_period"] = None
        return self.context["active_period"]

    def get_approved_by_name(self, obj):
        if not obj.approved_by_id or not obj.approved_by:
            return None
        return obj.approved_by.get_full_name() or obj.approved_by.username

    def get_submission_count(self, obj):
        if "submission_count" in obj.__dict__:
            return obj.__dict__["submission_count"]
        return obj.submissions.count()

    def get_lifecycle_status(self, obj):
        return get_policy_lifecycle(obj, active_period=self._active_period())[0]

    def get_lifecycle_label(self, obj):
        return get_policy_lifecycle(obj, active_period=self._active_period())[1]

    def validate_rules(self, value):
        try:
            validate_policy_rules(value, require_all_predefined=False)
        except DjangoValidationError as error:
            detail = error.message_dict.get("rules") if hasattr(error, "message_dict") else error.messages
            raise serializers.ValidationError(detail) from error
        return value

    def validate(self, attrs):
        if self.instance is None:
            period = attrs.get("period")
            if period is None:
                try:
                    period = get_active_appraisal_period()
                except DjangoValidationError as error:
                    raise serializers.ValidationError({"period": error.messages[0]}) from error
                if period is None:
                    raise serializers.ValidationError(
                        {"period": "No active appraisal period is configured. Activate an appraisal period before creating a policy draft."}
                    )
                attrs["period"] = period
            if attrs.get("version") is None:
                max_version = period.policies.aggregate(max_v=Max("version"))["max_v"] or 0
                attrs["version"] = max_version + 1
        elif "period" in attrs and attrs["period"] != self.instance.period:
            raise serializers.ValidationError(
                {"period": "Cannot transfer an existing policy draft to another appraisal period."}
            )
        period_check = attrs.get("period", getattr(self.instance, "period", None))
        version_check = attrs.get("version", getattr(self.instance, "version", None))
        if period_check is not None and version_check is not None:
            conflict_qs = AppraisalPolicy.objects.filter(
                period=period_check, version=version_check
            )
            if self.instance is not None:
                conflict_qs = conflict_qs.exclude(pk=self.instance.pk)
            if conflict_qs.exists():
                raise serializers.ValidationError(
                    "A policy with this appraisal period and version already exists."
                )
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                period = validated_data.get("period")
                if period is not None:
                    locked_period = AppraisalPeriod.objects.select_for_update().get(pk=period.pk)
                    if not hasattr(self, "initial_data") or self.initial_data.get("version") in (None, ""):
                        max_version = locked_period.policies.aggregate(max_v=Max("version"))["max_v"] or 0
                        validated_data["version"] = max_version + 1
                return super().create(validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict if hasattr(error, "message_dict") else error.messages
            ) from error

class ReviewSerializer(serializers.ModelSerializer):
    reviewer_name = serializers.SerializerMethodField()
    reviewer_role = serializers.CharField(source="reviewer.get_role_display", read_only=True)
    decision_label = serializers.CharField(source="get_decision_display", read_only=True)

    class Meta:
        model = Review
        fields = [
            "id",
            "reviewer_name",
            "reviewer_role",
            "decision",
            "decision_label",
            "comments",
            "created_at",
        ]
        read_only_fields = fields

    def get_reviewer_name(self, obj):
        if not obj.reviewer_id or not obj.reviewer:
            return "Reviewer"
        return obj.reviewer.get_full_name() or obj.reviewer.username

class SubmissionSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppraisalSubmissionSnapshot
        fields = [
            "id",
            "version_number",
            "policy",
            "total_score",
            "score_snapshot",
            "faculty_statement",
            "submitted_by",
            "created_at",
        ]
        read_only_fields = fields

class SubmissionSerializer(serializers.ModelSerializer):
    faculty_name = serializers.CharField(source="faculty.get_full_name", read_only=True)
    employee_code = serializers.CharField(source="faculty.employee_code", read_only=True)
    department = serializers.CharField(source="faculty.department", read_only=True)
    designation = serializers.CharField(source="faculty.designation", read_only=True)
    period_name = serializers.CharField(source="period.name", read_only=True)
    reviews = ReviewSerializer(many=True, read_only=True)
    snapshots = SubmissionSnapshotSerializer(many=True, read_only=True)
    class Meta:
        model = AppraisalSubmission
        fields = ["id", "faculty", "faculty_name", "employee_code", "department", "designation", "period", "period_name", "policy", "status", "total_score", "score_snapshot", "snapshots", "faculty_statement", "submitted_at", "updated_at", "reviews"]
        read_only_fields = ["faculty", "policy", "status", "total_score", "score_snapshot", "snapshots", "submitted_at", "updated_at"]

class NotificationSerializer(serializers.ModelSerializer):
    notification_type = serializers.SerializerMethodField()
    type_label = serializers.SerializerMethodField()
    reference_type = serializers.SerializerMethodField()
    reference_id = serializers.SerializerMethodField()
    target_path = serializers.SerializerMethodField()
    target_label = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "notification_type",
            "type_label",
            "message",
            "is_read",
            "created_at",
            "reference_type",
            "reference_id",
            "target_path",
            "target_label",
        ]
        read_only_fields = fields

    def _resolved_type(self, obj):
        explicit = obj.notification_type or Notification.Type.GENERAL
        if explicit != Notification.Type.GENERAL:
            label = dict(Notification.Type.choices).get(explicit, "General update")
            return explicit, label
        text = obj.message or ""
        if text.startswith('Your activity "'):
            return Notification.Type.ACTIVITY_VERIFICATION, dict(Notification.Type.choices)[Notification.Type.ACTIVITY_VERIFICATION]
        if "submitted an appraisal" in text:
            return Notification.Type.REVIEW_PENDING, dict(Notification.Type.choices)[Notification.Type.REVIEW_PENDING]
        if text.startswith("Your appraisal for "):
            return Notification.Type.APPRAISAL_SUBMITTED, dict(Notification.Type.choices)[Notification.Type.APPRAISAL_SUBMITTED]
        if text.startswith("Your appraisal status changed"):
            return Notification.Type.APPRAISAL_REVIEW, dict(Notification.Type.choices)[Notification.Type.APPRAISAL_REVIEW]
        return Notification.Type.GENERAL, dict(Notification.Type.choices)[Notification.Type.GENERAL]

    def _resolved_reference(self, obj):
        recipient = obj.user
        if obj.activity_id and obj.activity is not None:
            activity = obj.activity
            if (
                (recipient.role == "FACULTY" and activity.faculty_id == recipient.pk)
                or recipient.role == "ADMIN"
                or recipient.is_superuser
                or (recipient.role == "HOD" and activity.faculty.department == recipient.department)
            ):
                return (
                    "activity",
                    activity.pk,
                    f"/activities?activity={activity.pk}",
                    "View activity",
                )
        if obj.submission_id and obj.submission is not None:
            submission = obj.submission
            if recipient.role == "FACULTY" and submission.faculty_id == recipient.pk:
                return (
                    "submission",
                    submission.pk,
                    f"/appraisal?submission={submission.pk}",
                    "View appraisal",
                )
            if (
                recipient.role == "ADMIN"
                or recipient.is_superuser
                or (recipient.role == "HOD" and submission.faculty.department == recipient.department)
            ):
                return (
                    "submission",
                    submission.pk,
                    f"/reviews?submission={submission.pk}",
                    "Review submission",
                )
        return None, None, None, None

    def get_notification_type(self, obj):
        return self._resolved_type(obj)[0]

    def get_type_label(self, obj):
        return self._resolved_type(obj)[1]

    def get_reference_type(self, obj):
        return self._resolved_reference(obj)[0]

    def get_reference_id(self, obj):
        return self._resolved_reference(obj)[1]

    def get_target_path(self, obj):
        return self._resolved_reference(obj)[2]

    def get_target_label(self, obj):
        return self._resolved_reference(obj)[3]
