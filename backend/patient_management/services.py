"""Authorized patient-index reads, search strategies, and graph synchronization."""

from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from django.db import DEFAULT_DB_ALIAS

from backend.access_control.permissions import Permission
from backend.access_control.services import AccessService
from backend.audit.services import AuditService
from backend.aura_health_hub.errors import ServiceError
from .graph_schema import PatientIdentifierProperties, PatientProperties, PatientSearchCriteria
from .repositories import (
    GRAPH_UNAVAILABLE_ERRORS, IGraph, PatientGraphRepository, initialize_patient_graph_schema,
)
from .strategies import STRATEGIES, PatientSearchStrategy


class IPatientIndex(Protocol):
    """Authorized national-index read operations."""

    def search(self, actor, criteria, ip):
        """Search basic index fields for a facility Doctor."""
        ...

    def detail(self, actor, public_uuid, ip):
        """Return a basic patient index record within the caller's scope."""
        ...


class PatientIndex(IPatientIndex):
    """Authorize and audit national-index reads delegated to PatientService."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS, patient_service=None):
        """Bind authorization and audit to the configured SQL alias."""
        self.access = AccessService(using=using)
        self.audit = AuditService(using=using)
        self.patients = patient_service if patient_service is not None else PatientService()

    def search(self, actor, criteria, ip):
        """Permit a facility Doctor to search and audit the request without its search terms."""
        self.access.require_permission(actor, Permission.SEARCH_PATIENTS)
        self.access.facility(actor)
        results = self.patients.search(criteria)
        self.audit.record("SEARCH_PATIENT", "Patient", "", ip, user=actor.user)
        return results

    def detail(self, actor, public_uuid, ip):
        """Return approved index fields after the Doctor or patient-self check."""
        self.access.patient_detail(actor, public_uuid)
        result = self.patients.get_patient(public_uuid)
        self.audit.record("VIEW_PATIENT", "Patient", public_uuid, ip, user=actor.user)
        return result


class IPatientManagement(Protocol):
    """Patient Management operations consumed by Identity & Tenant."""

    def probable_duplicates(self, fields, identifiers):
        """Return basic graph records that match documented duplicate criteria."""
        ...

    def apply_projection(
        self, patient: PatientProperties, identifiers: Iterable[PatientIdentifierProperties],
    ) -> int:
        """Apply a registry projection and return the committed revision."""
        ...


class PatientService(IPatientManagement):
    """Act as the search strategy context and persist patient projections through IGraph."""

    def __init__(
        self, graph: IGraph | None = None, *, strategies: Iterable[PatientSearchStrategy] | None = None,
    ):
        """Use the approved strategy order unless an ordered collection is supplied."""
        self.graph = graph if graph is not None else PatientGraphRepository()
        self._strategies = STRATEGIES if strategies is None else tuple(strategies)

    def search(self, criteria: PatientSearchCriteria) -> list[PatientProperties]:
        """Select a search strategy and preserve conjunction for combined filters."""
        if criteria.keys() - PatientSearchCriteria.__annotations__.keys():
            raise ServiceError("VALIDATION_FAILED", "Unsupported search criterion.")
        if bool(criteria.get("id_type")) != bool(criteria.get("id_value")):
            raise ServiceError("VALIDATION_FAILED", "Supply both identifier type and value.")
        strategy = next((item for item in self._strategies if item.matches(criteria)), None)
        if strategy is None:
            raise ServiceError("VALIDATION_FAILED", "Supply at least one search criterion.")
        try:
            return strategy.search(self.graph, criteria)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient search is unavailable.") from exc

    def get_patient(self, public_uuid: UUID | str) -> PatientProperties:
        """Read the current committed index record."""
        result = self.search({"public_uuid": public_uuid})
        if not result:
            raise ServiceError("NOT_FOUND", "Patient not found.")
        return result[0]

    def probable_duplicates(self, fields, identifiers):
        """Compare exact identifiers and the available registration demographics."""
        candidates = {}
        criteria = [{"id_type": kind, "id_value": value} for kind, value in identifiers]
        criteria.extend([
            {"full_name": fields["full_name"], "date_of_birth": fields["date_of_birth"]},
            {"full_name": fields["full_name"], "phone": fields["phone"]},
        ])
        for query in criteria:
            for patient in self.search(query):
                candidates[patient["public_uuid"]] = patient
        return list(candidates.values())

    def apply_projection(
        self, patient: PatientProperties, identifiers: Iterable[PatientIdentifierProperties],
    ) -> int:
        """Apply a versioned snapshot through the graph repository."""
        try:
            return self.graph.apply_projection(patient, identifiers)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is unavailable.") from exc


def initialize_graph_schema() -> None:
    """Install and verify the configured graph schema through the repository."""
    initialize_patient_graph_schema()
