"""Keep clinical write results and pending audit events in Neo4j."""

import json
from datetime import date, datetime
from uuid import uuid4

from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import graph_session


class ClinicalOperationRepository:
    # Save the change, result and pending event in one transaction.
    def execute(self, scope, key, digest, event, write):
        with graph_session() as session:
            return session.execute_write(self._execute, scope, str(key), digest, event, write, str(uuid4()))

    # Reserve the key or return the result of an earlier request.
    def _execute(self, tx, scope, key, digest, event, write, event_id):
        # The unique key makes concurrent requests wait for the first transaction.
        operation = tx.run(
            """
            MERGE (operation:ClinicalOperation {scope: $scope, request_key: $key})
            ON CREATE SET operation.digest = $digest, operation.event_id = $event_id
            RETURN properties(operation) AS operation
            """,
            scope=scope, key=key, digest=digest, event_id=event_id,
        ).single(strict=True)["operation"]
        if operation["digest"] != digest:
            raise ServiceError("IDEMPOTENCY_CONFLICT", "Use a new key for a different request.")
        if "result_json" not in operation:
            item, entity_id, version, snapshot_field = write(tx)
            data = dict(item)
            params = event | {
                "entity_id": str(entity_id), "version_number": version, "snapshot_field": snapshot_field,
            }
            # Keep clinical content in its immutable version, not in the operation log.
            if snapshot_field:
                data.pop(snapshot_field)
            for name in ("clinical_date", "created_at", "signed_at"):
                if data.get(name) is not None:
                    data[name] = data[name].isoformat()
            params["result_json"] = json.dumps(data, ensure_ascii=False)
            operation = tx.run(
                """
                MATCH (operation:ClinicalOperation {scope: $scope, request_key: $key})
                SET operation += $fields, operation.occurred_at = datetime(),
                    operation.next_attempt_at = operation.occurred_at
                RETURN properties(operation) AS operation
                """,
                scope=scope, key=key, fields=params,
            ).single(strict=True)["operation"]
        return operation, self._result(tx, operation)

    # Read the saved response and recover its content from the exact version.
    def _result(self, tx, operation):
        result = json.loads(operation["result_json"])
        if field := operation.get("snapshot_field"):
            row = tx.run(
                """
                MATCH (version:ClinicalEntryVersion {entry_uuid: $uuid, version_number: $number})
                RETURN version.snapshot_json AS snapshot
                """,
                uuid=operation["entity_id"], number=operation["version_number"],
            ).single(strict=True)
            result[field] = json.loads(row["snapshot"])
        if result.get("clinical_date") is not None:
            result["clinical_date"] = date.fromisoformat(result["clinical_date"])
        for name in ("created_at", "signed_at"):
            if result.get(name) is not None:
                result[name] = datetime.fromisoformat(result[name])
        return result

    # Read the oldest events that are due for delivery.
    def pending(self, limit):
        with graph_session() as session:
            return session.execute_read(self._pending, limit)

    # Return only the audit fields needed by the delivery worker.
    def _pending(self, tx, limit):
        return [row["event"] for row in tx.run(
            """
            MATCH (operation:ClinicalOperation)
            WHERE operation.next_attempt_at <= datetime() AND operation.delivered_at IS NULL
            RETURN operation {.event_id, .tenant_id, .user_id, .action, .entity, .entity_id, .ip_address, .occurred_at} AS event
            ORDER BY operation.next_attempt_at, operation.event_id LIMIT $limit
            """,
            limit=limit,
        )]

    # Mark the event delivered only after PostgreSQL has committed.
    def mark_delivered(self, event_id):
        with graph_session() as session:
            session.run(
                """
                MATCH (operation:ClinicalOperation {event_id: $event_id})
                WHERE operation.delivered_at IS NULL
                SET operation.delivered_at = datetime() REMOVE operation.next_attempt_at
                """,
                event_id=event_id,
            ).consume()

    # Give other pending events a turn before retrying a failed event.
    def defer(self, event_id, seconds):
        with graph_session() as session:
            session.run(
                """
                MATCH (operation:ClinicalOperation {event_id: $event_id})
                WHERE operation.delivered_at IS NULL
                SET operation.next_attempt_at = datetime() + duration({seconds: $seconds})
                """,
                event_id=event_id, seconds=seconds,
            ).consume()
