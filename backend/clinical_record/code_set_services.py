"""Apply access rules and audit writes for the reference catalog."""

from typing import Protocol

from neo4j.exceptions import ConstraintError

from backend.access_control.permissions import DOCTOR, SYSTEM_ADMIN
from backend.access_control.services import AccessService
from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import GRAPH_UNAVAILABLE_ERRORS
from .code_set_repositories import ReferenceCodeRepository
from .code_set_serializers import ReferenceCodeInput, ReferenceCodeSetInput
from .operations import ClinicalOperations


class ICodeSets(Protocol):
    # List code sets that a doctor or system administrator can use.
    def list_sets(self, actor):
        ...

    # List the codes in one set.
    def list_codes(self, actor, set_uuid):
        ...


class ReferenceCodeService(ICodeSets):
    # Reuse the existing access and audit services.
    def __init__(self, *, using):
        self.access = AccessService(using=using)
        self.operations = ClinicalOperations(using=using)
        self.repository = ReferenceCodeRepository()

    # Return a catalog result or a safe API error.
    def _run(self, operation, *args):
        try:
            return operation(*args)
        except ConstraintError as exc:
            raise ServiceError("ALREADY_EXISTS", "The code already exists in this set.") from exc
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Reference codes are unavailable.") from exc

    # Check that a requested set or code exists.
    def _item(self, rows):
        if not rows:
            raise ServiceError("NOT_FOUND", "Reference code resource not found.")
        return rows[0]

    # List the shared code sets for an allowed account.
    def list_sets(self, actor):
        self.access.require(actor, DOCTOR, SYSTEM_ADMIN)
        return self._run(self.repository.list_sets)

    # Show active codes to doctors and all codes to system administrators.
    def list_codes(self, actor, set_uuid):
        self.access.require(actor, DOCTOR, SYSTEM_ADMIN)
        return self._item(self._run(self.repository.list_codes, set_uuid, SYSTEM_ADMIN in actor.roles))

    # Create a set and record who created it.
    def create_set(self, actor, payload, ip, *, key):
        self.access.require(actor, SYSTEM_ADMIN)
        fields = self._validate(ReferenceCodeSetInput, payload)
        # Return the item and its public ID for audit.
        def write(tx):
            item = self.repository.create_set(fields, tx=tx)
            return item, item["uuid"], None, None

        return self._write(actor, key, "CREATE_REFERENCE_CODE_SET", "ReferenceCodeSet", None, payload, ip, write)

    # Change the set metadata and record who changed it.
    def update_set(self, actor, set_uuid, payload, ip, *, key):
        self.access.require(actor, SYSTEM_ADMIN)
        fields = self._validate(ReferenceCodeSetInput, payload, partial=True)
        # Return the item and its public ID for audit.
        def write(tx):
            item = self._item(self.repository.update_set(set_uuid, fields, tx=tx))
            return item, item["uuid"], None, None

        return self._write(actor, key, "UPDATE_REFERENCE_CODE_SET", "ReferenceCodeSet", set_uuid, payload, ip, write)

    # Create a code and record who created it.
    def create_code(self, actor, set_uuid, payload, ip, *, key):
        self.access.require(actor, SYSTEM_ADMIN)
        fields = self._validate(ReferenceCodeInput, payload)
        # Return the item and its public ID for audit.
        def write(tx):
            item = self._item(self.repository.create_code(set_uuid, fields, tx=tx))
            return item, item["uuid"], None, None

        return self._write(actor, key, "CREATE_REFERENCE_CODE", "ReferenceCode", set_uuid, payload, ip, write)

    # Change a code or its active status and record who changed it.
    def update_code(self, actor, code_uuid, payload, ip, *, key):
        self.access.require(actor, SYSTEM_ADMIN)
        fields = self._validate(ReferenceCodeInput, payload, partial=True)
        # Return the item and its public ID for audit.
        def write(tx):
            item = self._item(self.repository.update_code(code_uuid, fields, tx=tx))
            return item, item["uuid"], None, None

        return self._write(actor, key, "UPDATE_REFERENCE_CODE", "ReferenceCode", code_uuid, payload, ip, write)

    # Save and audit a catalog change while keeping duplicate-code errors clear.
    def _write(self, actor, key, action, entity, target, payload, ip, write):
        try:
            return self.operations.run(
                actor, key=key, action=action, entity=entity, target=target, payload=payload, ip=ip, write=write,
            )
        except ConstraintError as exc:
            raise ServiceError("ALREADY_EXISTS", "The code already exists in this set.") from exc

    # Check catalog fields and reject empty changes.
    def _validate(self, serializer_class, payload, *, partial=False):
        serializer = serializer_class(data=payload, partial=partial)
        serializer.is_valid(raise_exception=True)
        if not serializer.validated_data:
            raise ServiceError("VALIDATION_FAILED", "Send at least one field.")
        return serializer.validated_data
