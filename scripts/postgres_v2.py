"""Portable IFC and PayGuard contracts, on an explicitly disposable PostgreSQL backend."""

import json
import unittest

from scripts import postgres_contract
from tests import test_ifc, test_payguard


class PrivateSchema:
    def database(self):
        postgres_contract.PostgresContract.setup_backend(self)
        return self.target


class ReadFlow(PrivateSchema, test_ifc.NonInterference):
    pass


class Mandates(PrivateSchema, test_payguard.AuthorityTests):
    pass


class PaymentFlow(PrivateSchema, test_payguard.ReadTests):
    pass


class Budget(PrivateSchema, test_payguard.EconomicTests):
    pass


class Settlement(PrivateSchema, test_payguard.SettlementTests):
    pass


class Solver(PrivateSchema, test_payguard.SolverTests):
    pass


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    print("GRAFT_POSTGRES_SUMMARY " + json.dumps({
        "ran": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
        "skipped": len(result.skipped),
    }, sort_keys=True))
    raise SystemExit(0 if result.testsRun and result.wasSuccessful() and not result.skipped else 1)
