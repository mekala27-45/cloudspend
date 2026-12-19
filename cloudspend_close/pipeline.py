"""SQLite-backed cloud billing revision log, as-of snapshot engine, and delta explainer."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional


REQUIRED_COLUMNS = (
    "provider",
    "account",
    "line_id",
    "revision",
    "observed_at",
    "billing_month",
    "service",
    "team",
    "category",
    "currency",
    "amount",
)

_UTC_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
_MONTH_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS revision_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    line_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    observed_at TEXT NOT NULL,
    observed_epoch_us INTEGER NOT NULL,
    billing_month TEXT NOT NULL,
    service TEXT NOT NULL,
    team TEXT NOT NULL,
    category TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    amount_micro_usd INTEGER NOT NULL,
    row_fingerprint TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_revision_lookup
ON revision_rows (provider, account, line_id, revision, observed_epoch_us);
"""


class ValidationError(ValueError):
    """Raised when a CSV revision row violates schema, timestamp, currency, or amount rules."""


def parse_utc_z(ts: str) -> tuple[str, int]:
    """Validate strict UTC Z timestamp and return (normalized_str, epoch_microseconds)."""
    cleaned = ts.strip()
    if not _UTC_Z_RE.match(cleaned):
        raise ValidationError(f"Invalid UTC Z timestamp: {ts!r}")
    try:
        dt = datetime.fromisoformat(cleaned[:-1] + "+00:00")
    except ValueError as exc:
        raise ValidationError("Invalid calendar date or time") from exc
    cleaned = dt.isoformat(timespec="microseconds" if dt.microsecond else "seconds")[:-6] + "Z"
    # Use integer arithmetic to avoid float rounding on microseconds.
    delta = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
    epoch_us = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return cleaned, epoch_us


def parse_micro_usd(amount_str: str) -> int:
    """Convert decimal USD string to exact integer micro-USD (1 USD = 1,000,000 micro-USD)."""
    cleaned = amount_str.strip()
    match = re.fullmatch(r"(-?)([0-9]{1,13})(?:\.([0-9]{1,6}))?", cleaned)
    if not match:
        raise ValidationError("Expected a fixed-point USD amount with at most six decimals")
    sign, whole, fraction = match.groups()
    amount = int(whole) * 1_000_000 + int((fraction or "").ljust(6, "0"))
    if amount > 2**63 - 1:
        raise ValidationError("Amount is outside the supported range")
    return -amount if sign else amount


def format_usd(micro_usd: int) -> str:
    """Format exact integer micro-USD as decimal USD string without float rounding."""
    sign = "-" if micro_usd < 0 else ""
    abs_val = abs(micro_usd)
    dollars = abs_val // 1_000_000
    frac = abs_val % 1_000_000
    return f"{sign}{dollars}.{frac:06d}".rstrip("0").rstrip(".") if frac else f"{sign}{dollars}.00"


@dataclass(frozen=True)
class RevisionRow:
    provider: str
    account: str
    line_id: str
    revision: int
    observed_at: str
    observed_epoch_us: int
    billing_month: str
    service: str
    team: str
    category: str
    currency: str
    amount_micro_usd: int

    @property
    def fingerprint(self) -> str:
        raw = json.dumps(
            [
                self.provider,
                self.account,
                self.line_id,
                self.revision,
                self.observed_at,
                self.billing_month,
                self.service,
                self.team,
                self.category,
                self.currency,
                self.amount_micro_usd,
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_csv_row(rec: Dict[str, str], row_num: int) -> RevisionRow:
    if None in rec or any(v is None for v in rec.values()):
        raise ValidationError(f"Row {row_num} has the wrong number of fields")
    missing = [col for col in REQUIRED_COLUMNS if col not in rec]
    if missing:
        raise ValidationError(f"Row {row_num}: missing columns {missing}")

    provider = rec["provider"].strip().lower()
    account = rec["account"].strip()
    line_id = rec["line_id"].strip()
    if any("|" in item for item in (provider, account, line_id)):
        raise ValidationError(f"Row {row_num} has a reserved character in its ID")
    if not provider or not account or not line_id:
        raise ValidationError(f"Row {row_num}: empty compound ID component")

    rev_raw = rec["revision"].strip()
    if not re.fullmatch(r"[0-9]{1,19}", rev_raw) or not 0 < int(rev_raw) < 2**63:
        raise ValidationError(f"Row {row_num}: revision must be positive integer, got {rev_raw!r}")
    revision = int(rev_raw)

    observed_at, observed_epoch_us = parse_utc_z(rec["observed_at"])
    billing_month = rec["billing_month"].strip()
    if not _MONTH_RE.match(billing_month):
        raise ValidationError(f"Row {row_num}: invalid billing_month {billing_month!r}")

    currency = rec["currency"].strip().upper()
    if currency != "USD":
        raise ValidationError(f"Row {row_num}: unsupported currency {currency!r} (only USD allowed)")

    service = rec["service"].strip().lower()
    team = rec["team"].strip().lower()
    category = rec["category"].strip().lower()
    if not service or not team or not category:
        raise ValidationError(f"Row {row_num}: empty service, team, or category")

    amount_micro_usd = parse_micro_usd(rec["amount"])
    return RevisionRow(
        provider=provider,
        account=account,
        line_id=line_id,
        revision=revision,
        observed_at=observed_at,
        observed_epoch_us=observed_epoch_us,
        billing_month=billing_month,
        service=service,
        team=team,
        category=category,
        currency=currency,
        amount_micro_usd=amount_micro_usd,
    )


class CloseLedger:
    """SQLite revision ledger with idempotent ingestion and deterministic as-of snapshots."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self.conn = sqlite3.connect(self.db_path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        self.conn.close()

    def ingest_csv(self, csv_path: str | Path) -> Dict[str, int]:
        inserted = 0
        duplicates = 0
        rows_to_insert: List[RevisionRow] = []

        with Path(csv_path).open("r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh, strict=True)
            if reader.fieldnames is None:
                raise ValidationError("CSV file has no header row.")
            if len(reader.fieldnames) != len(set(reader.fieldnames)):
                raise ValidationError("Duplicate CSV headers")
            missing_hdr = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
            if missing_hdr:
                raise ValidationError(f"CSV missing required header columns: {missing_hdr}")
            for idx, rec in enumerate(reader, start=2):
                rows_to_insert.append(parse_csv_row(rec, idx))

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows_to_insert:
                cur = self.conn.execute(
                    "INSERT INTO revision_rows ("
                    "provider, account, line_id, revision, observed_at, observed_epoch_us, "
                    "billing_month, service, team, category, currency, amount_micro_usd, row_fingerprint"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(row_fingerprint) DO NOTHING",
                    (
                        r.provider,
                        r.account,
                        r.line_id,
                        r.revision,
                        r.observed_at,
                        r.observed_epoch_us,
                        r.billing_month,
                        r.service,
                        r.team,
                        r.category,
                        r.currency,
                        r.amount_micro_usd,
                        r.fingerprint,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    duplicates += 1
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

        return {
            "rows_read": len(rows_to_insert),
            "rows_inserted": inserted,
            "duplicates_skipped": duplicates,
        }

    def snapshot(self, as_of: str, *, billing_month: Optional[str] = None) -> Dict[str, Any]:
        """Return only observations available by the inclusive UTC cutoff."""
        stamp, micros = parse_utc_z(as_of)
        if billing_month is not None and not _MONTH_RE.fullmatch(billing_month):
            raise ValidationError("Invalid billing month")
        # Ranking before the month filter prevents an old charge from reappearing
        # when a later revision moves the line into a different billing period.
        sql = """
            WITH visible AS (
                SELECT *, DENSE_RANK() OVER (
                    PARTITION BY provider, account, line_id ORDER BY revision DESC
                ) AS position
                FROM revision_rows WHERE observed_epoch_us <= ?
            )
            SELECT provider, account, line_id, revision, billing_month, service,
                   team, category, currency, amount_micro_usd, MIN(observed_epoch_us) AS first_seen
            FROM visible WHERE position = 1
            GROUP BY provider, account, line_id, revision, billing_month, service,
                     team, category, currency, amount_micro_usd
            ORDER BY provider, account, line_id, first_seen, billing_month, service,
                     team, category, amount_micro_usd
        """
        groups = {}
        for row in self.conn.execute(sql, (micros,)):
            entry = dict(row)
            identity = [entry[k] for k in ("provider", "account", "line_id")]
            entry["compound_id"] = identity
            entry["amount_usd"] = format_usd(entry["amount_micro_usd"])
            instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=entry.pop("first_seen"))
            entry["observed_at"] = instant.isoformat().replace("+00:00", "Z")
            groups.setdefault("|".join(identity), []).append(entry)

        lines, issues, teams, providers = {}, {}, {}, {}
        for key, versions in groups.items():
            if billing_month and all(e["billing_month"] != billing_month for e in versions):
                continue
            first = versions[0]
            if len(versions) > 1:
                issues[key] = {
                    "compound_id": first["compound_id"], "revision": first["revision"],
                    "reason": "conflicting_latest_revision", "variants": versions,
                }
                continue
            lines[key] = first
            for totals, field in ((teams, "team"), (providers, "provider")):
                name = first[field]
                totals[name] = totals.get(name, 0) + first["amount_micro_usd"]
        known = sum(teams.values())
        return {
            "as_of": stamp, "billing_month": billing_month,
            "has_unresolved_conflicts": bool(issues), "resolved_line_count": len(lines),
            "quarantined_line_count": len(issues), "total_micro_usd": known,
            "total_usd": format_usd(known), "by_team_micro_usd": teams,
            "by_provider_micro_usd": providers, "lines": lines, "quarantined": issues,
            "bill_micro_usd": None if issues else known,
        }

    def explain_delta(self, from_as_of: str, to_as_of: str, *, billing_month=None):
        """Read both endpoints from one database snapshot, even during concurrent imports."""
        if parse_utc_z(from_as_of)[1] > parse_utc_z(to_as_of)[1]:
            raise ValidationError("The first cutoff must not follow the second")
        self.conn.execute("BEGIN")
        try:
            start = self.snapshot(from_as_of, billing_month=billing_month)
            end = self.snapshot(to_as_of, billing_month=billing_month)
            earlier_ids = set()
            if billing_month:
                earlier_ids = {row[0] for row in self.conn.execute(
                    """SELECT DISTINCT provider || '|' || account || '|' || line_id
                       FROM revision_rows WHERE observed_epoch_us <= ?""",
                    (parse_utc_z(from_as_of)[1],)
                )}
        finally:
            self.conn.execute("ROLLBACK")  # Release the read transaction.

        changes, reasons, team_delta = [], {}, {}
        keys = set(start["lines"]) | set(end["lines"]) | set(start["quarantined"]) | set(end["quarantined"])
        for key in sorted(keys):
            old, new = start["lines"].get(key), end["lines"].get(key)
            before, after = start["quarantined"].get(key), end["quarantined"].get(key)
            if old == new and before == after:
                continue
            a = old["amount_micro_usd"] if old else 0
            b = new["amount_micro_usd"] if new else 0
            if after:
                reason = "excluded_conflict" if not before else "conflict_updated"
            elif before:
                reason = "reinstated_from_conflict" if new else "moved_out_of_billing_month"
            elif not new:
                reason = "moved_out_of_billing_month"
            elif not old:
                reason = ("moved_into_billing_month" if key in earlier_ids
                          else "late_credit" if b < 0 else "late_charge")
            elif a != b:
                reason = "amount_updated"
            elif old["team"] != new["team"]:
                reason = "team_reassignment"
            else:
                reason = "metadata_updated"

            for row, sign in ((old, -1), (new, 1)):
                if row:
                    team = row["team"]
                    team_delta[team] = team_delta.get(team, 0) + sign * row["amount_micro_usd"]
            reasons[reason] = reasons.get(reason, 0) + b - a
            changes.append({
                "compound_id": key, "reason": reason,
                "from_team": old["team"] if old else None,
                "to_team": new["team"] if new else None,
                "from_revision": (old or before or {}).get("revision"),
                "to_revision": (new or after or {}).get("revision"),
                "from_amount_micro_usd": a if old else None,
                "to_amount_micro_usd": b if new else None,
                "delta_micro_usd": None if before or after else b - a,
                "known_subtotal_delta_micro_usd": b - a,
            })

        incomplete = bool(start["quarantined"] or end["quarantined"])
        difference = end["total_micro_usd"] - start["total_micro_usd"]
        teams = set(start["by_team_micro_usd"]) | set(end["by_team_micro_usd"])
        balanced = (sum(reasons.values()) == difference == sum(team_delta.values())
                    and all(team_delta.get(k, 0) == end["by_team_micro_usd"].get(k, 0)
                            - start["by_team_micro_usd"].get(k, 0) for k in teams))
        return {
            "from_as_of": start["as_of"], "to_as_of": end["as_of"],
            "billing_month": billing_month, "has_unresolved_conflicts": incomplete,
            "from_total_micro_usd": start["total_micro_usd"],
            "to_total_micro_usd": end["total_micro_usd"],
            "known_subtotal_delta_micro_usd": difference,
            "net_delta_micro_usd": None if incomplete else difference,
            "net_delta_usd": None if incomplete else format_usd(difference),
            "reconciled": balanced and not incomplete, "subtotals_balance": balanced,
            "by_reason_micro_usd": reasons, "team_deltas_micro_usd": team_delta,
            "changes": changes,
        }
