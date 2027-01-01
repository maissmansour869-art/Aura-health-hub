"""Keep upload intent outside the transaction that can lose the clinical result."""

from uuid import uuid4

from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import graph_session


class UploadRepository:
    # Read the durable intent and check for a saved request receipt.
    def find(self, key):
        with graph_session() as session:
            row = session.run("""
                MATCH (intent:ClinicalUploadIntent {object_key:$key})
                OPTIONAL MATCH (op:ClinicalOperation {scope:intent.scope, request_key:intent.request_key})
                RETURN properties(intent) AS intent, op IS NOT NULL AS recorded
            """, key=key).single()
            return row.data() if row else None

    # Record the attempt in a separate committed transaction before sending bytes.
    def prepare(self, fields):
        with graph_session() as session:
            row = session.run("""
                MERGE (intent:ClinicalUploadIntent {object_key:$object_key})
                ON CREATE SET intent += $fields, intent.state = 'prepared'
                WITH intent WHERE intent.state IN ['prepared','cleaned']
                    AND intent.scope = $fields.scope AND intent.request_key = $fields.request_key
                    AND intent.sha256 = $fields.sha256 AND intent.bucket = $fields.bucket
                    AND intent.endpoint = $fields.endpoint
                SET intent.state = 'prepared', intent.started_at = datetime(), intent.event_id = $event_id
                RETURN intent.object_key AS key
            """, object_key=fields["object_key"], fields=fields, event_id=str(uuid4())).single()
            if row is None:
                raise ServiceError("SERVICE_UNAVAILABLE", "Attachment recovery is pending.")

    # Publish the attachment and the committed state together.
    def commit(self, tx, key):
        row = tx.run("""
            MATCH (intent:ClinicalUploadIntent {object_key:$key, state:'prepared'})
            SET intent.state = 'committed'
            RETURN intent.object_key AS key
        """, key=key).single()
        if row is None:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment intent is missing.")

    # Confirm the waiting period using the database clock.
    def eligible(self, key, hours):
        with graph_session() as session:
            return session.run("""
                MATCH (intent:ClinicalUploadIntent {object_key:$key})
                WHERE intent.state = 'deleting' OR
                    (intent.state = 'prepared' AND intent.started_at <= datetime() - duration({hours:$hours}))
                RETURN intent.object_key AS key
            """, key=key, hours=hours).single() is not None

    # Keep a durable recovery point before deletion and after confirmation.
    def transition(self, key, previous, state):
        with graph_session() as session:
            row = session.run("""
                MATCH (intent:ClinicalUploadIntent {object_key:$key, state:$previous})
                SET intent.state = $state, intent.changed_at = datetime()
                RETURN intent.changed_at AS changed_at
            """, key=key, previous=previous, state=state).single()
            if row is None:
                raise ServiceError("SERVICE_UNAVAILABLE", "Attachment state changed.")
            return row["changed_at"]
