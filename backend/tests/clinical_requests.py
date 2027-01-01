"""Send a clinical write with a new retry key by default."""

from uuid import uuid4


# Give each distinct test write its own key.
def _write(client, method, path, *args, **kwargs):
    kwargs.setdefault("HTTP_IDEMPOTENCY_KEY", str(uuid4()))
    return getattr(client, method)(path, *args, **kwargs)


# Send a create or workflow request with a retry key.
def post(client, path, *args, **kwargs):
    return _write(client, "post", path, *args, **kwargs)


# Send a metadata update with a retry key.
def patch(client, path, *args, **kwargs):
    return _write(client, "patch", path, *args, **kwargs)
