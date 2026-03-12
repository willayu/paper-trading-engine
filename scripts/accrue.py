#!/usr/bin/env python3
# /// script
# dependencies = [
#   "yfinance",
#   "rich",
#   "platformdirs",
# ]
# ///
"""
Daily interest accrual — credits cash interest and debits short borrow fees.

Designed to be run once per day (e.g. via cron). Safe to run multiple times
on the same day; uses last_accrue_date to prevent double-counting.

Formulas (simple interest, daily compounding):
  cash_interest  = cash_balance × (cash_apr / 100) / 365
  borrow_fee     = short_market_value × (short_borrow_apr / 100) / 365
"""

import argparse
import json
import os
import sys
from datetime import date as date_type, datetime, timezone
from pathlib import Path

from rich.console import Console

console = Console()

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_LEDGER = SKILL_DIR / "ledger.json"

sys.path.insert(0, str(SCRIPTS_DIR))
try:
    from yf import _info_from_chart
except ImportError:
    _STOCK_PRO_SCRIPTS = Path(os.environ.get(
        "STOCK_PRO_SCRIPTS",
        str(SKILL_DIR.parent / "stock-market-pro" / "scripts"),
    ))
    sys.path.insert(0, str(_STOCK_PRO_SCRIPTS))
    from yf import _info_from_chart


def fetch_price(symbol: str) -> float | None:
    try:
        info = _info_from_chart(symbol.upper())
        return float(info["regularMarketPrice"])
    except Exception:
        return None


def _record_snapshot(ledger: dict, ts: str, short_mkt_value: float = 0.0):
    """Lightweight snapshot using available data (avoids extra API calls)."""
    cash = ledger["cash"]
    positions = ledger.get("positions", {})
    long_val = 0.0
    for sym, pos in positions.items():
        if pos["side"] == "long":
            p = fetch_price(sym)
            if p is not None:
                long_val += p * pos["qty"]
    equity = round(cash + long_val - short_mkt_value, 2)
    snap = {
        "ts": ts,
        "equity": equity,
        "cash": round(cash, 2),
        "long_value": round(long_val, 2),
        "short_liability": round(short_mkt_value, 2),
    }
    ledger.setdefault("equity_snapshots", []).append(snap)


def accrue_interest(ledger: dict, target_date: date_type | None = None,
                    verbose: bool = True) -> dict | None:
    """Apply one day of interest/borrow fees. Returns the accrual entry or None."""
    today = target_date or date_type.today()
    today_str = today.isoformat()

    last = ledger.get("last_accrue_date")
    if last and last >= today_str:
        if verbose:
            console.print(f"[dim]Already accrued for {today_str}, skipping.[/dim]")
        return None

    cfg = ledger.get("config", {})
    cash_apr = cfg.get("cash_apr", 0.0)
    borrow_apr = cfg.get("short_borrow_apr", 0.0)

    cash = ledger["cash"]
    positions = ledger.get("positions", {})

    cash_interest = round(cash * (cash_apr / 100) / 365, 4) if cash > 0 else 0.0

    short_mkt_value = 0.0
    for sym, pos in positions.items():
        if pos["side"] == "short":
            p = fetch_price(sym)
            if p is not None:
                short_mkt_value += p * pos["qty"]

    borrow_fee = round(short_mkt_value * (borrow_apr / 100) / 365, 4)

    net = round(cash_interest - borrow_fee, 2)
    ledger["cash"] = round(ledger["cash"] + net, 2)
    ledger["last_accrue_date"] = today_str

    ts_str = f"{today_str}T20:00:00+00:00"

    entry = {
        "id": f"ACCRUE-{today_str}",
        "ts": ts_str,
        "action": "INTEREST",
        "cash_interest": round(cash_interest, 2),
        "borrow_fee": round(borrow_fee, 2),
        "net": net,
        "cash_balance": cash,
        "short_mkt_value": round(short_mkt_value, 2),
    }
    ledger["trade_log"].append(entry)

    # Record equity snapshot for the curve
    _record_snapshot(ledger, ts_str, short_mkt_value)

    if verbose:
        parts = []
        if cash_interest > 0:
            parts.append(f"[green]+${cash_interest:.2f}[/green] cash interest")
        if borrow_fee > 0:
            parts.append(f"[red]-${borrow_fee:.2f}[/red] borrow fee")
        net_color = "green" if net >= 0 else "red"
        summary = " | ".join(parts) if parts else "no accrual"
        console.print(
            f"[bold]ACCRUE[/bold] {today_str}  {summary}  "
            f"net: [{net_color}]${net:+.2f}[/{net_color}]"
        )

    return entry


def accrue_range(ledger: dict, start: date_type, end: date_type,
                 verbose: bool = True) -> int:
    """Accrue interest for every day in [start, end]. Returns count of days accrued."""
    from datetime import timedelta
    count = 0
    current = start
    while current <= end:
        result = accrue_interest(ledger, target_date=current, verbose=verbose)
        if result is not None:
            count += 1
        current += timedelta(days=1)
    return count


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Daily interest & borrow fee accrual")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--date", type=str, default=None,
                        help="Accrue for specific date YYYY-MM-DD (default: today)")
    parser.add_argument("--range", type=str, default=None, metavar="START:END",
                        help="Accrue for date range START:END (e.g. 2024-01-01:2024-12-31)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    ledger_path = Path(args.ledger)
    if not ledger_path.exists():
        console.print("[red]No ledger found.[/red]")
        sys.exit(1)

    with open(ledger_path) as f:
        ledger = json.load(f)

    if args.range:
        parts = args.range.split(":")
        start = date_type.fromisoformat(parts[0])
        end = date_type.fromisoformat(parts[1])
        n = accrue_range(ledger, start, end, verbose=not args.quiet)
        if not args.quiet:
            console.print(f"[bold]Accrued {n} day(s).[/bold]")
    else:
        target = date_type.fromisoformat(args.date) if args.date else None
        accrue_interest(ledger, target_date=target, verbose=not args.quiet)

    with open(ledger_path, "w") as f:
        json.dump(ledger, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
