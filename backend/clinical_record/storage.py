"""Store private clinical files through the MinIO adapter."""
import os
from typing import Protocol

from backend.aura_health_hub.errors import ServiceError


class ObjectStoragePort(Protocol):
    # Save the uploaded bytes under their private key.
    def put(self, key, stream, size, mime_type): ...

    # Open a private file for reading.
    def get(self, key): ...

    # Check whether the exact object exists.
    def exists(self, key): ...

    # Remove the object under the supplied key.
    def remove(self, key): ...


class MinIOAdapter:
    # Bind the adapter to the configured endpoint and bucket.
    def __init__(self):
        self.bucket = os.environ.get("AURA_MINIO_BUCKET")
        self.client = self._client("AURA_MINIO")

    # Use separate credentials for inventory requests.
    @staticmethod
    def _client(prefix):
        import certifi
        from minio import Minio
        from urllib3 import PoolManager, Timeout
        endpoint = os.environ.get("AURA_MINIO_ENDPOINT")
        access = os.environ.get(f"{prefix}_ACCESS_KEY")
        secret = os.environ.get(f"{prefix}_SECRET_KEY")
        if not all((endpoint, os.environ.get("AURA_MINIO_BUCKET"), access, secret)):
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment storage is not configured.")
        http = PoolManager(timeout=Timeout(connect=3, read=20), retries=False,
                           ca_certs=os.environ.get("AURA_MINIO_CA_FILE") or certifi.where())
        return Minio(endpoint, access_key=access, secret_key=secret,
                     secure=os.environ.get("AURA_MINIO_TLS", "true").lower() == "true", http_client=http)

    # List clinical keys without reading their content.
    @classmethod
    def inventory(cls):
        client = cls._client("AURA_MINIO_INVENTORY")
        objects = client.list_objects(os.environ["AURA_MINIO_BUCKET"], prefix="clinical/", recursive=True)
        return {item.object_name for item in objects}

    # Save the file in the configured bucket.
    def put(self, key, stream, size, mime_type):
        stream.seek(0)
        self.client.put_object(self.bucket, key, stream, size, content_type=mime_type)

    # Read the object from the configured bucket.
    def get(self, key):
        return self.client.get_object(self.bucket, key)

    # Treat only a confirmed missing key as absent.
    def exists(self, key):
        from minio.error import S3Error
        try:
            self.client.stat_object(self.bucket, key)
        except S3Error as exc:
            if exc.code != "NoSuchKey":
                raise
            return False
        return True

    # Remove one object from the configured bucket.
    def remove(self, key):
        self.client.remove_object(self.bucket, key)


class ObjectStorageService:
    # Look up the configured adapter without opening an object.
    def __init__(self, storage: ObjectStoragePort | None = None):
        self.storage = storage if storage is not None else MinIOAdapter()

    # Upload the file and map storage failures to a safe error.
    def put(self, key, stream, size, mime_type):
        from minio.error import MinioException
        from urllib3.exceptions import HTTPError
        try:
            self.storage.put(key, stream, size, mime_type)
        except (MinioException, HTTPError, OSError) as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment storage is unavailable.") from exc

    # Read a bounded file and release the storage connection.
    def get(self, key, size):
        from minio.error import MinioException
        from urllib3.exceptions import HTTPError
        try:
            response = self.storage.get(key)
            try:
                content = response.read(size + 1)
            finally:
                response.close()
                response.release_conn()
        except (MinioException, HTTPError, OSError) as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment storage is unavailable.") from exc
        if len(content) != size:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment size does not match the record.")
        return content

    # Check the object before reserving or removing it.
    def exists(self, key):
        from minio.error import MinioException
        from urllib3.exceptions import HTTPError
        try:
            return self.storage.exists(key)
        except (MinioException, HTTPError, OSError) as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment storage is unavailable.") from exc

    # Remove one object when cleanup is safe.
    def remove(self, key):
        self.storage.remove(key)
