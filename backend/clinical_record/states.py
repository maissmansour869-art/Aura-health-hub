"""State rules for signing and correcting a clinical entry."""

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from backend.aura_health_hub.errors import ServiceError


@dataclass(frozen=True)
class EntryState:
    active_version: int
    latest_version: int
    signed: bool


@dataclass(frozen=True)
class TransitionPlan:
    version_number: int


@dataclass(frozen=True)
class SignPlan(TransitionPlan):
    """Sign one existing version."""


@dataclass(frozen=True)
class CorrectionPlan(TransitionPlan):
    content: dict
    clinical_date: date
    reason: str


class ClinicalEntryState(Protocol):
    # Choose the version that can be signed.
    def sign(self, entry: EntryState, version_number: int) -> SignPlan:
        ...

    # Plan a new correction based on the signed version.
    def correct(
        self, entry: EntryState, base_version: int, content: dict, clinical_date: date, reason: str,
    ) -> CorrectionPlan:
        ...


class UnsignedState:
    # Allow signing only the current unsigned version.
    def sign(self, entry: EntryState, version_number: int) -> SignPlan:
        if version_number != entry.latest_version:
            raise ServiceError("CLINICAL_STATE_CONFLICT", "The selected version is no longer current.")
        return SignPlan(version_number)

    # Require a signed entry before accepting a correction.
    def correct(
        self, entry: EntryState, base_version: int, content: dict, clinical_date: date, reason: str,
    ) -> CorrectionPlan:
        raise ServiceError("CLINICAL_STATE_CONFLICT", "Sign the entry before creating a correction.")


class SignedState:
    # Reject a new signature for a version that is already signed.
    def sign(self, entry: EntryState, version_number: int) -> SignPlan:
        raise ServiceError("CLINICAL_STATE_CONFLICT", "There is no matching unsigned correction.")

    # Keep one pending correction and check its signed base.
    def correct(
        self, entry: EntryState, base_version: int, content: dict, clinical_date: date, reason: str,
    ) -> CorrectionPlan:
        if base_version != entry.active_version or entry.active_version != entry.latest_version:
            raise ServiceError("CLINICAL_STATE_CONFLICT", "The signed version changed or a correction is pending.")
        return CorrectionPlan(entry.latest_version + 1, content, clinical_date, reason)


# Pick rules based on whether the entry has an approved version.
def state_for(entry: EntryState) -> ClinicalEntryState:
    return SignedState() if entry.signed else UnsignedState()


# Apply the unsigned rules when the entry has a new draft.
def signing_state_for(entry: EntryState) -> ClinicalEntryState:
    return UnsignedState() if entry.latest_version > entry.active_version else state_for(entry)
