import hashlib
import logging
import math
import os
import re
import secrets
import time
import uuid
from datetime import date, timedelta
from io import BytesIO, StringIO
from urllib.parse import quote
from xml.sax.saxutils import escape
from PIL import Image, UnidentifiedImageError
import requests
from django.contrib.auth import get_user_model
from django.contrib.auth import password_validation
import csv
from django.core.cache import cache
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import get_valid_filename
from django.db import transaction
from django.db import DatabaseError, connection
from rest_framework import generics, status, viewsets, filters
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.exceptions import Throttled
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.viewsets import ModelViewSet
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, LongTable, TableStyle
from .models import Activity, EvidenceDocument, AppraisalPeriod, AppraisalSubmission, Review, Notification, AppraisalCriterion, AppraisalPolicy, GoogleSSOLoginTicket, is_activity_locked_for_faculty, validate_policy_rules
from .serializers import RegisterSerializer, UserSerializer, ActivitySerializer, EvidenceSerializer, PeriodSerializer, SubmissionSerializer, ReviewSerializer, NotificationSerializer, CriterionSerializer, AppraisalPolicySerializer, StrongTokenObtainPairSerializer
from .permissions import IsReviewerOrAdmin, IsAdminRole, IsActivityOwnerOrAdmin
from .services import (
    activate_appraisal_period,
    approve_and_activate_policy,
    build_institutional_analytics,
    build_rules_from_criteria,
    calculate_appraisal,
    create_policy_revision,
    delete_or_archive_appraisal_period,
    delete_or_archive_policy,
    get_active_appraisal_period,
    get_approved_policy,
    get_available_categories,
    get_effective_policy,
    recalculate_editable_submissions_for_period,
    recalculate_submission_score,
    record_audit_event,
    scan_uploaded_file,
    submit_or_resubmit_appraisal,
    synchronize_period_effective_policy,
)
from django.conf import settings
from .account_services import (
    reset_user_password,
    send_alert_email,
    send_email_verification,
    send_password_reset,
    verify_email_token,
)

User = get_user_model()
logger = logging.getLogger(__name__)


def create_workflow_notification(
    user,
    *,
    message,
    notification_type=Notification.Type.GENERAL,
    activity=None,
    submission=None,
    email_subject=None,
    email_message=None,
):
    notification = Notification.objects.create(
        user=user,
        notification_type=notification_type,
        message=(message or "")[:300],
        activity=activity,
        submission=submission,
    )
    if user.email and getattr(settings, "EMAIL_ALERTS_ENABLED", False):
        send_alert_email(
            user,
            subject=email_subject or "FacultyAdvance workflow update",
            message=email_message or message,
        )
    return notification


def _database_is_available():
    try:
        connection.ensure_connection()
    except DatabaseError:
        return False
    return True


class HealthCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = []

    def get(self, request):
        if not _database_is_available():
            return Response(
                {"status": "unavailable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"status": "ok"})


class BackendRootView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        db_ok = _database_is_available()
        return Response(
            {
                "application": "FacultyAdvance",
                "service": "backend",
                "status": "ok" if db_ok else "unavailable",
                "endpoints": {
                    "api": "/api/",
                    "health": "/api/health/",
                    "admin": "/django-admin/",
                },
            },
            status=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        )


class GoogleSSOStartView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def get(self, request):
        from django.conf import settings
        if not all((settings.GOOGLE_SSO_CLIENT_ID, settings.GOOGLE_SSO_CLIENT_SECRET,
                    settings.GOOGLE_SSO_WORKSPACE_DOMAIN, settings.GOOGLE_SSO_REDIRECT_URI)):
            return Response({"detail": "Google Workspace sign-in is not configured."}, status=503)
        from authlib.integrations.django_client import OAuth
        oauth = OAuth()
        google = oauth.register(
            name="google",
            client_id=settings.GOOGLE_SSO_CLIENT_ID,
            client_secret=settings.GOOGLE_SSO_CLIENT_SECRET,
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile", "timeout": 10},
        )
        try:
            return google.authorize_redirect(
                request,
                settings.GOOGLE_SSO_REDIRECT_URI,
                hd=settings.GOOGLE_SSO_WORKSPACE_DOMAIN,
            )
        except Exception:
            logger.exception("Google Workspace OAuth redirect initialization failed.")
            return Response(
                {"detail": "Google Workspace sign-in is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )


class GoogleSSOCallbackView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def get(self, request):
        from django.conf import settings
        if not settings.GOOGLE_SSO_CLIENT_ID:
            return Response({"detail": "Google Workspace sign-in is not configured."}, status=503)
        from authlib.integrations.django_client import OAuth
        oauth = OAuth()
        google = oauth.register(
            name="google",
            client_id=settings.GOOGLE_SSO_CLIENT_ID,
            client_secret=settings.GOOGLE_SSO_CLIENT_SECRET,
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile", "timeout": 10},
        )
        try:
            token = google.authorize_access_token(request)
            identity = token.get("userinfo") or google.userinfo(token=token)
            email = str(identity.get("email", "")).strip().lower()
            hosted_domain = str(identity.get("hd", "")).strip().lower()
            email_verified = identity.get("email_verified") is True or identity.get("email_verified") == "true"
            if (not email_verified or not email or hosted_domain != settings.GOOGLE_SSO_WORKSPACE_DOMAIN
                    or email.rsplit("@", 1)[-1] != settings.GOOGLE_SSO_WORKSPACE_DOMAIN):
                return Response({"detail": "Use a verified account from your configured Google Workspace domain."}, status=403)
            matches = User.objects.filter(email__iexact=email, is_active=True)
            if matches.count() != 1:
                return Response({"detail": "This Google account is not linked to one active institutional account. Contact your administrator."}, status=403)
            user = matches.get()
            raw_ticket = secrets.token_urlsafe(32)
            GoogleSSOLoginTicket.objects.create(
                user=user,
                token_hash=hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest(),
                expires_at=timezone.now() + timedelta(seconds=90),
            )
            record_audit_event(actor=user, event_type="google_sso_login", instance=user)
            from django.shortcuts import redirect
            from urllib.parse import urlencode
            return redirect(f"{settings.GOOGLE_SSO_FRONTEND_CALLBACK}?{urlencode({'ticket': raw_ticket})}")
        except Exception:
            logger.exception("Google Workspace OAuth callback failed.")
            return Response({"detail": "Google sign-in failed. Try again or contact your administrator."}, status=400)


class GoogleSSOCompleteView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        raw_ticket = str(request.data.get("ticket", ""))
        if not raw_ticket or len(raw_ticket) > 128:
            return Response({"detail": "A valid sign-in ticket is required."}, status=400)
        digest = hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest()
        with transaction.atomic():
            ticket = GoogleSSOLoginTicket.objects.select_for_update().filter(token_hash=digest).first()
            if not ticket or ticket.consumed_at or ticket.expires_at <= timezone.now():
                return Response({"detail": "This sign-in ticket is invalid or expired. Start again."}, status=400)
            ticket.consumed_at = timezone.now()
            ticket.save(update_fields=["consumed_at"])
            user = ticket.user
            if not user.is_active:
                return Response({"detail": "This account is inactive."}, status=403)
            from rest_framework_simplejwt.tokens import RefreshToken
            refresh = RefreshToken.for_user(user)
            return Response({
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": UserSerializer(user).data,
            })


class RegistrationAttemptLimiter:
    """Cache-backed failed registration attempt counter and cooldown enforcer per client."""

    cache_prefix = "registration_failed_attempts"

    @staticmethod
    def _limits():
        max_attempts = max(1, int(getattr(settings, "REGISTRATION_MAX_FAILED_ATTEMPTS", 3)))
        cooldown_seconds = max(1, int(getattr(settings, "REGISTRATION_COOLDOWN_SECONDS", 30)))
        window_seconds = max(
            cooldown_seconds,
            int(getattr(settings, "REGISTRATION_ATTEMPT_WINDOW_SECONDS", 300)),
        )
        return max_attempts, cooldown_seconds, window_seconds

    def _cache_key(self, request):
        ident = AnonRateThrottle().get_ident(request) or "unknown"
        return f"{self.cache_prefix}:{ident}"

    @staticmethod
    def _build_status(*, failed_attempts, max_attempts, cooldown_seconds, cooldown_until, now):
        remaining_seconds = max(0, int(math.ceil(cooldown_until - now))) if cooldown_until > now else 0
        cooldown_active = remaining_seconds > 0
        remaining_attempts = 0 if cooldown_active else max(0, max_attempts - failed_attempts)
        return {
            "failed_attempts": failed_attempts,
            "max_attempts": max_attempts,
            "remaining_attempts": remaining_attempts,
            "cooldown_active": cooldown_active,
            "cooldown_seconds": cooldown_seconds,
            "remaining_seconds": remaining_seconds,
            "retry_after": remaining_seconds if cooldown_active else 0,
        }

    def get_status(self, request):
        max_attempts, cooldown_seconds, window_seconds = self._limits()
        now = time.time()
        key = self._cache_key(request)
        state = cache.get(key)
        if not isinstance(state, dict):
            return self._build_status(
                failed_attempts=0,
                max_attempts=max_attempts,
                cooldown_seconds=cooldown_seconds,
                cooldown_until=0.0,
                now=now,
            )
        window_started_at = float(state.get("window_started_at", now))
        cooldown_until = float(state.get("cooldown_until", 0.0))
        failed_attempts = int(state.get("failed_attempts", 0))
        if (cooldown_until and now >= cooldown_until) or (now - window_started_at >= window_seconds):
            cache.delete(key)
            return self._build_status(
                failed_attempts=0,
                max_attempts=max_attempts,
                cooldown_seconds=cooldown_seconds,
                cooldown_until=0.0,
                now=now,
            )
        return self._build_status(
            failed_attempts=failed_attempts,
            max_attempts=max_attempts,
            cooldown_seconds=cooldown_seconds,
            cooldown_until=cooldown_until,
            now=now,
        )

    def record_failure(self, request):
        max_attempts, cooldown_seconds, window_seconds = self._limits()
        now = time.time()
        key = self._cache_key(request)
        state = cache.get(key)
        if not isinstance(state, dict):
            state = None
        else:
            window_started_at = float(state.get("window_started_at", now))
            cooldown_until = float(state.get("cooldown_until", 0.0))
            if (cooldown_until and now >= cooldown_until) or (now - window_started_at >= window_seconds):
                state = None

        if state is None:
            failed_attempts = 1
            window_started_at = now
            cooldown_until = 0.0
        else:
            failed_attempts = int(state.get("failed_attempts", 0)) + 1
            window_started_at = float(state.get("window_started_at", now))
            cooldown_until = float(state.get("cooldown_until", 0.0))

        if failed_attempts >= max_attempts:
            cooldown_until = now + cooldown_seconds
            ttl = cooldown_seconds + 1
        else:
            elapsed = max(0, int(now - window_started_at))
            ttl = max(1, window_seconds - elapsed)

        cache.set(
            key,
            {
                "failed_attempts": failed_attempts,
                "window_started_at": window_started_at,
                "cooldown_until": cooldown_until,
            },
            timeout=ttl,
        )
        return self._build_status(
            failed_attempts=failed_attempts,
            max_attempts=max_attempts,
            cooldown_seconds=cooldown_seconds,
            cooldown_until=cooldown_until,
            now=now,
        )

    def reset(self, request):
        cache.delete(self._cache_key(request))


registration_limiter = RegistrationAttemptLimiter()


def _cooldown_message(seconds):
    unit = "second" if seconds == 1 else "seconds"
    return f"Too many registration attempts. Please try again in {seconds} {unit}."


class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle, ScopedRateThrottle]
    throttle_scope = "registration"

    def get_throttles(self):
        if getattr(self.request, "method", "GET") == "GET":
            return [AnonRateThrottle()]
        return super().get_throttles()

    def _scoped_throttle_wait(self, request):
        throttle = ScopedRateThrottle()
        throttle.scope = self.throttle_scope
        rate = throttle.get_rate()
        if not rate:
            return 0
        throttle.rate = rate
        throttle.num_requests, throttle.duration = throttle.parse_rate(rate)
        key = throttle.get_cache_key(request, self)
        if key is None:
            return 0
        history = throttle.cache.get(key, [])
        now = throttle.timer()
        while history and history[-1] <= now - throttle.duration:
            history.pop()
        if len(history) >= throttle.num_requests:
            remaining = throttle.duration - (now - history[-1])
            return max(1, int(math.ceil(remaining)))
        return 0

    def handle_exception(self, exc):
        if isinstance(exc, Throttled):
            max_attempts = max(1, int(getattr(settings, "REGISTRATION_MAX_FAILED_ATTEMPTS", 3)))
            cooldown_seconds = max(1, int(getattr(settings, "REGISTRATION_COOLDOWN_SECONDS", 30)))
            wait = max(1, int(math.ceil(exc.wait or cooldown_seconds)))
            response = Response(
                {
                    "detail": _cooldown_message(wait),
                    "retry_after": wait,
                    "remaining_seconds": wait,
                    "remaining_attempts": 0,
                    "max_attempts": max_attempts,
                    "cooldown_seconds": cooldown_seconds,
                    "cooldown_active": True,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            response["Retry-After"] = str(wait)
            return response
        return super().handle_exception(exc)

    def get(self, request, *args, **kwargs):
        status_payload = registration_limiter.get_status(request)
        scoped_wait = self._scoped_throttle_wait(request)
        if scoped_wait > status_payload["remaining_seconds"]:
            status_payload = {
                **status_payload,
                "cooldown_active": True,
                "remaining_attempts": 0,
                "remaining_seconds": scoped_wait,
                "retry_after": scoped_wait,
                "detail": _cooldown_message(scoped_wait),
            }
        elif status_payload["cooldown_active"]:
            status_payload["detail"] = _cooldown_message(status_payload["remaining_seconds"])
        response = Response(status_payload, status=status.HTTP_200_OK)
        if status_payload["cooldown_active"]:
            response["Retry-After"] = str(status_payload["retry_after"])
        return response

    def create(self, request, *args, **kwargs):
        if not settings.PUBLIC_REGISTRATION_ENABLED:
            return Response(
                {"detail": "Public registration is disabled. Contact your institution's administrator."},
                status=status.HTTP_403_FORBIDDEN,
            )
        current_status = registration_limiter.get_status(request)
        if current_status["cooldown_active"]:
            wait = current_status["retry_after"]
            response = Response(
                {
                    "detail": _cooldown_message(wait),
                    **current_status,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            response["Retry-After"] = str(wait)
            return response

        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            failure_state = registration_limiter.record_failure(request)
            payload = {**serializer.errors, **failure_state}
            if failure_state["cooldown_active"]:
                payload["detail"] = _cooldown_message(failure_state["retry_after"])
            response = Response(payload, status=status.HTTP_400_BAD_REQUEST)
            response["X-Registration-Remaining-Attempts"] = str(failure_state["remaining_attempts"])
            if failure_state["cooldown_active"]:
                response["Retry-After"] = str(failure_state["retry_after"])
            return response

        user = serializer.save()
        registration_limiter.reset(request)
        record_audit_event(
            actor=user,
            event_type="account_registered",
            instance=user,
            details={"role": user.role},
        )
        try:
            send_email_verification(user)
        except Exception:
            logger.exception("Verification email delivery failed for user id %s.", user.pk)
            if settings.DEBUG:
                return Response(
                    {"detail": "Account created locally. Use the verification link printed in the backend terminal, or request another verification email."},
                    status=status.HTTP_201_CREATED,
                )
            return Response(
                {"detail": "Account created, but verification email could not be sent. Please request a new verification email."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(
            {"detail": "Account created. Check your email to verify the address before signing in."},
            status=status.HTTP_201_CREATED,
        )


class VerifyEmailView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "email"

    def post(self, request):
        token = request.data.get("token", "")
        try:
            user = verify_email_token(token)
        except (signing.BadSignature, User.DoesNotExist, KeyError, TypeError):
            return Response(
                {"detail": "Verification link is invalid or expired."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        record_audit_event(actor=user, event_type="email_verified", instance=user)
        return Response({"detail": "Email verified. You can now sign in."})


class ResendVerificationView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "email"

    def post(self, request):
        email = request.data.get("email", "").strip()
        user = User.objects.filter(email__iexact=email, is_active=True, email_verified=False).first()
        if user:
            try:
                send_email_verification(user)
            except Exception:
                logger.exception("Verification email delivery failed for user id %s.", user.pk)
                return Response(
                    {"detail": "Email delivery is temporarily unavailable. Please try again later."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        return Response({"detail": "If the account needs verification, an email will be sent."})


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "email"

    def post(self, request):
        email = request.data.get("email", "").strip()
        user = User.objects.filter(email__iexact=email, is_active=True, email_verified=True).first()
        if user:
            try:
                send_password_reset(user)
            except Exception:
                logger.exception("Password reset email delivery failed for user id %s.", user.pk)
                return Response(
                    {"detail": "Email delivery is temporarily unavailable. Please try again later."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        return Response({"detail": "If a verified account exists for that email, reset instructions will be sent."})


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        uid = request.data.get("uid", "")
        token = request.data.get("token", "")
        password = request.data.get("new_password", "")
        try:
            from django.utils.encoding import force_str
            from django.utils.http import urlsafe_base64_decode
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)), is_active=True)
            password_validation.validate_password(password, user)
            user = reset_user_password(uid=uid, token=token, password=password)
        except (User.DoesNotExist, ValueError, TypeError, DjangoValidationError):
            user = None
        if user is None:
            return Response(
                {"detail": "Password reset link is invalid or expired, or the password does not meet requirements."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        record_audit_event(actor=user, event_type="password_reset", instance=user)
        return Response({"detail": "Password updated. You can sign in with the new password."})


class SecureTokenObtainPairView(TokenObtainPairView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"
    serializer_class = StrongTokenObtainPairSerializer


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        refresh_token = (request.data.get("refresh") or "").strip() if isinstance(request.data, dict) else ""
        if refresh_token:
            try:
                token = RefreshToken(refresh_token)
                token.blacklist()
            except (TokenError, AttributeError):
                pass
        record_audit_event(actor=request.user, event_type="user_logout", instance=request.user)
        return Response({"detail": "Signed out."}, status=status.HTTP_200_OK)

class MeView(APIView):
    def get(self, request):
        request.user.refresh_from_db()
        return Response(
            UserSerializer(
                request.user,
                context={"request": request, "self_service": True},
            ).data
        )

    def patch(self, request):
        previous_email = request.user.email
        serializer = UserSerializer(
            request.user,
            data=request.data,
            partial=True,
            context={"request": request, "self_service": True},
        )
        serializer.is_valid(raise_exception=True)
        changed_fields = sorted(serializer.validated_data.keys())
        user = serializer.save()
        if user.email != previous_email:
            user.email_verified = False
            user.save(update_fields=["email_verified"])
            try:
                send_email_verification(user)
            except Exception:
                logger.exception("Verification email delivery failed for user id %s.", user.pk)
                return Response(
                    {"detail": "Profile saved, but email verification could not be sent. Request a verification email later."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        record_audit_event(
            actor=user,
            event_type="profile_updated",
            instance=user,
            details={"email_changed": user.email != previous_email, "changed_fields": changed_fields},
        )
        user.refresh_from_db()
        return Response(
            UserSerializer(
                user,
                context={"request": request, "self_service": True},
            ).data
        )

class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all().order_by("id")
    serializer_class = UserSerializer
    permission_classes = [IsAdminRole]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["username", "first_name", "last_name", "employee_code", "department"]
    ordering_fields = ["username", "first_name", "last_name", "department", "date_joined"]

    def get_queryset(self):
        qs = super().get_queryset()
        role = (self.request.query_params.get("role") or "").strip().upper()
        if role in {choice for choice, _ in User.Role.choices}:
            qs = qs.filter(role=role)
        return qs

    def perform_create(self, serializer):
        user = serializer.save()
        record_audit_event(
            actor=self.request.user,
            event_type="account_provisioned",
            instance=user,
            details={"role": user.role},
        )

    def perform_update(self, serializer):
        user = serializer.save()
        changed_fields = sorted(serializer.validated_data.keys())
        record_audit_event(
            actor=self.request.user,
            event_type="account_updated",
            instance=user,
            details={"changed_fields": changed_fields},
        )

class PrivacyExportView(APIView):
    def get(self, request):
        user = request.user
        activities = Activity.objects.filter(faculty=user).prefetch_related("evidence")
        submissions = AppraisalSubmission.objects.filter(faculty=user).select_related(
            "period", "policy"
        ).prefetch_related("reviews", "snapshots")
        notifications = Notification.objects.filter(user=user).select_related(
            "user", "activity__faculty", "submission__faculty"
        )
        record_audit_event(
            actor=user,
            event_type="personal_data_exported",
            instance=user,
        )
        response = Response({
            "exported_at": timezone.now().isoformat(),
            "profile": UserSerializer(user).data,
            "activities": ActivitySerializer(
                activities, many=True, context={"request": request}
            ).data,
            "submissions": SubmissionSerializer(
                submissions, many=True, context={"request": request}
            ).data,
            "notifications": NotificationSerializer(
                notifications, many=True, context={"request": request}
            ).data,
        })
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

class ActivityViewSet(viewsets.ModelViewSet):
    serializer_class = ActivitySerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["title", "doi", "journal_or_venue", "organizer", "faculty__employee_code", "faculty__first_name", "faculty__last_name"]
    ordering_fields = ["activity_date", "title", "created_at", "verification_status"]
    def get_queryset(self):
        user = self.request.user
        qs = Activity.objects.select_related("faculty").prefetch_related("evidence")
        if user.is_superuser or user.role == "ADMIN":
            pass
        elif user.role == "HOD":
            qs = qs.filter(faculty__department=user.department)
        else:
            qs = qs.filter(faculty=user)
        category = self.request.query_params.get("category")
        if category:
            qs = qs.filter(category=category)
        verification = self.request.query_params.get("verification_status")
        if verification:
            qs = qs.filter(verification_status=verification)
        faculty_id = self.request.query_params.get("faculty")
        if faculty_id:
            qs = qs.filter(faculty_id=faculty_id)
        return qs
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        activity_date = serializer.validated_data.get("activity_date") or timezone.localdate()
        if request.user.role == "FACULTY" and is_activity_locked_for_faculty(request.user, activity_date):
            return Response(
                {"detail": "Activities for this appraisal period are locked because an appraisal has been submitted."},
                status=status.HTTP_409_CONFLICT,
            )
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        activity = serializer.save(faculty=self.request.user)
        record_audit_event(
            actor=self.request.user,
            event_type="activity_created",
            instance=activity,
            details={"category": activity.category},
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        if request.user.role == "FACULTY" and is_activity_locked_for_faculty(instance.faculty, instance.activity_date):
            return Response(
                {"detail": "This activity is locked because the faculty appraisal for this period has been submitted."},
                status=status.HTTP_409_CONFLICT,
            )
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        new_date = serializer.validated_data.get("activity_date")
        if new_date and new_date != instance.activity_date and request.user.role == "FACULTY" and is_activity_locked_for_faculty(instance.faculty, new_date):
            return Response(
                {"detail": "Cannot move an activity into a locked appraisal period."},
                status=status.HTTP_409_CONFLICT,
            )
        self.perform_update(serializer)
        return Response(serializer.data)

    def perform_update(self, serializer):
        activity = serializer.instance
        if self.request.user.role == "FACULTY" and is_activity_locked_for_faculty(activity.faculty, activity.activity_date):
            raise DjangoValidationError("This activity is frozen because the faculty appraisal has already been submitted.")
        changed_fields = sorted(serializer.validated_data.keys())
        activity = serializer.save(actor=self.request.user)
        record_audit_event(
            actor=self.request.user,
            event_type="activity_updated",
            instance=activity,
            details={"changed_fields": changed_fields},
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if request.user.role == "FACULTY" and is_activity_locked_for_faculty(instance.faculty, instance.activity_date):
            return Response(
                {"detail": "This activity is locked because the faculty appraisal for this period has been submitted."},
                status=status.HTTP_409_CONFLICT,
            )
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @transaction.atomic
    def perform_destroy(self, instance):
        if self.request.user.role == "FACULTY" and is_activity_locked_for_faculty(instance.faculty, instance.activity_date):
            raise DjangoValidationError("This activity is frozen because the faculty appraisal has already been submitted.")
        record_audit_event(
            actor=self.request.user,
            event_type="activity_deleted",
            instance=instance,
            details={"category": instance.category},
        )
        instance.delete(actor=self.request.user)
    def get_permissions(self):
        if self.action == "verify":
            return [IsReviewerOrAdmin()]
        if self.action in ["update", "partial_update", "destroy"]:
            return [IsActivityOwnerOrAdmin()]
        if self.action == "create":
            return [IsAuthenticated()]
        return [IsAuthenticated()]
    @action(detail=True, methods=["post"], permission_classes=[IsReviewerOrAdmin])
    def verify(self, request, pk=None):
        activity = self.get_object()
        if request.user.role == "HOD" and activity.faculty.department != request.user.department:
            return Response({"detail": "You can only review activities from your department."}, status=403)
        value = request.data.get("verification_status")
        if value not in ["VERIFIED", "REJECTED", "PENDING"]:
            return Response({"detail": "verification_status must be VERIFIED, REJECTED or PENDING."}, status=400)
        activity.verification_status = value
        activity.reviewer_note = request.data.get("reviewer_note", "")
        activity.save(update_fields=["verification_status", "reviewer_note", "updated_at"])
        record_audit_event(
            actor=request.user,
            event_type="activity_verification_changed",
            instance=activity,
            details={"verification_status": value},
        )
        status_label = activity.get_verification_status_display().lower()
        message = f'Your activity "{activity.title}" was marked {status_label}.'
        if activity.reviewer_note:
            message = f"{message} Reviewer note: {activity.reviewer_note}"
        create_workflow_notification(
            activity.faculty,
            message=message[:300],
            notification_type=Notification.Type.ACTIVITY_VERIFICATION,
            activity=activity,
            email_subject=f"FacultyAdvance activity update: {activity.title}",
            email_message=message,
        )
        return Response(ActivitySerializer(activity).data)

ALLOWED_EVIDENCE_CONTENT_TYPES = {
    "pdf": {"application/pdf", "application/x-pdf", "application/octet-stream", ""},
    "png": {"image/png", "image/x-png", "application/octet-stream", ""},
    "jpg": {"image/jpeg", "image/jpg", "image/pjpeg", "application/octet-stream", ""},
    "jpeg": {"image/jpeg", "image/jpg", "image/pjpeg", "application/octet-stream", ""},
}

EVIDENCE_RESPONSE_CONTENT_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}


def _check_evidence_read_access(user, evidence):
    faculty = evidence.activity.faculty
    if user.role == "FACULTY" and faculty.pk != user.pk:
        return Response({"detail": "You can only access evidence for your own activities."}, status=403)
    if user.role == "HOD" and faculty.department != user.department:
        return Response({"detail": "You can only access evidence for faculty in your department."}, status=403)
    if user.role not in ("FACULTY", "HOD", "ADMIN") and not user.is_superuser:
        return Response({"detail": "Not allowed."}, status=403)
    return None


def _stream_evidence_response(request, evidence_id, *, as_attachment):
    evidence = get_object_or_404(
        EvidenceDocument.objects.select_related("activity__faculty"),
        pk=evidence_id,
    )
    denied = _check_evidence_read_access(request.user, evidence)
    if denied is not None:
        return denied

    ext = (
        (evidence.original_name or evidence.file.name).rsplit(".", 1)[-1].lower()
        if "." in (evidence.original_name or evidence.file.name)
        else ""
    )
    content_type = EVIDENCE_RESPONSE_CONTENT_TYPES.get(ext, "application/octet-stream")
    if not as_attachment and ext not in EVIDENCE_RESPONSE_CONTENT_TYPES:
        return Response({"detail": "Inline preview is not supported for this file type."}, status=400)

    record_audit_event(
        actor=request.user,
        event_type="evidence_downloaded" if as_attachment else "evidence_previewed",
        instance=evidence,
        details={"activity_id": evidence.activity_id},
    )
    try:
        file_handle = evidence.file.open("rb")
    except (FileNotFoundError, OSError, ValueError):
        return Response({"detail": "Evidence file not found."}, status=status.HTTP_404_NOT_FOUND)

    response = FileResponse(
        file_handle,
        as_attachment=as_attachment,
        filename=evidence.original_name or "evidence",
        content_type=content_type,
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    if not as_attachment:
        response["Content-Security-Policy"] = "default-src 'none'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'unsafe-inline'; sandbox"
    return response


def _validate_single_evidence_upload(upload, max_upload_bytes):
    if upload.size <= 0:
        return None, None, Response({"detail": "Uploaded file cannot be empty."}, status=400)
    if upload.size > max_upload_bytes:
        max_upload_mb = max_upload_bytes // (1024 * 1024)
        return None, None, Response(
            {"detail": f"File must be {max_upload_mb} MB or smaller."},
            status=400,
        )

    original_raw_name = upload.name or ""
    clean_name = os.path.basename(original_raw_name)
    if "." not in clean_name:
        return None, None, Response({"detail": "Only PDF, PNG, JPG, and JPEG files are supported."}, status=400)
    extension = clean_name.rsplit(".", 1)[-1].lower()
    if extension not in ALLOWED_EVIDENCE_CONTENT_TYPES:
        return None, None, Response({"detail": "Only PDF, PNG, JPG, and JPEG files are supported."}, status=400)

    declared_type = (getattr(upload, "content_type", "") or "").split(";")[0].strip().lower()
    if declared_type not in ALLOWED_EVIDENCE_CONTENT_TYPES[extension]:
        return None, None, Response(
            {"detail": f"File content type ({declared_type}) does not match .{extension} format."},
            status=400,
        )

    header = upload.read(1024)
    upload.seek(0)

    if extension == "pdf":
        if not header.startswith(b"%PDF-"):
            return None, None, Response(
                {"detail": "The uploaded PDF file is invalid or corrupted (missing %PDF- signature)."},
                status=400,
            )
    else:
        try:
            image = Image.open(upload)
            image.verify()
            image_format = (image.format or "").upper()
        except Exception:
            return None, None, Response(
                {"detail": "The uploaded image file is invalid or corrupted."},
                status=400,
            )
        finally:
            upload.seek(0)

        if extension == "png" and image_format != "PNG":
            return None, None, Response(
                {"detail": f"File extension (.png) does not match the image content ({image_format.lower()})."},
                status=400,
            )
        if extension in {"jpg", "jpeg"} and image_format != "JPEG":
            return None, None, Response(
                {"detail": f"File extension (.{extension}) does not match the image content ({image_format.lower()})."},
                status=400,
            )

    try:
        if not scan_uploaded_file(upload):
            return None, None, Response({"detail": "Uploaded file failed malware scanning."}, status=400)
    except RuntimeError:
        logger.exception("Malware scan failed for evidence upload.")
        return None, None, Response({"detail": "Malware scan is unavailable; upload rejected."}, status=503)
    finally:
        upload.seek(0)

    sanitized_original_name = get_valid_filename(clean_name) or f"evidence.{extension}"
    return extension, sanitized_original_name, None


class EvidenceUploadView(generics.CreateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = EvidenceSerializer
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, activity_id):
        activity = get_object_or_404(Activity, pk=activity_id)
        if activity.faculty_id != request.user.id and request.user.role != "ADMIN" and not request.user.is_superuser:
            return Response({"detail": "You can only upload evidence to your own activities."}, status=403)
        if request.user.role == "FACULTY" and is_activity_locked_for_faculty(activity.faculty, activity.activity_date):
            return Response(
                {"detail": "Evidence cannot be uploaded because the appraisal for this period has already been submitted."},
                status=status.HTTP_409_CONFLICT,
            )

        uploads = request.FILES.getlist("files") or request.FILES.getlist("file")
        if not uploads:
            return Response({"detail": "Select at least one file."}, status=400)

        max_upload_bytes = getattr(settings, "EVIDENCE_UPLOAD_MAX_BYTES", 10 * 1024 * 1024)
        validated_items = []
        for upload in uploads:
            extension, sanitized_original_name, err_response = _validate_single_evidence_upload(
                upload, max_upload_bytes
            )
            if err_response is not None:
                return err_response
            validated_items.append((upload, extension, sanitized_original_name))

        created_records = []
        with transaction.atomic():
            for upload, extension, sanitized_original_name in validated_items:
                upload.name = f"{uuid.uuid4().hex}.{extension}"
                evidence = EvidenceDocument.objects.create(
                    activity=activity,
                    file=upload,
                    original_name=sanitized_original_name,
                )
                record_audit_event(
                    actor=request.user,
                    event_type="evidence_uploaded",
                    instance=evidence,
                    details={"activity_id": activity.pk, "file_name": evidence.original_name},
                )
                created_records.append(evidence)

        serialized = EvidenceSerializer(
            created_records, many=True, context={"request": request}
        ).data
        if len(serialized) == 1 and "files" not in request.FILES:
            return Response(serialized[0], status=201)
        return Response(
            {
                **serialized[0],
                "files": serialized,
                "count": len(serialized),
            },
            status=201,
        )


class EvidenceDownloadView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, evidence_id):
        return _stream_evidence_response(request, evidence_id, as_attachment=True)


class EvidencePreviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, evidence_id):
        return _stream_evidence_response(request, evidence_id, as_attachment=False)


class EvidenceDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, evidence_id):
        evidence = get_object_or_404(
            EvidenceDocument.objects.select_related("activity__faculty"),
            pk=evidence_id,
        )
        activity = evidence.activity
        if activity.faculty_id != request.user.pk and request.user.role != "ADMIN" and not request.user.is_superuser:
            return Response({"detail": "You can only remove evidence from your own activities."}, status=403)
        if request.user.role == "FACULTY" and is_activity_locked_for_faculty(activity.faculty, activity.activity_date):
            return Response(
                {"detail": "Evidence cannot be removed because the appraisal for this period has been submitted."},
                status=status.HTTP_409_CONFLICT,
            )
        record_audit_event(
            actor=request.user,
            event_type="evidence_deleted",
            instance=evidence,
            details={"activity_id": activity.pk, "file_name": evidence.original_name},
        )
        if evidence.file:
            evidence.file.delete(save=False)
        evidence.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

class PeriodViewSet(ModelViewSet):
    serializer_class = PeriodSerializer
    queryset = AppraisalPeriod.objects.annotate(
        submission_count=Count("submissions", distinct=True),
        policy_count=Count("policies", distinct=True),
    ).order_by("-start_date", "-id")
    http_method_names = ["get", "post", "patch", "put", "delete", "head", "options"]

    def get_permissions(self):
        if self.action in ["list", "retrieve"]:
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def perform_create(self, serializer):
        with transaction.atomic():
            period = serializer.save()
            effective = synchronize_period_effective_policy(period) if period.is_active else None
            if period.is_active and effective is not None:
                recalculate_editable_submissions_for_period(period)
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_period_created",
            instance=period,
            details={
                "is_active": period.is_active,
                "effective_policy_id": effective.pk if effective else None,
            },
        )

    def perform_update(self, serializer):
        with transaction.atomic():
            period = serializer.save()
            effective = synchronize_period_effective_policy(period) if period.is_active else None
            if period.is_active and effective is not None:
                recalculate_editable_submissions_for_period(period)
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_period_updated",
            instance=period,
            details={
                "is_active": period.is_active,
                "effective_policy_id": effective.pk if effective else None,
            },
        )

    @action(detail=True, methods=["post"], permission_classes=[IsAdminRole])
    def activate(self, request, pk=None):
        period = self.get_object()
        try:
            period, _effective, already_active = activate_appraisal_period(
                period_id=period.pk,
                actor=request.user,
            )
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, "message_dict") else error.messages
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                **self.get_serializer(period).data,
                "already_active": already_active,
            }
        )

    def destroy(self, request, *args, **kwargs):
        period = self.get_object()
        payload = request.data if isinstance(request.data, dict) else {}
        replacement_id = (
            payload.get("replacement_period")
            if payload.get("replacement_period") is not None
            else request.query_params.get("replacement_period")
        )
        raw_confirm = (
            payload.get("confirm_no_active_period")
            if "confirm_no_active_period" in payload
            else request.query_params.get("confirm_no_active_period")
        )
        confirm_no_active = str(raw_confirm).lower() in {"1", "true", "yes"}
        try:
            result = delete_or_archive_appraisal_period(
                period_id=period.pk,
                actor=request.user,
                replacement_period_id=replacement_id,
                confirm_no_active_period=confirm_no_active,
            )
        except DjangoValidationError as error:
            msg = error.messages[0] if hasattr(error, "messages") and error.messages else str(error)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK)


PeriodListView = PeriodViewSet

class CriterionViewSet(ModelViewSet):
    queryset = AppraisalCriterion.objects.all().order_by("category")
    serializer_class = CriterionSerializer
    permission_classes = [IsAdminRole]
    http_method_names = ["get", "post", "patch", "put", "head", "options"]

    def perform_create(self, serializer):
        criterion = serializer.save()
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_criterion_created",
            instance=criterion,
            details={
                "category": criterion.category,
                "points_per_item": str(criterion.points_per_item),
                "max_points": str(criterion.max_points) if criterion.max_points is not None else None,
                "is_enabled": criterion.is_enabled,
            },
        )

    def perform_update(self, serializer):
        criterion = serializer.save()
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_criterion_updated",
            instance=criterion,
            details={
                "category": criterion.category,
                "points_per_item": str(criterion.points_per_item),
                "max_points": str(criterion.max_points) if criterion.max_points is not None else None,
                "is_enabled": criterion.is_enabled,
            },
        )

    @action(detail=False, methods=["get"], url_path="categories", permission_classes=[IsAuthenticated])
    def categories(self, request):
        active_period = None
        try:
            active_period = get_active_appraisal_period()
        except DjangoValidationError:
            active_period = None
        return Response(get_available_categories(period=active_period))

    @action(detail=False, methods=["post"], url_path="apply_to_period", permission_classes=[IsAdminRole])
    def apply_to_period(self, request):
        from django.db.models import Max

        period_id = request.data.get("period")
        if period_id is not None:
            period = get_object_or_404(AppraisalPeriod, pk=period_id)
        else:
            try:
                period = get_active_appraisal_period()
            except DjangoValidationError as error:
                return Response({"detail": error.messages[0]}, status=status.HTTP_409_CONFLICT)
            if period is None:
                return Response(
                    {"detail": "No active appraisal period is configured. Create or activate a period first."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if not AppraisalCriterion.objects.exists():
            return Response(
                {"detail": "Configure at least one appraisal criterion before publishing to a period."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        rules = build_rules_from_criteria()
        next_version = (period.policies.aggregate(max_v=Max("version"))["max_v"] or 0) + 1
        try:
            with transaction.atomic():
                draft = AppraisalPolicy(
                    period=period,
                    version=next_version,
                    rules=rules,
                    status=AppraisalPolicy.Status.DRAFT,
                )
                draft.save()
                policy = approve_and_activate_policy(
                    policy_id=draft.pk,
                    actor=request.user,
                )
                record_audit_event(
                    actor=request.user,
                    event_type="appraisal_criteria_published",
                    instance=policy,
                    details={"period_id": period.pk, "version": policy.version},
                )
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, "message_dict") else error.messages
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            AppraisalPolicySerializer(policy, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

class AppraisalPolicyViewSet(ModelViewSet):
    serializer_class = AppraisalPolicySerializer
    permission_classes = [IsAdminRole]
    queryset = AppraisalPolicy.objects.select_related("period", "approved_by", "parent_policy").annotate(
        submission_count=Count("submissions", distinct=True),
    )
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_create(self, serializer):
        policy = serializer.save()
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_policy_created",
            instance=policy,
            details={"period_id": policy.period_id, "version": policy.version},
        )

    def perform_update(self, serializer):
        policy = serializer.save()
        record_audit_event(
            actor=self.request.user,
            event_type="appraisal_policy_updated",
            instance=policy,
            details={"period_id": policy.period_id, "version": policy.version},
        )

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        policy_obj = self.get_object()
        submitted_rules = request.data.get("rules") if "rules" in request.data else None
        try:
            policy = approve_and_activate_policy(
                policy_id=policy_obj.pk,
                actor=request.user,
                rules=submitted_rules,
            )
        except DjangoValidationError as error:
            if hasattr(error, "message_dict"):
                return Response(error.message_dict, status=status.HTTP_400_BAD_REQUEST)
            msg = error.messages[0]
            err_status = (
                status.HTTP_409_CONFLICT
                if "Multiple active appraisal periods" in msg
                else status.HTTP_400_BAD_REQUEST
            )
            return Response({"detail": msg}, status=err_status)
        return Response(self.get_serializer(policy).data)

    @action(detail=True, methods=["post"])
    def revise(self, request, pk=None):
        policy_obj = self.get_object()
        try:
            revision = create_policy_revision(
                source_policy_id=policy_obj.pk,
                actor=request.user,
            )
        except DjangoValidationError as error:
            msg = error.messages[0] if hasattr(error, "messages") and error.messages else str(error)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(revision).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        policy_obj = self.get_object()
        payload = request.data if isinstance(request.data, dict) else {}
        replacement_id = (
            payload.get("replacement_policy")
            if payload.get("replacement_policy") is not None
            else request.query_params.get("replacement_policy")
        )
        raw_confirm = (
            payload.get("confirm_no_effective_policy")
            if "confirm_no_effective_policy" in payload
            else request.query_params.get("confirm_no_effective_policy")
        )
        confirm_no_effective = str(raw_confirm).lower() in {"1", "true", "yes"}
        try:
            result = delete_or_archive_policy(
                policy_id=policy_obj.pk,
                actor=request.user,
                replacement_policy_id=replacement_id,
                confirm_no_effective_policy=confirm_no_effective,
            )
        except DjangoValidationError as error:
            msg = error.messages[0] if hasattr(error, "messages") and error.messages else str(error)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK)

def _sanitize_csv_cell(value):
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def _resolve_institutional_scope_and_filters(request):
    """
    Validates reviewer/admin scope and optional period, department, status, and search
    query parameters. Returns (context_dict, error_response).
    """
    user = request.user
    is_admin = bool(user.is_superuser or user.role == "ADMIN")
    if not is_admin and user.role != "HOD":
        return None, Response({"detail": "Only reviewers and administrators can access institutional reports."}, status=403)

    requested_dept = (request.query_params.get("department") or "").strip()
    if not is_admin:
        own_dept = (user.department or "").strip()
        if requested_dept and requested_dept.lower() != own_dept.lower():
            return None, Response(
                {"detail": "You can only access analytics and reports for your assigned department."},
                status=403,
            )
        effective_dept = own_dept
    else:
        effective_dept = requested_dept or None

    period_obj = None
    raw_period = (request.query_params.get("period") or "").strip()
    if raw_period:
        try:
            period_id = int(raw_period)
        except ValueError:
            return None, Response({"detail": "Invalid period filter."}, status=400)
        period_obj = AppraisalPeriod.objects.filter(pk=period_id).first()
        if period_obj is None:
            return None, Response({"detail": "Appraisal period not found."}, status=404)

    status_filter = (request.query_params.get("status") or "").strip().upper()
    valid_statuses = {choice for choice, _ in AppraisalSubmission.Status.choices}
    if status_filter and status_filter not in valid_statuses:
        return None, Response({"detail": "Invalid submission status filter."}, status=400)

    search_term = (request.query_params.get("search") or "").strip()

    submissions_qs = AppraisalSubmission.objects.all()
    activities_qs = Activity.objects.all()
    faculty_qs = User.objects.filter(role=User.Role.FACULTY)

    if not is_admin:
        submissions_qs = submissions_qs.filter(faculty__department=user.department)
        activities_qs = activities_qs.filter(faculty__department=user.department)
        faculty_qs = faculty_qs.filter(department=user.department)
    elif effective_dept:
        if effective_dept.lower() == "unassigned":
            submissions_qs = submissions_qs.filter(Q(faculty__department="") | Q(faculty__department__isnull=True))
            activities_qs = activities_qs.filter(Q(faculty__department="") | Q(faculty__department__isnull=True))
            faculty_qs = faculty_qs.filter(Q(department="") | Q(department__isnull=True))
        else:
            submissions_qs = submissions_qs.filter(faculty__department__iexact=effective_dept)
            activities_qs = activities_qs.filter(faculty__department__iexact=effective_dept)
            faculty_qs = faculty_qs.filter(department__iexact=effective_dept)

    if period_obj is not None:
        submissions_qs = submissions_qs.filter(period=period_obj)
        activities_qs = activities_qs.filter(
            activity_date__gte=period_obj.start_date,
            activity_date__lte=period_obj.end_date,
        )

    if status_filter:
        submissions_qs = submissions_qs.filter(status=status_filter)

    if search_term:
        q_filter = (
            Q(faculty__first_name__icontains=search_term)
            | Q(faculty__last_name__icontains=search_term)
            | Q(faculty__employee_code__icontains=search_term)
            | Q(faculty__department__icontains=search_term)
            | Q(faculty__username__icontains=search_term)
        )
        submissions_qs = submissions_qs.filter(q_filter)

    if is_admin:
        dept_values = set(
            d.strip()
            for d in User.objects.filter(role=User.Role.FACULTY).values_list("department", flat=True)
            if d and d.strip()
        )
        dept_values.update(
            d.strip()
            for d in AppraisalSubmission.objects.values_list("faculty__department", flat=True)
            if d and d.strip()
        )
        available_departments = sorted(dept_values)
    else:
        available_departments = [user.department] if user.department else []

    return {
        "is_admin": is_admin,
        "scope": "university" if is_admin and not effective_dept else "department",
        "scope_department": effective_dept if is_admin else (user.department or ""),
        "available_departments": available_departments,
        "period": period_obj,
        "status_filter": status_filter or None,
        "search_term": search_term or "",
        "submissions_qs": submissions_qs,
        "activities_qs": activities_qs,
        "faculty_qs": faculty_qs,
    }, None


class SubmissionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SubmissionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["faculty__first_name", "faculty__last_name", "faculty__employee_code", "faculty__department"]
    ordering_fields = ["faculty__first_name", "faculty__employee_code", "submitted_at", "total_score", "status"]
    def get_queryset(self):
        user = self.request.user
        qs = AppraisalSubmission.objects.select_related("faculty", "period").prefetch_related("reviews__reviewer", "snapshots")
        if user.is_superuser or user.role == "ADMIN":
            dept = (self.request.query_params.get("department") or "").strip()
            if dept:
                qs = qs.filter(faculty__department__iexact=dept)
        elif user.role == "HOD":
            qs = qs.filter(faculty__department=user.department)
        else:
            qs = qs.filter(faculty=user)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        period_filter = (self.request.query_params.get("period") or "").strip()
        if period_filter.isdigit():
            qs = qs.filter(period_id=int(period_filter))
        return qs

    @action(detail=False, methods=["get"], url_path="export_csv", permission_classes=[IsReviewerOrAdmin])
    def export_csv(self, request):
        ctx, err = _resolve_institutional_scope_and_filters(request)
        if err is not None:
            return err

        qs = (
            ctx["submissions_qs"]
            .select_related("faculty", "period", "policy")
            .prefetch_related("reviews__reviewer")
            .order_by("faculty__department", "faculty__first_name", "-submitted_at")
        )
        out = StringIO()
        writer = csv.writer(out)
        writer.writerow([
            "Submission ID",
            "Employee Code",
            "Faculty Name",
            "Department",
            "Designation",
            "Appraisal Period",
            "Policy Version",
            "Status",
            "Verified Score",
            "Submitted At",
            "Latest Decision",
            "Latest Reviewer",
            "Latest Comments",
        ])
        row_count = 0
        for sub in qs:
            f = sub.faculty
            reviews = list(sub.reviews.all())
            latest_rev = reviews[0] if reviews else None
            reviewer_label = (
                (latest_rev.reviewer.get_full_name() or latest_rev.reviewer.username)
                if latest_rev and latest_rev.reviewer_id
                else ""
            )
            writer.writerow([
                sub.pk,
                _sanitize_csv_cell(f.employee_code or ""),
                _sanitize_csv_cell(f.get_full_name() or f.username),
                _sanitize_csv_cell(f.department or "Unassigned"),
                _sanitize_csv_cell(f.designation or ""),
                _sanitize_csv_cell(sub.period.name),
                f"v{sub.policy.version}" if sub.policy_id else "—",
                sub.get_status_display(),
                str(sub.total_score),
                timezone.localtime(sub.submitted_at).strftime("%Y-%m-%d %H:%M"),
                latest_rev.get_decision_display() if latest_rev else "",
                _sanitize_csv_cell(reviewer_label),
                _sanitize_csv_cell(latest_rev.comments if latest_rev else ""),
            ])
            row_count += 1

        record_audit_event(
            actor=request.user,
            event_type="appraisal_csv_exported",
            instance=request.user,
            details={
                "scope": ctx["scope"],
                "department": ctx["scope_department"],
                "period_id": ctx["period"].pk if ctx["period"] else None,
                "status": ctx["status_filter"],
                "row_count": row_count,
            },
        )
        slug_dept = get_valid_filename((ctx["scope_department"] or "university").lower()) or "report"
        response = HttpResponse(out.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="appraisal-export-{slug_dept}.csv"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @action(detail=False, methods=["get"], url_path="consolidated_pdf", permission_classes=[IsReviewerOrAdmin])
    def consolidated_pdf(self, request):
        ctx, err = _resolve_institutional_scope_and_filters(request)
        if err is not None:
            return err

        analytics = build_institutional_analytics(
            submissions_qs=ctx["submissions_qs"],
            faculty_qs=ctx["faculty_qs"],
        )
        sc = analytics["status_counts"]
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=38, bottomMargin=38)
        styles = getSampleStyleSheet()
        story = []

        scope_title = (
            f"Department: {ctx['scope_department']}"
            if ctx["scope_department"]
            else "University-Wide Consolidated Report"
        )
        story.append(Paragraph("FacultyAdvance — Consolidated Appraisal Report", styles["Title"]))
        story.append(Spacer(1, 10))

        meta_rows = [
            ["Report scope", escape(scope_title)],
            ["Appraisal period", escape(ctx["period"].name if ctx["period"] else "All appraisal periods")],
            ["Status filter", escape(ctx["status_filter"] or "All statuses")],
            ["Faculty in scope", str(ctx["faculty_qs"].count())],
            ["Submissions", f"{sc['total']} total · {sc['pending']} pending · {sc['revision']} revision · {sc['approved']} approved · {sc['rejected']} rejected"],
            ["Verified score summary", f"Total: {analytics['score_summary']['total_score']} pts · Average: {analytics['score_summary']['average_score']} pts"],
            ["Generated at", timezone.localtime(timezone.now()).strftime("%d %b %Y, %I:%M %p")],
        ]
        meta_tbl = Table(meta_rows, colWidths=[145, 375])
        meta_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EAF0F8")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("PADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(meta_tbl)

        if analytics["department_stats"]:
            story.append(Spacer(1, 14))
            story.append(Paragraph("Department-wise submission statistics", styles["Heading2"]))
            dept_rows = [["Department", "Faculty", "Submissions", "Pending", "Revision", "Approved", "Rejected", "Avg Score"]]
            for d in analytics["department_stats"]:
                dept_rows.append([
                    Paragraph(escape(d["department"]), styles["BodyText"]),
                    str(d["faculty_count"]),
                    str(d["submission_count"]),
                    str(d["pending_count"]),
                    str(d["revision_count"]),
                    str(d["approved_count"]),
                    str(d["rejected_count"]),
                    str(d["average_score"]),
                ])
            dept_tbl = LongTable(dept_rows, repeatRows=1, colWidths=[135, 48, 62, 50, 50, 55, 55, 65])
            dept_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.grey),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(dept_tbl)

        story.append(Spacer(1, 14))
        story.append(Paragraph("Category-wise verified score breakdown", styles["Heading2"]))
        cat_rows = [["Activity Category", "Verified Items", "Total Points", "Share (%)"]]
        for c in analytics["category_breakdown"]:
            cat_rows.append([
                Paragraph(escape(c["label"]), styles["BodyText"]),
                str(c["verified_count"]),
                str(c["total_points"]),
                f"{c['share_percent']}%",
            ])
        cat_tbl = Table(cat_rows, colWidths=[240, 95, 95, 90])
        cat_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("PADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(cat_tbl)

        story.append(Spacer(1, 14))
        story.append(Paragraph("Appraisal submissions roster", styles["Heading2"]))
        roster_rows = [["Emp. Code", "Faculty", "Department", "Period", "Status", "Score"]]
        for sub in ctx["submissions_qs"].select_related("faculty", "period").order_by("faculty__department", "faculty__first_name").iterator(chunk_size=500):
            f = sub.faculty
            roster_rows.append([
                escape(f.employee_code or "—"),
                Paragraph(escape(f.get_full_name() or f.username), styles["BodyText"]),
                Paragraph(escape(f.department or "Unassigned"), styles["BodyText"]),
                Paragraph(escape(sub.period.name), styles["BodyText"]),
                escape(sub.get_status_display()),
                str(sub.total_score),
            ])
        if len(roster_rows) == 1:
            story.append(Paragraph("No appraisal submissions match the selected filters.", styles["BodyText"]))
        else:
            roster_tbl = LongTable(roster_rows, repeatRows=1, colWidths=[65, 130, 110, 95, 70, 50])
            roster_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.grey),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("PADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(roster_tbl)

        doc.build(story)
        pdf_bytes = buffer.getvalue()
        buffer.close()

        record_audit_event(
            actor=request.user,
            event_type="consolidated_report_exported",
            instance=request.user,
            details={
                "scope": ctx["scope"],
                "department": ctx["scope_department"],
                "period_id": ctx["period"].pk if ctx["period"] else None,
                "status": ctx["status_filter"],
            },
        )
        slug_dept = get_valid_filename((ctx["scope_department"] or "university").lower()) or "report"
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="consolidated-appraisal-report-{slug_dept}.pdf"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    @action(detail=False, methods=["post"], url_path="submit")
    def submit_appraisal(self, request):
        if request.user.role != "FACULTY":
            return Response({"detail": "Only faculty members can submit an appraisal."}, status=403)
        try:
            period = get_active_appraisal_period()
        except DjangoValidationError as error:
            return Response({"detail": error.messages[0]}, status=409)
        if not period:
            return Response({"detail": "No active appraisal period is configured. Ask an administrator to create one."}, status=400)
        requested_period = (
            request.data.get("period")
            if "period" in request.data
            else request.data.get("period_id")
        )
        if requested_period is not None:
            try:
                requested_period_id = int(requested_period)
            except (TypeError, ValueError):
                return Response(
                    {"detail": "Invalid appraisal period identifier."},
                    status=400,
                )
            if requested_period_id != period.pk:
                return Response(
                    {"detail": "Submissions are only allowed for the currently active appraisal period."},
                    status=400,
                )
        policy = get_approved_policy(period)
        if policy is None:
            return Response(
                {"detail": "No approved appraisal policy is configured for the active period. Contact an administrator."},
                status=400,
            )
        submission, created, submitted_ok = submit_or_resubmit_appraisal(
            faculty=request.user,
            period=period,
            policy=policy,
            faculty_statement=request.data.get("faculty_statement"),
        )
        if not submitted_ok:
            return Response(
                {
                    "detail": "An appraisal for this period has already been submitted.",
                    "submission": SubmissionSerializer(submission).data,
                },
                status=409,
            )
        record_audit_event(
            actor=request.user,
            event_type="appraisal_submitted",
            instance=submission,
            details={
                "period_id": period.pk,
                "policy_id": policy.pk,
                "score": submission.score_snapshot.get("total_score", str(submission.total_score)),
                "version_number": submission.score_snapshot.get("version_number", 1),
            },
        )
        create_workflow_notification(
            request.user,
            message=f"Your appraisal for {period.name} was submitted.",
            notification_type=Notification.Type.APPRAISAL_SUBMITTED,
            submission=submission,
            email_subject=f"FacultyAdvance appraisal submitted: {period.name}",
            email_message=f"Your appraisal for {period.name} was submitted. You will receive review updates by email as the workflow progresses.",
        )
        reviewers = User.objects.filter(role=User.Role.ADMIN) | User.objects.filter(
            role=User.Role.HOD, department=request.user.department
        )
        for reviewer in reviewers.distinct():
            create_workflow_notification(
                reviewer,
                message=f"{request.user.get_full_name() or request.user.username} submitted an appraisal for {period.name}.",
                notification_type=Notification.Type.REVIEW_PENDING,
                submission=submission,
                email_subject=f"FacultyAdvance appraisal review pending: {period.name}",
                email_message=f"{request.user.get_full_name() or request.user.username} submitted an appraisal for {period.name}. Please review the submission in the admin workflow.",
            )
        submission = self.get_queryset().get(pk=submission.pk)
        return Response(SubmissionSerializer(submission).data, status=201 if created else 200)
    @action(detail=True, methods=["post"], permission_classes=[IsReviewerOrAdmin])
    def review(self, request, pk=None):
        submission = self.get_object()
        if request.user.role == "HOD" and submission.faculty.department != request.user.department:
            return Response({"detail": "You can only review faculty from your department."}, status=403)
        decision = request.data.get("decision")
        allowed = ["UNDER_REVIEW", "REVISION", "APPROVED", "REJECTED"]
        if decision not in allowed:
            return Response({"detail": f"decision must be one of {', '.join(allowed)}."}, status=400)
        comments = (request.data.get("comments") or "").strip()
        if decision == "REVISION" and not comments:
            return Response({"detail": "Reviewer comments are mandatory when requesting a revision."}, status=400)
        Review.objects.create(submission=submission, reviewer=request.user, decision=decision, comments=comments)
        submission.status = decision
        submission.save(update_fields=["status", "updated_at"])
        if decision == "REVISION":
            recalculate_submission_score(submission)
        submission = self.get_queryset().get(pk=submission.pk)
        record_audit_event(
            actor=request.user,
            event_type="appraisal_reviewed",
            instance=submission,
            details={"decision": decision},
        )
        Notification.objects.create(
            user=submission.faculty,
            notification_type=Notification.Type.APPRAISAL_REVIEW,
            submission=submission,
            message=f"Your appraisal status changed to {decision.replace('_', ' ').lower()}. {comments}".strip()[:300],
        )
        return Response(SubmissionSerializer(submission).data)

class ScoreView(APIView):
    def get(self, request):
        try:
            period = get_active_appraisal_period()
        except DjangoValidationError as error:
            return Response({"detail": error.messages[0]}, status=status.HTTP_409_CONFLICT)
        return Response(calculate_appraisal(request.user, period))

class AuditIntegrityView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        from .services import verify_audit_chain
        return Response({"valid": verify_audit_chain()})

class DashboardView(APIView):
    def get(self, request):
        user = request.user
        if user.role == "FACULTY" and not user.is_superuser:
            activities = Activity.objects.filter(faculty=user)
            submissions = AppraisalSubmission.objects.filter(faculty=user)
            try:
                period = get_active_appraisal_period()
            except DjangoValidationError as error:
                return Response({"detail": error.messages[0]}, status=status.HTTP_409_CONFLICT)
            effective_policy = get_effective_policy(period)
            score = calculate_appraisal(user, period, policy=effective_policy)
            latest_sub = (
                submissions.select_related("faculty", "period")
                .prefetch_related("reviews__reviewer", "snapshots")
                .first()
            )
            data = {
                "role": user.role,
                "activity_count": activities.count(),
                "verified_activities": activities.filter(verification_status="VERIFIED").count(),
                "publication_count": activities.filter(category="PUBLICATION").count(),
                "project_count": activities.filter(category="PROJECT").count(),
                "submission_count": submissions.count(),
                "latest_submission": SubmissionSerializer(latest_sub).data if latest_sub else None,
                "active_period": PeriodSerializer(period).data if period else None,
                "effective_policy": (
                    {
                        "id": effective_policy.pk,
                        "version": effective_policy.version,
                        "period_id": effective_policy.period_id,
                        "period_name": period.name,
                        "activated_at": effective_policy.activated_at,
                    }
                    if effective_policy is not None and period is not None
                    else None
                ),
                "score": score,
            }
        else:
            ctx, err = _resolve_institutional_scope_and_filters(request)
            if err is not None:
                return err
            analytics = build_institutional_analytics(
                submissions_qs=ctx["submissions_qs"],
                faculty_qs=ctx["faculty_qs"],
            )
            sc = analytics["status_counts"]
            data = {
                "role": user.role,
                "scope": ctx["scope"],
                "scope_department": ctx["scope_department"],
                "available_departments": ctx["available_departments"],
                "faculty_count": ctx["faculty_qs"].count(),
                "submission_count": sc["total"],
                "submitted_count": sc["submitted"],
                "under_review_count": sc["under_review"],
                "pending_count": sc["pending"],
                "revision_count": sc["revision"],
                "approved_count": sc["approved"],
                "rejected_count": sc["rejected"],
                "activity_count": ctx["activities_qs"].count(),
                **analytics,
            }
        return Response(data)

class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def _base_user_queryset(self):
        return Notification.objects.filter(user=self.request.user).select_related(
            "user", "activity__faculty", "submission__faculty"
        )

    def get_queryset(self):
        qs = self._base_user_queryset()
        if self.action == "list":
            is_read_param = self.request.query_params.get("is_read")
            if is_read_param is not None:
                normalized = is_read_param.strip().lower()
                if normalized in {"true", "1"}:
                    qs = qs.filter(is_read=True)
                elif normalized in {"false", "0"}:
                    qs = qs.filter(is_read=False)
        return qs

    def list(self, request, *args, **kwargs):
        unread_count = Notification.objects.filter(user=request.user, is_read=False).count()
        response = super().list(request, *args, **kwargs)
        if isinstance(response.data, dict):
            response.data["unread_count"] = unread_count
        return response

    @action(detail=False, methods=["post"], url_path="mark_all_read")
    def mark_all_read(self, request):
        updated = Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        return Response(
            {
                "detail": "All notifications marked as read.",
                "updated_count": updated,
                "unread_count": 0,
            }
        )

    @action(detail=True, methods=["post"])
    def mark_read(self, request, pk=None):
        obj = self.get_object()
        if not obj.is_read:
            obj.is_read = True
            obj.save(update_fields=["is_read"])
        data = NotificationSerializer(obj, context={"request": request}).data
        data["unread_count"] = Notification.objects.filter(user=request.user, is_read=False).count()
        return Response(data)

class OrcidSearchView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = request.query_params.get("q", "").strip()
        if not query:
            return Response({"detail": "Provide a search query using ?q=..."}, status=400)
        try:
            response = requests.get(
                "https://pub.orcid.org/v3.0/search/",
                params={"q": query, "rows": 5},
                headers={"Accept": "application/json"},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            results = []
            for item in payload.get("result", []):
                identifier = item.get("orcid-identifier") or {}
                path = identifier.get("path")
                if not path:
                    continue
                results.append({
                    "orcid_id": path,
                    "display_name": item.get("display_name") or path,
                    "source": "ORCID",
                })
            return Response({"results": results, "source": "ORCID"})
        except requests.RequestException as exc:
            logger.warning("ORCID search request failed: %s", exc.__class__.__name__)
            return Response({"detail": "ORCID search is temporarily unavailable."}, status=502)


class OrcidProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        orcid_id = (request.query_params.get("orcid_id") or request.user.orcid_id or "").strip()
        if not orcid_id:
            return Response({"detail": "Add an ORCID ID to your profile before lookup."}, status=400)
        if not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", orcid_id):
            return Response(
                {"detail": "Enter a valid ORCID iD in the format 0000-0002-1825-0097."},
                status=400,
            )
        try:
            response = requests.get(
                f"https://pub.orcid.org/v3.0/{orcid_id}/person",
                headers={"Accept": "application/json"},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            names = payload.get("name", {})
            given = names.get("given-names", {}).get("value") if isinstance(names.get("given-names"), dict) else ""
            family = names.get("family-name", {}).get("value") if isinstance(names.get("family-name"), dict) else ""
            return Response({
                "orcid_id": orcid_id,
                "display_name": " ".join(part for part in [given, family] if part).strip() or orcid_id,
                "source": "ORCID public API",
            })
        except requests.RequestException as exc:
            logger.warning("ORCID profile request failed: %s", exc.__class__.__name__)
            return Response({"detail": "ORCID profile metadata is temporarily unavailable."}, status=502)


class CrossrefSearchView(APIView):
    """Search Crossref for DOI metadata; users must confirm before saving an item."""
    def get(self, request):
        query = request.query_params.get("q", "").strip()
        if not query:
            return Response({"detail": "Provide a search query using ?q=..."}, status=400)
        try:
            response = requests.get("https://api.crossref.org/works", params={"query.bibliographic": query, "rows": 8}, timeout=12, headers={"User-Agent": "FacultyAdvance/1.0 (academic appraisal demo)"})
            response.raise_for_status()
            items = response.json().get("message", {}).get("items", [])
            results = []
            for item in items:
                authors = [" ".join(x for x in [a.get("given"), a.get("family")] if x) for a in item.get("author", [])]
                results.append({"title": (item.get("title") or [""])[0], "doi": item.get("DOI", ""), "authors": ", ".join(authors), "venue": (item.get("container-title") or [""])[0], "published": item.get("published-print") or item.get("published-online") or item.get("created", {}), "type": item.get("type", "")})
            return Response({"results": results, "source": "Crossref", "confirmation_required": True})
        except requests.RequestException as exc:
            logger.warning("Crossref search request failed: %s", exc.__class__.__name__)
            return Response({"detail": "Crossref could not be reached. Try again or add the publication manually."}, status=502)

class ImportCrossrefView(APIView):
    def post(self, request):
        doi = request.data.get("doi", "").strip()
        if not doi:
            return Response({"detail": "DOI is required."}, status=400)
        doi = doi.replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        if not re.fullmatch(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", doi):
            return Response(
                {"detail": "Enter a valid DOI starting with 10. (for example, 10.1000/xyz123)."},
                status=400,
            )
        if Activity.objects.filter(faculty=request.user, doi__iexact=doi).exists():
            return Response({"detail": "This DOI is already present in your activities."}, status=409)
        try:
            response = requests.get(f"https://api.crossref.org/works/{quote(doi, safe='/')}", timeout=12, headers={"User-Agent": "FacultyAdvance/1.0 (academic appraisal demo)"})
            response.raise_for_status(); item = response.json()["message"]
            title = (item.get("title") or [""])[0]
            authors = [" ".join(x for x in [a.get("given"), a.get("family")] if x) for a in item.get("author", [])]
            published = item.get("published-print") or item.get("published-online") or item.get("created", {})
            parts = published.get("date-parts", [[date.today().year]])
            ymd = parts[0] + [1, 1]
            activity_date = date(ymd[0], ymd[1], ymd[2])
            if request.user.role == "FACULTY" and is_activity_locked_for_faculty(request.user, activity_date):
                return Response(
                    {"detail": "Publications cannot be imported into an appraisal period with a submitted appraisal."},
                    status=status.HTTP_409_CONFLICT,
                )
            activity = Activity.objects.create(faculty=request.user, category="PUBLICATION", title=title[:300], authors=", ".join(authors)[:500], journal_or_venue=(item.get("container-title") or [""])[0][:300], doi=item.get("DOI", doi), activity_date=activity_date, source="CROSSREF", description="Imported from Crossref. Please confirm details and upload supporting evidence.")
            return Response(ActivitySerializer(activity).data, status=201)
        except (requests.RequestException, KeyError, ValueError, IndexError) as exc:
            logger.warning("Crossref DOI import failed: %s", exc.__class__.__name__)
            return Response({"detail": "Could not import this DOI. Check it or add the publication manually."}, status=400)

class SubmissionPdfView(APIView):
    def get(self, request, submission_id):
        submission = get_object_or_404(AppraisalSubmission.objects.select_related("faculty", "period", "policy__period").prefetch_related("faculty__activities", "reviews"), pk=submission_id)
        if request.user.role == "FACULTY" and submission.faculty_id != request.user.id:
            return Response({"detail": "Not allowed."}, status=403)
        if request.user.role == "HOD" and submission.faculty.department != request.user.department:
            return Response({"detail": "Not allowed."}, status=403)
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=42, leftMargin=42, topMargin=42, bottomMargin=42)
        styles = getSampleStyleSheet(); story = []
        f = submission.faculty
        story.append(Paragraph("FacultyAdvance — Faculty Appraisal Report", styles["Title"]))
        story.append(Spacer(1, 12))
        policy_label = (
            f"{submission.policy.period.name} v{submission.policy.version}"
            if submission.policy_id
            else "Legacy submission (policy not recorded)"
        )
        profile = [["Faculty name", escape(f.get_full_name() or f.username)], ["Employee code", escape(f.employee_code or "—")], ["Department", escape(f.department or "—")], ["Designation", escape(f.designation or "—")], ["Appraisal period", escape(submission.period.name)], ["Scoring policy", escape(policy_label)], ["Submission date", timezone.localtime(submission.submitted_at).strftime("%d %b %Y, %I:%M %p")], ["Status", escape(submission.get_status_display())], ["Verified activity score", escape(str(submission.total_score))]]
        table = Table(profile, colWidths=[135, 360]); table.setStyle(TableStyle([("BACKGROUND", (0,0),(0,-1),colors.HexColor("#EAF0F8")),("GRID",(0,0),(-1,-1),0.4,colors.grey),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),7)])); story.append(table)
        story.append(Spacer(1, 16)); story.append(Paragraph("Academic activities", styles["Heading2"]))
        rows = [["Category", "Activity", "Date", "Verification"]]
        for a in f.activities.filter(activity_date__gte=submission.period.start_date, activity_date__lte=submission.period.end_date).order_by("-activity_date").iterator(chunk_size=500):
            rows.append([Paragraph(escape(a.get_category_display()), styles["BodyText"]), Paragraph(escape(a.title), styles["BodyText"]), a.activity_date.strftime("%d-%m-%Y"), Paragraph(escape(a.get_verification_status_display()), styles["BodyText"])])
        act_table = LongTable(rows, repeatRows=1, splitByRow=1, colWidths=[105, 235, 75, 80]); act_table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1E3A5F")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),0.35,colors.grey),("FONTSIZE",(0,0),(-1,-1),8),("PADDING",(0,0),(-1,-1),5),("VALIGN",(0,0),(-1,-1),"TOP")])); story.append(act_table)
        if submission.faculty_statement:
            story.append(Spacer(1, 14)); story.append(Paragraph("Faculty statement", styles["Heading2"])); story.append(Paragraph(escape(submission.faculty_statement), styles["BodyText"]))
        if submission.reviews.exists():
            story.append(Spacer(1, 14)); story.append(Paragraph("Review history", styles["Heading2"]))
            for review in submission.reviews.all():
                story.append(Paragraph(f"{escape(review.get_decision_display())} — {escape(review.reviewer.get_full_name() or review.reviewer.username)}: {escape(review.comments or 'No comments')}", styles["BodyText"]))
        story.append(Spacer(1, 18)); story.append(Paragraph("This report is generated from the records stored in FacultyAdvance. Scores are indicative and must be interpreted under the institution's approved appraisal policy.", styles["Italic"]))
        doc.build(story); pdf = buffer.getvalue(); buffer.close()
        slug = get_valid_filename(f.employee_code or f.username) or "report"
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="faculty-appraisal-{slug}.pdf"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
