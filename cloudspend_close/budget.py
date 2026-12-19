"""Conditional budget outcomes for a single as-of snapshot. Never settle a dispute."""

from .pipeline import ValidationError, format_usd


def exposure(snapshot, team=None):
    """Build the alternatives from exactly the rows visible at this cutoff."""
    month = snapshot["billing_month"]
    if not month:
        raise ValidationError("Budget analysis requires a billing month")
    if team is not None:
        team = team.strip().lower()
        if not team:
            raise ValidationError("Expected a team name")

    def included(row):
        return row["billing_month"] == month and (team is None or row["team"] == team)

    known = [row for row in snapshot["lines"].values() if included(row)]
    subtotal = sum(row["amount_micro_usd"] for row in known)
    lower = upper = subtotal
    lines = []
    for key, issue in snapshot["quarantined"].items():
        if not any(included(row) for row in issue["variants"]):
            continue
        options = []
        for row in issue["variants"]:
            # A move is still a possible resolution. Its contribution here is zero.
            amount = row["amount_micro_usd"]
            options.append({
                "month": row["billing_month"], "team": row["team"],
                "service": row["service"], "category": row["category"],
                "observed_at": row["observed_at"], "amount_usd": format_usd(amount),
                "in_scope": included(row), "contribution_micro_usd": amount if included(row) else 0,
            })
        values = [v["contribution_micro_usd"] for v in options]
        lo, hi = min(values), max(values)
        lower += lo
        upper += hi
        lines.append({
            "id": key, "revision": issue["revision"], "options": options,
            "low_index": values.index(lo), "high_index": values.index(hi),
            "spread_micro_usd": hi - lo,
        })

    if team and not (known or lines):
        raise ValidationError("No records for this team at the selected cutoff and month")
    lines.sort(key=lambda line: (-line["spread_micro_usd"], line["id"]))
    return {
        "as_of": snapshot["as_of"], "billing_month": month, "team": team,
        "month_bill_micro_usd": snapshot["bill_micro_usd"],
        "known_subtotal_micro_usd": subtotal, "minimum_micro_usd": lower,
        "maximum_micro_usd": upper, "disputed_lines": lines,
    }


def _sufficient(report, cap, *, over):
    # A single choice can improve a guaranteed bound by at most that line's
    # spread. The largest k spreads give the strongest guarantee for k choices.
    bound = report["minimum_micro_usd" if over else "maximum_micro_usd"]
    chosen = []
    for line in report["disputed_lines"]:
        if (bound > cap) == over:
            break
        spread = line["spread_micro_usd"]
        if not spread:
            break
        bound += spread if over else -spread
        index = line["high_index" if over else "low_index"]
        chosen.append({"id": line["id"], "option_index": index})
    if (bound > cap) != over:
        return None
    return {"count": len(chosen), "choices": chosen, "bound_micro_usd": bound}


def analyze(snapshot, cap_micro_usd, *, team=None):
    """Return one smallest sufficient set per outcome, or None if impossible."""
    if type(cap_micro_usd) is not int or cap_micro_usd < 0:
        raise ValidationError("Expected a nonnegative integer budget in micro-USD")
    report = exposure(snapshot, team)
    low, high = report["minimum_micro_usd"], report["maximum_micro_usd"]
    outcome = "within" if high <= cap_micro_usd else "over" if low > cap_micro_usd else "depends"
    return {
        **report, "cap_micro_usd": cap_micro_usd, "outcome": outcome,
        "minimum_usd": format_usd(low), "maximum_usd": format_usd(high),
        "sufficient_for_over": _sufficient(report, cap_micro_usd, over=True),
        "sufficient_for_within": _sufficient(report, cap_micro_usd, over=False),
    }
