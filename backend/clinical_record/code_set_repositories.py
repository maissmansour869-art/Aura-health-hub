"""Store reference code sets and codes in Neo4j."""

from uuid import uuid4

from backend.infrastructure.neo4j import graph_session


class ReferenceCodeRepository:
    # Run a catalog query and return the matching items.
    def _query(self, query, *, tx=None, write=False, **parameters):
        # Read the results before closing the transaction.
        def rows(transaction):
            return [row["item"] for row in transaction.run(query, **parameters)]

        if tx is not None:
            return rows(tx)
        with graph_session() as session:
            execute = session.execute_write if write else session.execute_read
            return execute(rows)

    # List available reference code sets.
    def list_sets(self):
        return self._query(
            "MATCH (catalog:ReferenceCodeSet) "
            "RETURN catalog {.uuid, .name, .version} AS item ORDER BY catalog.name, catalog.version, catalog.uuid"
        )

    # Add a reference code set with a public UUID.
    def create_set(self, fields, *, tx=None):
        return self._query(
            "CREATE (catalog:ReferenceCodeSet) SET catalog = $fields RETURN catalog {.uuid, .name, .version} AS item",
            tx=tx, write=True, fields=fields | {"uuid": str(uuid4())},
        )[0]

    # Update the name or version of a code set.
    def update_set(self, set_uuid, fields, *, tx=None):
        return self._query(
            "MATCH (catalog:ReferenceCodeSet {uuid: $uuid}) SET catalog += $fields RETURN catalog {.uuid, .name, .version} AS item",
            tx=tx, write=True, uuid=str(set_uuid), fields=fields,
        )

    # Return the set's codes, with an empty list for an existing empty set.
    def list_codes(self, set_uuid, include_inactive):
        return self._query(
            """
            MATCH (catalog:ReferenceCodeSet {uuid: $uuid})
            OPTIONAL MATCH (catalog)-[:CONTAINS]->(code:ReferenceCode)
            WHERE $include_inactive OR code.active
            WITH catalog, code ORDER BY code.code, code.uuid
            WITH catalog, collect(code {.uuid, .code, .display_name, .active}) AS codes
            RETURN codes AS item
            """,
            uuid=str(set_uuid), include_inactive=include_inactive,
        )

    # Add a code to an existing set.
    def create_code(self, set_uuid, fields, *, tx=None):
        return self._query(
            """
            MATCH (catalog:ReferenceCodeSet {uuid: $uuid})
            CREATE (catalog)-[:CONTAINS]->(code:ReferenceCode)
            SET code = $fields
            RETURN code {.uuid, .code, .display_name, .active} AS item
            """,
            tx=tx, write=True, uuid=str(set_uuid), fields=fields | {"uuid": str(uuid4()), "set_uuid": str(set_uuid)},
        )

    # Update code metadata while keeping the code UUID and its links.
    def update_code(self, code_uuid, fields, *, tx=None):
        return self._query(
            """
            MATCH (:ReferenceCodeSet)-[:CONTAINS]->(code:ReferenceCode {uuid: $uuid})
            SET code += $fields RETURN code {.uuid, .code, .display_name, .active} AS item
            """,
            tx=tx, write=True, uuid=str(code_uuid), fields=fields,
        )
