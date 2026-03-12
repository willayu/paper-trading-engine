#!/usr/bin/env python3
# /// script
# dependencies = [
#   "yfinance",
#   "rich",
#   "pandas",
#   "platformdirs",
# ]
# ///
"""
Corporate Actions processor — detects and applies stock splits and dividends
to the paper trading ledger.

Uses Yahoo v8 chart API (events=div,splits) for data — same crumb-free,
rate-limit-resistant approach as the rest of the engine.

Design: adjustments are recorded as SPLIT_ADJ / DIVIDEND entries in trade_log,
preserving the full audit trail. Historical records are never mutated.
"""

import json
import os
import sys
import urllib.request
from datetime import datetime, timezone, date as date_type
from pathlib import Path

from rich.console import Console

console = Console()

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_LEDGER = SKILL_DIR / "ledger.json"


# ---------------------------------------------------------------------------
# Fetch corporate actions from Yahoo v8 chart API
# ---------------------------------------------------------------------------

def fetch_corp_actions(symbol: str, range_str: str = "2y") -> dict:
    """Return {"splits": [...], "dividends": [...]} from Yahoo chart events.

    Each split:    {"date": "2024-06-10", "numerator": 10, "denominator": 1, "ratio": "10:1"}
    Each dividend: {"date": "2024-12-05", "amount": 0.01}
    """
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol.upper()}"
        f"?range={range_str}&interval=1d&events=div,splits"
    )
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    }
    req = urllib.request.Request(url, headers=headers)
    resp = urllib.request.urlopen(req, timeout=15)
    data = json.loads(resp.read())
    events = data["chart"]["result"][0].get("events", {})

    splits = []
    for ts, v in sorted(events.get("splits", {}).items()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        splits.append({
            "date": dt.strftime("%Y-%m-%d"),
            "numerator": v["numerator"],
            "denominator": v["denominator"],
            "ratio": v.get("splitRatio", f"{v['numerator']}:{v['denominator']}"),
        })

    dividends = []
    for ts, v in sorted(events.get("dividends", {}).items()):
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        dividends.append({
            "date": dt.strftime("%Y-%m-%d"),
            "amount": v["amount"],
        })

    return {"splits": splits, "dividends": dividends}


# ---------------------------------------------------------------------------
# Apply adjustments to ledger
# ---------------------------------------------------------------------------

def apply_corp_actions(ledger: dict, save_fn=None, verbose: bool = True,
                       as_of_date: str | None = None) -> int:
    """Scan all held positions for new corporate actions and apply them.

    as_of_date: if set (YYYY-MM-DD), only process events up to this date
                instead of today. Used by backtest mode.

    Returns the number of adjustments applied.
    """
    positions = ledger.get("positions", {})
    if not positions:
        return 0

    last_check = ledger.get("last_corp_action_check", "1970-01-01")
    now_str = as_of_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    adjustments = 0

    for symbol in list(positions.keys()):
        pos = positions[symbol]
        try:
            actions = fetch_corp_actions(symbol)
        except Exception as e:
            if verbose:
                console.print(f"[dim]Could not fetch corp actions for {symbol}: {e}[/dim]")
            continue

        # --- Splits ---
        for sp in actions["splits"]:
            if sp["date"] <= last_check:
                continue
            if sp["date"] > now_str:
                continue

            num = sp["numerator"]
            den = sp["denominator"]
            ratio = num / den

            old_qty = pos["qty"]
            old_avg = pos["avg_cost"]

            if ratio >= 1:
                new_qty = int(old_qty * ratio)
                new_avg = round(old_avg / ratio, 4)
            else:
                new_qty = max(1, int(old_qty * ratio))
                fractional = old_qty * ratio - new_qty
                fractional_cash = round(fractional * old_avg * ratio, 2)
                if fractional_cash > 0:
                    ledger["cash"] += fractional_cash
                new_avg = round(old_avg / ratio, 4)

            pos["qty"] = new_qty
            pos["avg_cost"] = new_avg

            ledger["trade_log"].append({
                "id": f"SPLIT-{symbol}-{sp['date']}",
                "ts": f"{sp['date']}T20:00:00+00:00",
                "action": "SPLIT_ADJ",
                "symbol": symbol,
                "split_ratio": sp["ratio"],
                "old_qty": old_qty,
                "new_qty": new_qty,
                "old_avg_cost": old_avg,
                "new_avg_cost": new_avg,
            })
            adjustments += 1

            if verbose:
                console.print(
                    f"[bold yellow]SPLIT[/bold yellow] {symbol} {sp['ratio']}  "
                    f"qty: {old_qty} -> {new_qty}  "
                    f"avg: ${old_avg:,.4f} -> ${new_avg:,.4f}"
                )

        # --- Dividends (long positions only) ---
        if pos["side"] == "long":
            for div in actions["dividends"]:
                if div["date"] <= last_check:
                    continue
                if div["date"] > now_str:
                    continue

                payout = round(div["amount"] * pos["qty"], 2)
                ledger["cash"] += payout

                ledger["trade_log"].append({
                    "id": f"DIV-{symbol}-{div['date']}",
                    "ts": f"{div['date']}T20:00:00+00:00",
                    "action": "DIVIDEND",
                    "symbol": symbol,
                    "dividend_per_share": div["amount"],
                    "qty": pos["qty"],
                    "total_payout": payout,
                })
                adjustments += 1

                if verbose:
                    console.print(
                        f"[bold green]DIVIDEND[/bold green] {symbol}  "
                        f"${div['amount']}/share x {pos['qty']} = "
                        f"[green]${payout:,.2f}[/green]"
                    )

        positions[symbol] = pos

    ledger["last_corp_action_check"] = now_str

    if save_fn:
        save_fn(ledger)

    if verbose and adjustments == 0:
        console.print("[dim]No new corporate actions to apply.[/dim]")

    return adjustments


# ---------------------------------------------------------------------------
# CLI — standalone usage
# ---------------------------------------------------------------------------

def main():
    import argparse

    parser = argparse.ArgumentParser(description="Apply corporate actions to ledger")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--dry-run", action="store_true", help="Show what would change without saving")
    args = parser.parse_args()

    ledger_path = Path(args.ledger)
    if not ledger_path.exists():
        console.print("[red]No ledger found.[/red]")
        sys.exit(1)

    with open(ledger_path) as f:
        ledger = json.load(f)

    def save(data):
        with open(ledger_path, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    save_fn = None if args.dry_run else save
    n = apply_corp_actions(ledger, save_fn=save_fn, verbose=True)

    if args.dry_run and n > 0:
        console.print(f"[yellow]Dry run: {n} adjustment(s) would be applied.[/yellow]")


if __name__ == "__main__":
    main()
