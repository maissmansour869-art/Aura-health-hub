"""Unit tests for the search strategy's IGraph boundary."""

from datetime import date
from unittest.mock import Mock

import pytest

from backend.aura_health_hub.errors import ServiceError
from backend.patient_management.repositories import IGraph
from backend.patient_management.services import PatientService
from backend.patient_management.strategies import PatientSearchStrategy


@pytest.mark.parametrize("criteria", [
    {"public_uuid": "08e404e7-9ab4-4bb7-975c-8aa64d35d20e"},
    {"full_name": "Synthetic Patient"},
    {"date_of_birth": date(2000, 1, 2)},
    {"phone": "555-0100"},
    {"id_type": "passport", "id_value": "test"},
    {"id_type": "passport", "id_value": "test", "date_of_birth": date(2000, 1, 2)},
])
def test_search_preserves_filters_in_one_graph_call(criteria):
    """Each strategy passes its criteria to the same parameterized repository operation."""
    graph = Mock(spec=IGraph)
    PatientService(graph).search(criteria)
    graph.search_patients.assert_called_once_with(**criteria)


def test_patient_service_selects_first_matching_strategy_on_each_search():
    """The context selects independently on each call and passes the full criteria."""
    graph = Mock(spec=IGraph)
    first = Mock(spec=PatientSearchStrategy)
    second = Mock(spec=PatientSearchStrategy)
    first.matches.side_effect = [True, False]
    second.matches.return_value = True
    service = PatientService(graph, strategies=(first, second))
    combined = {"id_type": "passport", "id_value": "test", "phone": "555-0100"}
    phone_only = {"phone": "555-0100"}

    assert service.search(combined) is first.search.return_value
    second.matches.assert_not_called()
    assert service.search(phone_only) is second.search.return_value
    first.search.assert_called_once_with(graph, combined)
    second.search.assert_called_once_with(graph, phone_only)


@pytest.mark.parametrize("criteria", [{}, {"id_type": "passport"}, {"phone": "555", "unknown": 1}])
def test_search_rejects_bad_criteria_before_graph_access(criteria):
    """Incomplete and unknown filters do not execute a graph query."""
    graph = Mock(spec=IGraph)
    with pytest.raises(ServiceError) as error:
        PatientService(graph).search(criteria)
    assert error.value.code == "VALIDATION_FAILED"
    graph.search_patients.assert_not_called()
