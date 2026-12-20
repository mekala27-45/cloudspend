"""JSON CLI for cloudspend-close."""

from __future__ import annotations

import argparse
import json
import sqlite3
import csv
from contextlib import closing
from pathlib import Path

from .budget import analyze
from .pipeline import CloseLedger, parse_micro_usd


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="cloudspend-close",
        description="Explain cloud bill changes after close using exact micro-USD revisions.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ing = sub.add_parser("ingest", help="Ingest a normalized revision CSV into SQLite.")
    p_ing.add_argument("--db", required=True)
    p_ing.add_argument("--csv", required=True)

    p_snap = sub.add_parser("snapshot", help="Emit an as-of snapshot as JSON.")
    p_snap.add_argument("--db", required=True)
    p_snap.add_argument("--as-of", required=True)
    p_snap.add_argument("--billing-month", default=None)

    p_diff = sub.add_parser("diff", help="Explain the delta between two as-of cutoffs as JSON.")
    p_diff.add_argument("--db", required=True)
    p_diff.add_argument("--from-as-of", required=True)
    p_diff.add_argument("--to-as-of", required=True)
    p_diff.add_argument("--billing-month", default=None)

    p_cap = sub.add_parser("budget", help="Compare a cap with the visible disputed alternatives.")
    p_cap.add_argument("--db", required=True)
    p_cap.add_argument("--as-of", required=True)
    p_cap.add_argument("--billing-month", required=True)
    p_cap.add_argument("--cap", required=True, help="Inclusive USD limit, up to six decimals")
    p_cap.add_argument("--team")

    args = parser.parse_args()
    if args.cmd != "ingest" and not Path(args.db).is_file():
        parser.error("No ledger found. Import the CSV first.")
    try:
        with closing(CloseLedger(args.db)) as ledger:
            if args.cmd == "ingest":
                out = ledger.ingest_csv(args.csv)
            elif args.cmd == "snapshot":
                out = ledger.snapshot(args.as_of, billing_month=args.billing_month)
            elif args.cmd == "budget":
                current = ledger.snapshot(args.as_of, billing_month=args.billing_month)
                out = analyze(current, parse_micro_usd(args.cap), team=args.team)
            else:
                out = ledger.explain_delta(
                    args.from_as_of, args.to_as_of, billing_month=args.billing_month
                )
            print(json.dumps(out, indent=2))
    except (ValueError, OSError, sqlite3.Error, csv.Error) as err:
        parser.error(str(err))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
