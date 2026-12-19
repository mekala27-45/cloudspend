"""Compare the budget rules with all assignments and every possible subset of choices."""

from contextlib import closing
from itertools import combinations, product
import json
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from build_demo import MONTH, ROOT, SAMPLE, RECOVERY, budget_frames
from cloudspend_close.budget import analyze
from cloudspend_close.pipeline import CloseLedger, ValidationError


WHEN = "2026-12-10T12:00:00Z"
EXTRA = ROOT / "data" / "extra_disputes.csv"


def snapshot(base, alternatives):
    def row(value):
        return dict(billing_month=MONTH, amount_micro_usd=value, service="test", team="a",
                    category="usage", observed_at=WHEN)
    return dict(as_of=WHEN, billing_month=MONTH, lines={"known": row(base)},
                bill_micro_usd=None if alternatives else base,
                quarantined={key: dict(revision=1, variants=list(map(row, options)))
                             for key, options in alternatives.items()})


def completions(base, amounts, fixed):
    free = [values for key, values in amounts.items() if key not in fixed]
    return [base + sum(fixed.values()) + sum(row) for row in product(*free)]


def exhaustive_count(base, amounts, cap, over):
    for k in range(len(amounts) + 1):
        for keys in combinations(amounts, k):
            for values in product(*(amounts[key] for key in keys)):
                totals = completions(base, amounts, dict(zip(keys, values)))
                if all((total > cap) == over for total in totals):
                    return k
    return None


class BudgetTests(unittest.TestCase):
    def test_smallest_examples_match_an_exhaustive_search(self):
        rng = random.Random(742)
        for n in range(5):
            for _ in range(20):
                base = rng.randrange(-10, 21)
                amounts = {str(i): [rng.randrange(-10, 16) for _ in range(rng.randint(2, 3))]
                           for i in range(n)}
                totals = completions(base, amounts, {})
                cap = max(0, rng.choice(totals))
                for limit in {cap, max(0, cap-1), cap+1}:
                    report = analyze(snapshot(base, amounts), limit)
                    self.assertEqual(report["minimum_micro_usd"], min(totals))
                    self.assertEqual(report["maximum_micro_usd"], max(totals))
                    for over, name in [(True, "over"), (False, "within")]:
                        case = report["sufficient_for_" + name]
                        needed = exhaustive_count(base, amounts, limit, over)
                        if case is None:
                            self.assertIsNone(needed)
                            continue
                        fixed = {c["id"]: amounts[c["id"]][c["option_index"]]
                                 for c in case["choices"]}
                        self.assertEqual(case["count"], needed)
                        self.assertEqual(len(fixed), needed)
                        rest = completions(base, amounts, fixed)
                        self.assertTrue(all((t > limit) == over for t in rest))
                        self.assertEqual(case["bound_micro_usd"], min(rest) if over else max(rest))

    def test_credit_and_strict_one_micro_boundary(self):
        report = analyze(snapshot(100, {"a": [-10, 0], "b": [0, 10]}), 100)
        self.assertEqual(report["sufficient_for_over"]["count"], 2)
        self.assertEqual(report["sufficient_for_within"]["count"], 1)
        self.assertEqual(report["sufficient_for_within"]["choices"][0]["id"], "a")
        value = 2**53 + 1
        self.assertEqual(analyze(snapshot(value, {}), value)["outcome"], "within")
        self.assertEqual(analyze(snapshot(value, {}), value - 1)["outcome"], "over")
        self.assertEqual(analyze(snapshot(0, {"credit": [-40, 10]}), 0)["outcome"], "depends")

    def test_equal_amounts_do_not_settle_an_ownership_dispute(self):
        snap = snapshot(0, {"x": [50, 50]})
        snap["quarantined"]["x"]["variants"][0]["team"] = "b"
        overall = analyze(snap, 50)
        self.assertIsNone(overall["month_bill_micro_usd"])
        self.assertEqual(overall["minimum_micro_usd"], 50)
        self.assertEqual(overall["maximum_micro_usd"], 50)
        self.assertEqual(overall["sufficient_for_within"]["count"], 0)
        self.assertIsNone(overall["sufficient_for_over"])
        for team in ("A", "b"):
            report = analyze(snap, 49, team=team)
            self.assertEqual((report["minimum_micro_usd"], report["maximum_micro_usd"]), (0, 50))

    def test_data_remains_unresolved_until_correction_arrives(self):
        with closing(CloseLedger()) as ledger:
            ledger.ingest_csv(SAMPLE)
            ledger.ingest_csv(RECOVERY)
            snap = ledger.snapshot(WHEN, billing_month=MONTH)
            disputed = analyze(snap, 2280000000)
            self.assertEqual(disputed["outcome"], "depends")
            self.assertEqual((disputed["minimum_usd"], disputed["maximum_usd"]),
                             ("2271.375", "2286.375"))
            self.assertEqual(snap, ledger.snapshot(WHEN, billing_month=MONTH))
            self.assertIsNone(snap["bill_micro_usd"])
            final = analyze(ledger.snapshot("2026-12-12T09:00:00Z", billing_month=MONTH), 2280000000)
            self.assertEqual(final["outcome"], "within")
            self.assertEqual(final["month_bill_micro_usd"], 2279625000)
            self.assertEqual(final["disputed_lines"], [])

    def test_moved_charge_is_a_zero_option_on_both_sides(self):
        with closing(CloseLedger()) as ledger:
            ledger.ingest_csv(EXTRA)
            for month in ("2026-11", "2026-12"):
                result = analyze(ledger.snapshot(WHEN, billing_month=month), 0, team="data")
                line = result["disputed_lines"][0]
                self.assertEqual(line["id"], "aws|aws-prod|storage-060")
                self.assertEqual(sorted(v["contribution_micro_usd"] for v in line["options"]),
                                 [0, 100000000])
                self.assertEqual(sum(v["in_scope"] for v in line["options"]), 1)

    def test_many_disputes_are_optimized_without_enumerating_assignments(self):
        result = analyze(snapshot(0, {f"k{i:04d}": [0, 1] for i in range(1000)}), 500)
        self.assertEqual(result["sufficient_for_over"]["count"], 501)
        self.assertEqual(result["sufficient_for_within"]["count"], 500)

    def test_bad_cap_or_unknown_scope_is_rejected(self):
        snap = snapshot(0, {})
        for invalid in (True, 0.1, -1):
            with self.assertRaises(ValidationError):
                analyze(snap, invalid)
        for team in ("", "missing"):
            with self.assertRaises(ValidationError):
                analyze(snap, 0, team=team)
        with self.assertRaises(ValidationError):
            analyze(dict(snap, billing_month=None), 0)

    def test_stress_example_does_not_change_the_original(self):
        frames = budget_frames()
        original = frames["dispute"][0]
        stress = frames["stress"][0]
        self.assertEqual(len(original["disputed_lines"]), 1)
        self.assertEqual(len(stress["disputed_lines"]), 4)
        self.assertEqual(stress["minimum_micro_usd"], "2251375000")
        self.assertEqual(stress["maximum_micro_usd"], "2426375000")

    def test_cli_cap_uses_fixed_point_validation(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "sample.db"
            with closing(CloseLedger(db)) as ledger:
                ledger.ingest_csv(SAMPLE)
            def invoke(cap):
                return subprocess.run(
                    [sys.executable, "-m", "cloudspend_close.cli", "budget", "--db", str(db),
                     "--billing-month", MONTH, "--as-of", WHEN, "--team", "ML", "--cap", cap],
                    cwd=ROOT, text=True, capture_output=True, timeout=15,
                )
            for cap in ["-1", "0.0000001", "nan", "1e2"]:
                self.assertNotEqual(invoke(cap).returncode, 0)
            self.assertEqual(json.loads(invoke("245").stdout)["outcome"], "within")
            self.assertEqual(json.loads(invoke("244.999999").stdout)["outcome"], "depends")
