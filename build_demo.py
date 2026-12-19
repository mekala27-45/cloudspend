"""Build the offline demo directly from the same ledger as the CLI."""

import argparse
from contextlib import closing
import csv
import json
from pathlib import Path

from cloudspend_close.budget import exposure
from cloudspend_close.pipeline import CloseLedger

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "data" / "revisions.csv"
RECOVERY = ROOT / "data" / "correction.csv"
CLOSE = "2026-12-03T00:00:00Z"
MONTH = "2026-11"
DATES = (5, 8, 10, 12)


def render():
    with closing(CloseLedger()) as ledger:
        ledger.ingest_csv(SAMPLE)
        ledger.ingest_csv(RECOVERY)
        frames = []
        for day in DATES:
            end = f"2026-12-{day:02d}T12:00:00Z"
            snapshot = ledger.snapshot(end, billing_month=MONTH)
            delta = ledger.explain_delta(CLOSE, end, billing_month=MONTH)
            frames.append({"day": day, "snapshot": snapshot, "delta": delta})
        start = ledger.snapshot(CLOSE, billing_month=MONTH)
    rows = []
    for path in (SAMPLE, RECOVERY):
        with path.open(newline="", encoding="utf-8") as f:
            rows.extend(csv.DictReader(f))
    return {"start": start, "frames": frames, "observations": rows}


def _web_values(value):
    """Send micro-USD as decimal strings so the browser can use BigInt."""
    if isinstance(value, dict):
        return {k: str(v) if k.endswith("_micro_usd") and v is not None else _web_values(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_web_values(item) for item in value]
    return value


def budget_frames():
    with closing(CloseLedger()) as ledger:
        ledger.ingest_csv(SAMPLE)
        ledger.ingest_csv(RECOVERY)
        result = {}
        for scenario, day in (("dispute", 10), ("resolved", 12), ("stress", 10)):
            if scenario == "stress":
                ledger.ingest_csv(ROOT / "data" / "extra_disputes.csv")
            current = ledger.snapshot(f"2026-12-{day}T12:00:00Z", billing_month=MONTH)
            teams = {r["team"] for r in current["lines"].values()}
            teams.update(r["team"] for issue in current["quarantined"].values()
                         for r in issue["variants"] if r["billing_month"] == MONTH)
            result[scenario] = [exposure(current, team) for team in [None, *sorted(teams)]]
        return _web_values(result)


def budget_page():
    template = (ROOT / "templates" / "budget.html").read_text(encoding="utf-8")
    data = json.dumps(budget_frames(), sort_keys=True, separators=(",", ":"))
    if template.count("BUDGET_DATA") != 1:
        raise ValueError("Expected one budget template marker")
    return template.replace("BUDGET_DATA", data.replace("<", "\\u003c"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    payload = json.dumps(render(), ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    files = {
        "budget.html": budget_page(),
        "snapshots.js": "const ledger = " + payload + ";\n",
        "example.csv": SAMPLE.read_text(encoding="utf-8").rstrip() + "\n"
                       + RECOVERY.read_text(encoding="utf-8").split("\n", 1)[1],
    }
    for name, expected in files.items():
        path = ROOT / "docs" / name
        if args.check:
            if path.read_text(encoding="utf-8") != expected:
                raise SystemExit(f"Stale demo file {name}. Run python build_demo.py")
        else:
            path.write_text(expected, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
