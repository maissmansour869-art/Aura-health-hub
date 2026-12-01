"""Search strategy interface and approved national-index key order."""

from dataclasses import dataclass
from typing import Protocol

from .graph_schema import PatientProperties, PatientSearchCriteria
from .repositories import IGraph


class PatientSearchStrategy(Protocol):
    """Define a search strategy that operates on the graph repository interface."""

    def matches(self, criteria: PatientSearchCriteria) -> bool:
        """Return whether this strategy can handle the supplied criteria."""
        ...

    def search(self, graph: IGraph, criteria: PatientSearchCriteria) -> list[PatientProperties]:
        """Retrieve records matching every supplied criterion."""
        ...


@dataclass(frozen=True)
class IndexedSearch:
    """Share query execution across the UUID, identifier, and demographic strategies."""

    fields: tuple[str, ...]

    def matches(self, criteria: PatientSearchCriteria) -> bool:
        """Require every field of the selected key, including both identifier pieces."""
        return all(criteria.get(field) is not None for field in self.fields)

    def search(self, graph: IGraph, criteria: PatientSearchCriteria) -> list[PatientProperties]:
        """Let the graph repository parameterize and combine the predicates."""
        return graph.search_patients(**criteria)


STRATEGIES: tuple[PatientSearchStrategy, ...] = (
    IndexedSearch(("id_type", "id_value")),
    IndexedSearch(("public_uuid",)),
    IndexedSearch(("full_name",)),
    IndexedSearch(("date_of_birth",)),
    IndexedSearch(("phone",)),
)
