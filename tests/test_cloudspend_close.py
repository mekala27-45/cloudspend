import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cloudspend_close.pipeline import CloseLedger, ValidationError, parse_micro_usd, parse_utc_z


FIXTURE = Path(__file__).resolve().parents[1] / "data" / "revisions.csv"


class TestCloudSpendClose(unittest.TestCase):
    def test_parsers_enforce_utc_z_and_exact_micro_usd(self):
        norm, epoch_us = parse_utc_z("2026-12-01T00:00:00Z")
        self.assertEqual(norm, "2026-12-01T00:00:00Z")
        self.assertGreater(epoch_us, 0)
        with self.assertRaises(ValidationError):
            parse_utc_z("2026-12-01T00:00:00+00:00")
        with self.assertRaises(ValidationError):
            parse_utc_z("2026-12-01 00:00:00")

        self.assertEqual(parse_micro_usd("12.345678"), 12_345_678)
        self.assertEqual(parse_micro_usd("-80.125"), -80_125_000)
        with self.assertRaises(ValidationError):
            parse_micro_usd("1.1234567")

    def test_rejects_non_usd_currency(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "eur.csv"
            bad.write_text(
                "provider,account,line_id,revision,observed_at,billing_month,service,team,category,currency,amount\n"
                "aws,acct,l1,1,2026-12-01T00:00:00Z,2026-11,ec2,platform,usage,EUR,10.00\n",
                encoding="utf-8",
            )
            ledger = CloseLedger(":memory:")
            try:
                with self.assertRaisesRegex(ValidationError, "EUR"):
                    ledger.ingest_csv(bad)
            finally:
                ledger.close()

    def test_fixture_idempotency_out_of_order_cutoffs_and_delta(self):
        ledger = CloseLedger(":memory:")
        try:
            ing1 = ledger.ingest_csv(FIXTURE)
            self.assertEqual(ing1, {"rows_read": 12, "rows_inserted": 11, "duplicates_skipped": 1})
            # Second ingest is completely idempotent.
            ing2 = ledger.ingest_csv(FIXTURE)
            self.assertEqual(ing2, {"rows_read": 12, "rows_inserted": 0, "duplicates_skipped": 12})

            # Close cutoff 2026-12-03: rev 2 of aks-010 ($550.25) beats later-arriving rev 1 ($600.00).
            s1 = ledger.snapshot("2026-12-03T00:00:00Z", billing_month="2026-11")
            self.assertFalse(s1["has_unresolved_conflicts"])
            self.assertEqual(s1["lines"]["azure|az-core|aks-010"]["amount_micro_usd"], 550_250_000)
            self.assertEqual(s1["total_micro_usd"], 2_160_250_000)

            # Restated cutoff 2026-12-08: includes late charge, credit, update, and zero-net team move.
            diff = ledger.explain_delta(
                "2026-12-03T00:00:00Z", "2026-12-08T00:00:00Z", billing_month="2026-11"
            )
            self.assertFalse(diff["has_unresolved_conflicts"])
            self.assertTrue(diff["reconciled"])
            self.assertEqual(diff["from_total_micro_usd"], 2_160_250_000)
            self.assertEqual(diff["to_total_micro_usd"], 2_251_375_000)
            self.assertEqual(diff["net_delta_micro_usd"], 91_125_000)
            reasons = {c["reason"] for c in diff["changes"]}
            self.assertEqual(reasons, {"late_charge", "late_credit", "amount_updated", "team_reassignment"})
            self.assertEqual(diff["team_deltas_micro_usd"]["analytics"], 400_000_000)
            self.assertEqual(diff["team_deltas_micro_usd"]["data"], -354_625_000)
            self.assertEqual(diff["team_deltas_micro_usd"]["platform"], 45_750_000)

            # Future conflicting latest revision at 2026-12-10 quarantines nat-050 without altering earlier cutoffs.
            s3 = ledger.snapshot("2026-12-10T12:00:00Z", billing_month="2026-11")
            self.assertTrue(s3["has_unresolved_conflicts"])
            self.assertEqual(s3["quarantined_line_count"], 1)
            self.assertIn("azure|az-core|nat-050", s3["quarantined"])
            self.assertEqual(s3["total_micro_usd"], 2_041_375_000)

            # Re-checking earlier cutoff confirms it remains clean and unchanged.
            s1_again = ledger.snapshot("2026-12-03T00:00:00Z", billing_month="2026-11")
            self.assertFalse(s1_again["has_unresolved_conflicts"])
            self.assertEqual(s1_again["total_micro_usd"], 2_160_250_000)
        finally:
            ledger.close()

    def test_cli_emits_structured_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "close.db")
            p1 = subprocess.run(
                [sys.executable, "-m", "cloudspend_close.cli", "ingest", "--db", db, "--csv", str(FIXTURE)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(p1.stdout)["duplicates_skipped"], 1)

            p2 = subprocess.run(
                [
                    sys.executable, "-m", "cloudspend_close.cli", "diff",
                    "--db", db,
                    "--from-as-of", "2026-12-03T00:00:00Z",
                    "--to-as-of", "2026-12-08T00:00:00Z",
                    "--billing-month", "2026-11",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(p2.stdout)
            self.assertEqual(data["net_delta_usd"], "91.125")
            self.assertTrue(data["reconciled"])


if __name__ == "__main__":
    unittest.main()
