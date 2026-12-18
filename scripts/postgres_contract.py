"""Run only on a disposable test instance. No implicit default database."""

import os
import re
import unittest
import uuid

import psycopg
from psycopg.rows import dict_row

from graft.ledger import Database
from tests.test_ledger import LedgerContract


def isolated(schema):
    if not re.fullmatch("graft_test_[0-9a-f]{32}", schema):
        raise ValueError("invalid test schema")
    return Database(
        "postgresql://",
        connect=lambda: psycopg.connect(
            os.environ["GRAFT_DISPOSABLE_POSTGRES"], row_factory=dict_row,
            options=f"-c search_path={schema}", connect_timeout=5,
        ),
    )


class PostgresContract(LedgerContract, unittest.TestCase):
    driver_error = psycopg.Error

    def setup_backend(self):
        dsn = os.environ["GRAFT_DISPOSABLE_POSTGRES"]
        schema = "graft_test_" + uuid.uuid4().hex
        with psycopg.connect(dsn) as db:
            db.execute(f"CREATE SCHEMA {schema}")

        def cleanup():
            with psycopg.connect(dsn) as db:
                db.execute(f"DROP SCHEMA {schema} CASCADE")

        self.addCleanup(cleanup)
        self.crash_target = schema
        self.target = isolated(schema)


if __name__ == "__main__":
    unittest.main()
