"""Keep the merge history in Neo4j without moving clinical records."""

from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import graph_session


class PatientMergeRepository:
    # Write the graph phase and confirm both original patient nodes exist.
    def apply(self, merge, operation):
        with graph_session() as session:
            session.execute_write(self._apply, merge, operation)

    # Record the operation once while keeping the original graph ownership.
    def _apply(self, tx, merge, operation):
        if operation.action == "merge":
            result = tx.run(
                """
                MATCH (source:Patient {public_uuid:$source}), (target:Patient {public_uuid:$target})
                MERGE (record:PatientMerge {uuid:$uuid})
                ON CREATE SET record.status='merged', record.change_manifest_json=$manifest,
                              record.reason=$reason, record.merged_at=datetime($accepted_at),
                              record.merged_by=$actor
                MERGE (record)-[:SOURCE_PATIENT]->(source)
                MERGE (record)-[:TARGET_PATIENT]->(target)
                RETURN record.uuid AS uuid
                """,
                source=str(merge.source_id), target=str(merge.target_id), uuid=str(merge.uuid),
                manifest=merge.change_manifest_json, reason=merge.reason,
                accepted_at=operation.accepted_at.isoformat(), actor=operation.actor_id,
            ).single()
        else:
            result = tx.run(
                """
                MATCH (record:PatientMerge {uuid:$uuid})-[:SOURCE_PATIENT]->(source:Patient {public_uuid:$source}),
                      (record)-[:TARGET_PATIENT]->(target:Patient {public_uuid:$target})
                SET record.status='reversed', record.reversed_at=datetime($accepted_at), record.reversed_by=$actor
                RETURN record.uuid AS uuid
                """,
                uuid=str(merge.uuid), source=str(merge.source_id), target=str(merge.target_id),
                accepted_at=operation.accepted_at.isoformat(), actor=operation.actor_id,
            ).single()
        if result is None:
            raise ServiceError("PATIENT_MERGE_PENDING", "The patient graph is not ready.", retry_after=10)
