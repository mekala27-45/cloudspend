"""Checks against independent totals, including late corrections and bad input."""

from contextlib import closing
import csv
from itertools import permutations
from pathlib import Path
from random import Random
import tempfile
import unittest

from build_demo import SAMPLE, RECOVERY, MONTH, CLOSE
from cloudspend_close.pipeline import CloseLedger, ValidationError, parse_micro_usd, parse_utc_z

EARLY = "2026-12-08T12:00:00Z"
DISPUTE = "2026-12-10T12:00:00Z"
FINAL = "2026-12-12T12:00:00Z"


class TestRevisions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = CloseLedger(self.root / "bill.db")
        self.addCleanup(self.db.close)
        with SAMPLE.open(encoding="utf-8", newline="") as f:
            self.rows = list(csv.DictReader(f))

    def feed(self, rows, db=None):
        path = self.root / "incoming.csv"
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.rows[0])
            writer.writeheader()
            writer.writerows(rows)
        return (db or self.db).ingest_csv(path)

    def test_conflict_is_not_a_saving_and_recovery_is_not_new_spend(self):
        self.db.ingest_csv(SAMPLE)
        before = self.db.snapshot(EARLY)
        pending = self.db.explain_delta(EARLY, DISPUTE)
        self.assertFalse(pending["reconciled"])
        self.assertIsNone(pending["net_delta_micro_usd"])
        self.assertIsNone(pending["net_delta_usd"])
        self.assertIsNone(self.db.snapshot(DISPUTE)["bill_micro_usd"])
        self.assertEqual(pending["known_subtotal_delta_micro_usd"], -210_000_000)
        self.assertEqual(pending["by_reason_micro_usd"], {"excluded_conflict": -210_000_000})
        self.assertEqual(pending["team_deltas_micro_usd"], {"ml": -210_000_000})
        self.db.ingest_csv(RECOVERY)
        after = self.db.explain_delta(DISPUTE, FINAL)
        self.assertIsNone(after["net_delta_usd"])
        self.assertEqual(after["by_reason_micro_usd"], {"reinstated_from_conflict": 238_250_000})
        self.assertEqual(before, self.db.snapshot(EARLY))
        self.assertEqual(pending, self.db.explain_delta(EARLY, DISPUTE))
        closed = self.db.explain_delta(CLOSE, FINAL)
        self.assertTrue(closed["reconciled"])
        self.assertEqual(closed["net_delta_micro_usd"], 119_375_000)
        self.assertEqual(closed["to_total_micro_usd"], 2_279_625_000)

    def test_same_timestamp_different_amounts_never_pick_a_winner(self):
        variants = [dict(self.rows[0], amount=str(v)) for v in (10, 20, 30)]
        outputs = []
        for order in permutations(variants):
            with closing(CloseLedger()) as db:
                self.feed(order, db)
                outputs.append(db.snapshot(FINAL))
        self.assertTrue(all(s == outputs[0] for s in outputs))
        self.assertEqual(outputs[0]["quarantined_line_count"], 1)

    def test_month_correction_never_resurrects_an_old_row(self):
        row = self.rows[0]
        self.feed([row, dict(row, revision="2", billing_month="2026-12", observed_at=EARLY)])
        for month, reason, amount in [
            (MONTH, "moved_out_of_billing_month", -1_000_000_000),
            ("2026-12", "moved_into_billing_month", 1_000_000_000),
        ]:
            out = self.db.explain_delta(CLOSE, EARLY, billing_month=month)
            self.assertEqual(out["net_delta_micro_usd"], amount)
            self.assertEqual(out["by_reason_micro_usd"], {reason: amount})
            self.assertTrue(out["reconciled"])

    def test_change_of_team_and_amount_in_one_revision(self):
        row = self.rows[0]
        self.feed([row, dict(row, revision="3", team="apps", amount="99.999999", observed_at=EARLY)])
        out = self.db.explain_delta(CLOSE, EARLY)
        self.assertEqual(out["team_deltas_micro_usd"], {"platform": -1_000_000_000, "apps": 99_999_999})
        self.assertEqual(out["net_delta_micro_usd"], -900_000_001)

    def test_bad_input_leaves_no_partial_batch(self):
        for field, bad in [
            ("amount","1.0000009"), ("amount","NaN"), ("amount","1e10"),
            ("amount","9223372036854.775808"), ("revision","0"), ("revision","4.1"),
            ("observed_at","2026-02-29T00:00:00Z"), ("billing_month","2026-13"),
            ("currency","JPY"), ("account","ambiguous|key"), ("line_id",""),
        ]:
            with self.subTest(field=field, bad=bad), self.assertRaises(ValidationError):
                self.feed([self.rows[0], dict(self.rows[2], **{field:bad})])
            self.assertEqual(self.db.snapshot(FINAL)["resolved_line_count"], 0)

    def test_rejects_ragged_csv_and_duplicate_headers(self):
        header = ",".join(self.rows[0])
        path = self.root / "bad.csv"
        for data in (header + ",team\n", header + "\naws,x\n"):
            path.write_text(data, encoding="utf-8")
            with self.assertRaises(ValidationError):
                self.db.ingest_csv(path)

    def test_microsecond_cutoff_is_inclusive(self):
        self.assertEqual(parse_micro_usd("-0.000001"), -1)
        self.assertEqual(parse_utc_z("1969-12-31T23:59:59.999999Z")[1], -1)
        at = "2026-12-08T12:00:00.000001Z"
        self.feed([dict(self.rows[0], observed_at=at, amount="0.000001")])
        self.assertEqual(self.db.snapshot(EARLY)["total_micro_usd"], 0)
        self.assertEqual(self.db.snapshot(at)["total_micro_usd"], 1)
        with self.assertRaises(ValidationError):
            self.db.explain_delta(at, EARLY)

    def test_persistence_and_canonical_duplicate(self):
        self.feed([self.rows[0]])
        equivalent = dict(self.rows[0], observed_at="2026-12-01T12:00:00.000000Z", amount="1000")
        self.assertEqual(self.feed([equivalent])["duplicates_skipped"], 1)
        with closing(CloseLedger(self.root / "bill.db")) as reopened:
            self.assertEqual(reopened.snapshot(FINAL), self.db.snapshot(FINAL))

    def test_random_log_matches_independent_reference_across_cutoffs(self):
        rng = Random(1583)
        rows = []
        for i in range(250):
            for rev in range(1, 5):
                rows.append(dict(self.rows[0], revision=str(rev), line_id=str(i % 50),
                                 account=str(i // 50), amount=str(rng.randint(-50, 300)),
                                 observed_at=f"2026-12-{rng.randint(1, 12):02d}T00:00:00Z"))
        rows += rows[:100]
        rng.shuffle(rows)
        self.assertEqual(self.feed(rows)["duplicates_skipped"], 100)
        for day in range(1, 13):
            cutoff = f"2026-12-{day:02d}T00:00:00Z"
            latest = {}
            for r in sorted(rows, key=lambda r: int(r["revision"])):
                if r["observed_at"] <= cutoff:
                    latest[r["account"],r["line_id"]] = int(r["amount"])
            out = self.db.snapshot(cutoff, billing_month=MONTH)
            self.assertEqual(out["total_micro_usd"], sum(latest.values()) * 1_000_000)
            self.assertEqual(out["resolved_line_count"], len(latest))
