"""Backend Foundation settings for Django and pytest."""

import os
from secrets import token_urlsafe


INSTALLED_APPS = [
    "rest_framework",
    "backend.identity_tenant.apps.IdentityTenantConfig",
    "backend.access_control.apps.AccessControlConfig",
    "backend.audit.apps.AuditConfig",
    "backend.patient_management.apps.PatientManagementConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "backend.aura_health_hub.urls"
WSGI_APPLICATION = "backend.aura_health_hub.wsgi.application"
USE_TZ = True
TIME_ZONE = "UTC"

AURA_AUTH_POLICY = {
    "session_timeout_min": os.getenv("AURA_SESSION_TIMEOUT_MIN"),
    "max_failed_attempts": os.getenv("AURA_MAX_FAILED_ATTEMPTS"),
    "lockout_seconds": os.getenv("AURA_LOCKOUT_SECONDS"),
}
AURA_MFA_KEY = os.getenv("AURA_MFA_KEY", "")
AURA_SQL_ALIAS = "default"
AURA_RATE_LIMITS = {
    scope: (os.getenv(f"AURA_{scope.upper()}_RATE_COUNT"), os.getenv(f"AURA_{scope.upper()}_RATE_SECONDS"))
    for scope in ("login", "mfa", "search")
}

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_AUTHENTICATION_CLASSES": ["backend.api.authentication.BearerAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "EXCEPTION_HANDLER": "backend.api.controllers.handle_exception",
    "UNAUTHENTICATED_USER": None,
}

if "PYTEST_VERSION" in os.environ:
    SECRET_KEY = token_urlsafe(48)
    DEBUG = False
    ALLOWED_HOSTS = ["testserver"]
    DATABASES = {"default": {"ENGINE": "django.db.backends.dummy"}}
    NEO4J_URI = ""
    NEO4J_USERNAME = ""
    NEO4J_PASSWORD = ""
    NEO4J_DATABASE = ""
    NEO4J_REQUIRE_TLS = False
else:
    SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
    DEBUG = os.getenv("DJANGO_DEBUG", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    ALLOWED_HOSTS = [
        host.strip()
        for host in os.getenv("DJANGO_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    ]

    SECURE_SSL_REDIRECT = os.getenv("DJANGO_REQUIRE_HTTPS", str(not DEBUG)).lower() in {"1", "true", "yes", "on"}
    if os.getenv("DJANGO_TRUST_TLS_PROXY", "").lower() in {"1", "true", "yes", "on"}:
        # The configured proxy must strip client-supplied values before forwarding.
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

    postgres_options = {
        "connect_timeout": 5,
        "sslmode": os.getenv("POSTGRES_SSLMODE") or ("prefer" if DEBUG else "verify-full"),
        "ssl_min_protocol_version": "TLSv1.2",
    }

    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB", ""),
            "USER": os.getenv("POSTGRES_USER", ""),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
            "HOST": os.getenv("POSTGRES_HOST", ""),
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
            "OPTIONS": postgres_options,
        }
    }

    NEO4J_URI = os.getenv("NEO4J_URI", "")
    NEO4J_USERNAME = os.getenv("NEO4J_USERNAME", "")
    NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "")
    NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "")
    NEO4J_REQUIRE_TLS = os.getenv("AURA_NEO4J_REQUIRE_TLS", str(not DEBUG)).lower() in {"1", "true", "yes", "on"}
