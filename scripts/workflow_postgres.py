"""Apply the business case and cascade contract to the same disposable PostgreSQL setup."""

from scripts import postgres_contract
from tests import test_obligations


class PostgresWorkflow(test_obligations.WorkflowTests):
    def database(self):
        postgres_contract.PostgresContract.setup_backend(self)
        return self.target
