"""Application errors shared by Sprint 1 service boundaries."""


class ServiceError(Exception):
    """Carry a safe message and structured details across component boundaries."""

    def __init__(self, code, message, details=(), *, retry_after=None, duplicate_review_token=None):
        """Keep HTTP-independent error metadata for callers to map."""
        super().__init__(message)
        self.code = code
        self.details = list(details)
        self.retry_after = retry_after
        self.duplicate_review_token = duplicate_review_token
