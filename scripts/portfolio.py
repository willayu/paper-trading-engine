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
Portfolio viewer — shows positions, P&L, and account summary with live prices.
Automatically applies pending corporate actions (splits/dividends) before display.
Reads the ledger created by trade.py.
"""

import argparse
import json
import sys
import os
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.panel import Panel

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

from corp_actions import apply_corp_actions


def fetch_price(symbol: str) -> float | None:
    try:
        info = _info_from_chart(symbol.upper())
        return float(info["regularMarketPrice"])
    except Exception:
        return None


def load_ledger(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def save_ledger(data: dict, path: str):
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Portfolio summary
# ---------------------------------------------------------------------------

def show_portfolio(ledger: dict, verbose: bool = False):
    positions = ledger.get("positions", {})
    cash = ledger["cash"]
    cfg = ledger["config"]

    if not positions:
        console.print(Panel(
            f"No open positions.\nCash: [bold]${cash:,.2f}[/bold]",
            title="Portfolio", border_style="blue",
        ))
        return

    table = Table(title="Open Positions")
    table.add_column("Symbol", style="cyan bold")
    table.add_column("Side", style="dim")
    table.add_column("Qty", justify="right")
    table.add_column("Avg Cost", justify="right", style="magenta")
    table.add_column("Current $", justify="right")
    table.add_column("Mkt Value", justify="right")
    table.add_column("Unrealized P&L", justify="right")
    table.add_column("P&L %", justify="right")

    total_mkt_value = 0.0
    total_unrealized = 0.0

    for sym, pos in sorted(positions.items()):
        qty = pos["qty"]
        avg = pos["avg_cost"]
        side = pos["side"]
        current = fetch_price(sym)

        if current is None:
            table.add_row(sym, side, str(qty), f"{avg:,.2f}", "ERR", "-", "-", "-")
            continue

        if side == "long":
            mkt_value = current * qty
            unrealized = (current - avg) * qty
        else:
            mkt_value = current * qty
            unrealized = (avg - current) * qty

        total_mkt_value += mkt_value
        total_unrealized += unrealized

        pnl_pct = (unrealized / (avg * qty)) * 100 if avg * qty else 0
        pnl_color = "green" if unrealized >= 0 else "red"

        table.add_row(
            sym, side.upper(), str(qty),
            f"{avg:,.2f}", f"{current:,.2f}", f"${mkt_value:,.2f}",
            f"[{pnl_color}]${unrealized:+,.2f}[/{pnl_color}]",
            f"[{pnl_color}]{pnl_pct:+.2f}%[/{pnl_color}]",
        )

    console.print(table)

    # Account summary
    total_equity = cash + total_mkt_value + total_unrealized if any(
        p["side"] == "short" for p in positions.values()
    ) else cash + total_mkt_value
    # For shorts: equity = cash - short_mkt_value + unrealized from shorts
    # Simplified: just use cash + long_value - short_liability
    long_val = sum(
        fetch_price(s) * p["qty"] for s, p in positions.items()
        if p["side"] == "long" and fetch_price(s) is not None
    )
    short_liability = sum(
        fetch_price(s) * p["qty"] for s, p in positions.items()
        if p["side"] == "short" and fetch_price(s) is not None
    )
    total_equity = cash + long_val - short_liability

    initial = cfg["initial_cash"]
    total_return = total_equity - initial
    total_return_pct = (total_return / initial) * 100

    ret_color = "green" if total_return >= 0 else "red"
    summary = (
        f"[bold cyan]Cash:[/bold cyan]           ${cash:,.2f}\n"
        f"[bold cyan]Long Value:[/bold cyan]      ${long_val:,.2f}\n"
        f"[bold cyan]Short Liability:[/bold cyan] ${short_liability:,.2f}\n"
        f"[bold cyan]Total Equity:[/bold cyan]    [bold]${total_equity:,.2f}[/bold]\n"
        f"[bold cyan]Initial Capital:[/bold cyan] ${initial:,.2f}\n"
        f"[bold cyan]Total Return:[/bold cyan]    [{ret_color}]${total_return:+,.2f} ({total_return_pct:+.2f}%)[/{ret_color}]"
    )
    console.print(Panel(summary, title="Account Summary", border_style="bright_blue"))

    if verbose:
        _show_realized_pnl(ledger)


def _show_realized_pnl(ledger: dict):
    log = ledger.get("trade_log", [])
    realized_trades = [t for t in log if "realized_pnl" in t]
    if not realized_trades:
        return

    total_realized = sum(t["realized_pnl"] for t in realized_trades)
    wins = [t for t in realized_trades if t["realized_pnl"] > 0]
    losses = [t for t in realized_trades if t["realized_pnl"] < 0]

    table = Table(title="Realized P&L Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="magenta")
    table.add_row("Total Realized P&L", f"${total_realized:+,.2f}")
    table.add_row("Winning Trades", str(len(wins)))
    table.add_row("Losing Trades", str(len(losses)))
    if wins:
        table.add_row("Avg Win", f"${sum(t['realized_pnl'] for t in wins) / len(wins):,.2f}")
    if losses:
        table.add_row("Avg Loss", f"${sum(t['realized_pnl'] for t in losses) / len(losses):,.2f}")
    if wins or losses:
        total = len(wins) + len(losses)
        table.add_row("Win Rate", f"{len(wins)/total*100:.1f}%")
    console.print(table)


# ---------------------------------------------------------------------------
# Performance report — text-based, Telegram-friendly
# ---------------------------------------------------------------------------

def show_performance(ledger: dict):
    """Print a compact performance report suitable for messaging."""
    cfg = ledger["config"]
    cash = ledger["cash"]
    positions = ledger.get("positions", {})
    log = ledger.get("trade_log", [])
    initial = cfg["initial_cash"]

    long_val = 0.0
    short_liability = 0.0
    for sym, pos in positions.items():
        p = fetch_price(sym)
        if p is None:
            continue
        if pos["side"] == "long":
            long_val += p * pos["qty"]
        else:
            short_liability += p * pos["qty"]

    equity = cash + long_val - short_liability
    total_return = equity - initial
    pct = (total_return / initial) * 100
    ret_color = "green" if total_return >= 0 else "red"

    realized_trades = [t for t in log if "realized_pnl" in t]
    total_realized = sum(t["realized_pnl"] for t in realized_trades)
    total_commissions = sum(t.get("commission", 0) for t in log)

    lines = [
        f"Equity: ${equity:,.2f}  ({pct:+.2f}%)",
        f"Cash: ${cash:,.2f}  |  Positions: {len(positions)}",
        f"Trades: {len(log)}  |  Realized P&L: ${total_realized:+,.2f}",
        f"Commissions paid: ${total_commissions:,.2f}",
    ]
    console.print(Panel("\n".join(lines), title="Performance", border_style="bright_blue"))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Paper Trading — Portfolio Viewer")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--no-adjust", action="store_true",
                        help="Skip automatic corporate actions adjustment")
    sub = parser.add_subparsers(dest="cmd")

    p_show = sub.add_parser("show", help="Show open positions + account")
    p_show.add_argument("-v", "--verbose", action="store_true", help="Include realized P&L breakdown")

    sub.add_parser("perf", help="Compact performance summary")

    sub.add_parser("adjust", help="Run corporate actions check only (splits/dividends)")

    args = parser.parse_args()
    ledger_path = args.ledger
    if not Path(ledger_path).exists():
        console.print("[red]No ledger found. Run a trade first or use 'trade.py reset'.[/red]")
        sys.exit(1)

    ledger = load_ledger(ledger_path)
    saver = lambda data: save_ledger(data, ledger_path)

    if not getattr(args, "no_adjust", False) and ledger.get("positions"):
        apply_corp_actions(ledger, save_fn=saver, verbose=True)

    if args.cmd == "adjust":
        pass
    elif args.cmd == "perf":
        show_performance(ledger)
    else:
        show_portfolio(ledger, verbose=getattr(args, "verbose", False))


if __name__ == "__main__":
    main()
