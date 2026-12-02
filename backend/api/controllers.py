"""Shared Sprint 1 HTTP controllers and JSON error responses."""

import logging
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import InterfaceError, OperationalError
from django.http import JsonResponse
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import APIView, exception_handler

from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.services import AccountService, RequestLimits


# Preserve the log category used for API error monitoring.
logger = logging.getLogger("api.exceptions")
ERROR_STATUSES = {
    "INVALID_REQUEST": 400, "INVALID_DUPLICATE_REVIEW_TOKEN": 400, "EXPIRED_DUPLICATE_REVIEW_TOKEN": 400,
    "INVALID_CREDENTIALS": 401, "TOKEN_INVALID": 401, "SESSION_EXPIRED": 401, "MFA_CODE_INVALID": 401,
    "FORBIDDEN_ROLE": 403, "TENANT_SCOPE_VIOLATION": 403, "MFA_REQUIRED": 403,
    "NOT_FOUND": 404,
    "DUPLICATE_PATIENT": 409, "DUPLICATE_REVIEW_CHANGED": 409, "IDENTIFIER_EXISTS": 409, "ALREADY_EXISTS": 409,
    "VALIDATION_FAILED": 422, "ACCOUNT_LOCKED": 423, "RATE_LIMITED": 429,
    "INTERNAL_ERROR": 500, "SERVICE_UNAVAILABLE": 503,
}


class Sprint1View(APIView):
    """Apply shared protocol behavior and validation to thin controllers."""

    allow_pending = False
    rate_scope = None

    def initial(self, request, *args, **kwargs):
        """Reject unsupported methods and enforce endpoint quotas before parsing data."""
        if request.method.lower() not in self.http_method_names or not hasattr(self, request.method.lower()):
            raise exceptions.MethodNotAllowed(request.method)
        super().initial(request, *args, **kwargs)
        if self.rate_scope and request.method not in ("HEAD", "OPTIONS"):
            subject = request.user.user.public_uuid if request.user else self.ip(request)
            RequestLimits(using=settings.AURA_SQL_ALIAS).consume(self.rate_scope, subject)

    def accounts(self):
        """Return the configured Identity & Tenant service."""
        return AccountService(using=settings.AURA_SQL_ALIAS)

    @staticmethod
    def ip(request):
        """Read the actual server-provided peer address."""
        return request.META.get("REMOTE_ADDR", "")

    @staticmethod
    def validate(serializer, data):
        """Parse the transport payload using the endpoint's declared schema."""
        input_data = serializer(data=data)
        input_data.is_valid(raise_exception=True)
        return input_data.validated_data

    @staticmethod
    def public_uuid(value):
        """Parse UUID path segments and the registration retry header."""
        try:
            return UUID(value)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ServiceError("INVALID_REQUEST", "A valid UUID is required.") from exc

    def finalize_response(self, request, response, *args, **kwargs):
        """Attach the request identifier and prevent caching credentials or patient data."""
        response = super().finalize_response(request, response, *args, **kwargs)
        response["X-Request-ID"] = request_id(request)
        response["Cache-Control"] = "no-store"
        return response


def handle_exception(exc, context):
    """Map service and framework failures without returning internal exception details."""
    request = context["request"]
    headers = {}
    details = ()
    if isinstance(exc, ServiceError):
        code, message, details = exc.code, str(exc), exc.details
        status = ERROR_STATUSES[code]
        if code == "DUPLICATE_PATIENT":
            from backend.patient_management.serializers import PatientOutput

            details = PatientOutput(details, many=True).data
            if exc.duplicate_review_token is not None:
                headers["Duplicate-Review-Token"] = exc.duplicate_review_token
        if code == "VALIDATION_FAILED":
            details = [
                {"field": field, "message": message, "code": "invalid"}
                for field in details
            ]
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
    elif isinstance(exc, exceptions.ValidationError):
        code, message, status = "VALIDATION_FAILED", "Request validation failed.", 422
        details = _validation_details(exc.detail)
    elif isinstance(exc, (exceptions.ParseError, exceptions.UnsupportedMediaType)):
        code, message, status = "INVALID_REQUEST", "Send a valid JSON request.", 400
    elif isinstance(exc, (exceptions.AuthenticationFailed, exceptions.NotAuthenticated)):
        code, message, status = "TOKEN_INVALID", "Invalid session token.", 401
    elif isinstance(exc, (ImproperlyConfigured, OperationalError, InterfaceError)):
        code, message, status = "SERVICE_UNAVAILABLE", "The service is unavailable.", 503
    else:
        framework = exception_handler(exc, context)
        if framework is None:
            code, message, status = "INTERNAL_ERROR", "An unexpected error occurred.", 500
        else:
            status = framework.status_code
            code, message = {
                403: ("FORBIDDEN_ROLE", "This operation is not permitted."),
                404: ("NOT_FOUND", "Resource not found."),
                405: ("METHOD_NOT_ALLOWED", "Method not allowed."),
                406: ("INVALID_REQUEST", "Request JSON responses."),
            }.get(status, ("INVALID_REQUEST", "The request could not be processed."))
            headers.update(framework.headers)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status >= 500:
        logger.error("API request %s returned %s after %s", request_id(request), code, type(exc).__name__)
    return Response(error_body(request, code, message, details), status=status, headers=headers)


def _validation_details(errors, path=""):
    """Flatten nested serializer errors into field-specific issue objects."""
    if isinstance(errors, dict):
        for key, values in errors.items():
            yield from _validation_details(values, f"{path}.{key}" if path else key)
    elif isinstance(errors, list):
        for index, value in enumerate(errors):
            field = f"{path}[{index}]" if isinstance(value, (dict, list)) else path
            yield from _validation_details(value, field)
    else:
        yield {"field": path or "body", "message": str(errors), "code": getattr(errors, "code", "invalid")}


def bad_request(request, exception):
    """Handle invalid requests discovered by Django."""
    return _django_error(request, "INVALID_REQUEST", "Invalid request.")


def forbidden(request, exception):
    """Handle authorization errors discovered by Django."""
    return _django_error(request, "FORBIDDEN_ROLE", "This operation is not permitted.")


def not_found(request, exception):
    """Handle unmatched resource paths."""
    return _django_error(request, "NOT_FOUND", "Resource not found.")


def server_error(request):
    """Handle unexpected failures outside the controllers."""
    logger.error("API request %s returned INTERNAL_ERROR", request_id(request))
    return _django_error(request, "INTERNAL_ERROR", "An unexpected error occurred.")


def _django_error(request, code, message):
    """Apply the error contract to failures raised outside a DRF controller."""
    return JsonResponse(
        error_body(request, code, message), status=ERROR_STATUSES[code],
        headers={"X-Request-ID": request_id(request), "Cache-Control": "no-store"},
    )


def error_body(request, code, message, details=()):
    """Build the single API error envelope."""
    return dict(error=dict(code=code, message=message, details=list(details), request_id=request_id(request)))


def request_id(request):
    """Generate a server-controlled correlation identifier for the request."""
    if not hasattr(request, "_aura_request_id"):
        request._aura_request_id = str(uuid4())
    return request._aura_request_id
