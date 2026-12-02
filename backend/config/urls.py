from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from core.views import BackendRootView

urlpatterns = [
    path("", BackendRootView.as_view(), name="backend-root"),
    path("django-admin/", admin.site.urls),
    path("api/", include("core.urls")),
]
