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
Paper Trading Engine — execute trades against real-time Yahoo Finance prices,
with optional historical date/price injection for backtesting.

Ledger is a single JSON file storing account state:
  cash, positions (long & short), trade log, and config (slippage / commission).

Uses the sibling yf.py helpers for rate-limit–resistant price fetching.
"""

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone, date as date_type, timedelta
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

console = Console()

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_LEDGER = SKILL_DIR / "ledger.json"

# ---------------------------------------------------------------------------
# Price fetching — reuse yf.py's rate-limit bypass
# ---------------------------------------------------------------------------
sys.path.insert(0, str(SCRIPTS_DIR))
try:
    from yf import _info_from_chart, _history_fallback
except ImportError:
    _STOCK_PRO_SCRIPTS = Path(os.environ.get(
        "STOCK_PRO_SCRIPTS",
        str(SKILL_DIR.parent / "stock-market-pro" / "scripts"),
    ))
    sys.path.insert(0, str(_STOCK_PRO_SCRIPTS))
    from yf import _info_from_chart, _history_fallback


def fetch_price(symbol: str) -> float:
    """Return latest market price for *symbol* via Yahoo chart API."""
    info = _info_from_chart(symbol.upper())
    price = info.get("regularMarketPrice")
    if price is None:
        raise ValueError(f"Cannot fetch price for {symbol}")
    return float(price)


def fetch_historical_price(symbol: str, target_date: date_type) -> float:
    """Return closing price for *symbol* on or just before *target_date*.

    Calculates the exact range from target_date back to today, then fetches
    enough daily bars to cover the window (plus margin for weekends/holidays).
    """
    today = date_type.today()
    days_ago = (today - target_date).days
    range_days = max(days_ago + 10, 15)
    range_str = f"{range_days}d" if range_days <= 360 else f"{range_days // 30 + 1}mo"
    df = _history_fallback(symbol.upper(), range_str, "1d")
    if df.empty:
        raise ValueError(f"No historical data for {symbol}")
    df.index = df.index.normalize()
    target_ts = pd.Timestamp(target_date)
    candidates = df[df.index <= target_ts]
    if candidates.empty:
        raise ValueError(f"No price data for {symbol} on or before {target_date}")
    return float(candidates["Close"].iloc[-1])


def resolve_price(symbol: str, override_price: float | None = None,
                  override_date: date_type | None = None) -> tuple[float, str]:
    """Return (price, source_label). Prioritizes override_price > historical > live."""
    if override_price is not None:
        return override_price, "injected"
    if override_date is not None:
        p = fetch_historical_price(symbol, override_date)
        return p, f"historical({override_date})"
    return fetch_price(symbol), "live"


def resolve_timestamp(override_date: date_type | None = None) -> str:
    """Return ISO timestamp: use override_date (at market close 20:00 UTC) or now."""
    if override_date is not None:
        dt = datetime(override_date.year, override_date.month, override_date.day,
                      20, 0, 0, tzinfo=timezone.utc)
        return dt.isoformat()
    return datetime.now(timezone.utc).isoformat()


def validate_date(d: date_type | None):
    """Reject dates in the future."""
    if d is not None and d > date_type.today():
        console.print(f"[red]Cannot trade in the future: {d} > today ({date_type.today()})[/red]")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Ledger helpers
# ---------------------------------------------------------------------------

def _default_ledger_data(initial_cash: float = 100_000.0) -> dict:
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "initial_cash": initial_cash,
            "slippage_pct": 0.05,
            "commission_per_trade": 1.0,
            "cash_apr": 4.5,
            "short_borrow_apr": 5.0,
        },
        "cash": initial_cash,
        "positions": {},
        "trade_log": [],
        "equity_snapshots": [],
    }


def load_ledger(path: Path | str = DEFAULT_LEDGER) -> dict:
    path = Path(path)
    if not path.exists():
        data = _default_ledger_data()
        save_ledger(data, path)
        return data
    with open(path) as f:
        return json.load(f)


def save_ledger(data: dict, path: Path | str = DEFAULT_LEDGER):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Equity snapshot — records a point on the equity curve after each event
# ---------------------------------------------------------------------------

def record_equity_snapshot(ledger: dict, ts: str | None = None,
                           price_overrides: dict[str, float] | None = None):
    """Append a snapshot to ledger["equity_snapshots"].

    price_overrides: {SYMBOL: price} for backtest mode (skip live fetch).
    """
    cash = ledger["cash"]
    positions = ledger.get("positions", {})
    long_val = 0.0
    short_liability = 0.0

    for sym, pos in positions.items():
        if price_overrides and sym in price_overrides:
            p = price_overrides[sym]
        else:
            try:
                p = fetch_price(sym)
            except Exception:
                continue
        if pos["side"] == "long":
            long_val += p * pos["qty"]
        else:
            short_liability += p * pos["qty"]

    equity = round(cash + long_val - short_liability, 2)
    snap = {
        "ts": ts or datetime.now(timezone.utc).isoformat(),
        "equity": equity,
        "cash": round(cash, 2),
        "long_value": round(long_val, 2),
        "short_liability": round(short_liability, 2),
    }
    ledger.setdefault("equity_snapshots", []).append(snap)
    return snap


# ---------------------------------------------------------------------------
# Slippage & commission
# ---------------------------------------------------------------------------

def apply_slippage(price: float, side: str, slippage_pct: float) -> float:
    """Simulate slippage: buy higher, sell lower."""
    factor = 1 + slippage_pct / 100 if side == "buy" else 1 - slippage_pct / 100
    return round(price * factor, 4)


def calc_commission(cfg: dict) -> float:
    return cfg.get("commission_per_trade", 0.0)


# ---------------------------------------------------------------------------
# Trade execution
# ---------------------------------------------------------------------------

def _record_trade(ledger: dict, ts_override: str | None = None, **kwargs):
    entry = {
        "id": str(uuid.uuid4())[:8],
        "ts": ts_override or datetime.now(timezone.utc).isoformat(),
        **kwargs,
    }
    ledger["trade_log"].append(entry)
    return entry


def execute_buy(ledger: dict, symbol: str, qty: int, limit_price: float | None = None,
                override_price: float | None = None, override_date: date_type | None = None):
    symbol = symbol.upper()
    cfg = ledger["config"]
    market_price, price_src = resolve_price(symbol, override_price, override_date)
    exec_price = limit_price if limit_price else apply_slippage(market_price, "buy", cfg["slippage_pct"])

    if limit_price and market_price > limit_price:
        console.print(f"[yellow]Limit price ${limit_price:.2f} < market ${market_price:.2f}, order skipped[/yellow]")
        return None

    commission = calc_commission(cfg)
    cost = exec_price * qty + commission

    if cost > ledger["cash"]:
        console.print(f"[red]Insufficient cash: need ${cost:,.2f}, have ${ledger['cash']:,.2f}[/red]")
        return None

    ledger["cash"] -= cost

    pos = ledger["positions"].get(symbol, {"qty": 0, "avg_cost": 0.0, "side": "long"})
    if pos["side"] == "short":
        console.print(f"[red]Cannot buy long while holding short position in {symbol}. Close short first.[/red]")
        ledger["cash"] += cost
        return None

    old_qty = pos["qty"]
    old_cost = pos["avg_cost"]
    new_qty = old_qty + qty
    pos["avg_cost"] = round((old_cost * old_qty + exec_price * qty) / new_qty, 4)
    pos["qty"] = new_qty
    pos["side"] = "long"
    ledger["positions"][symbol] = pos

    ts = resolve_timestamp(override_date)
    entry = _record_trade(
        ledger, ts_override=ts, action="BUY", symbol=symbol, qty=qty,
        market_price=market_price, exec_price=exec_price,
        commission=commission, total_cost=round(cost, 2), price_source=price_src,
    )
    _print_trade_confirmation(entry, ledger["cash"])
    record_equity_snapshot(ledger, ts=ts, price_overrides={symbol: market_price})
    return entry


def execute_sell(ledger: dict, symbol: str, qty: int, limit_price: float | None = None,
                 override_price: float | None = None, override_date: date_type | None = None):
    symbol = symbol.upper()
    cfg = ledger["config"]
    market_price, price_src = resolve_price(symbol, override_price, override_date)
    exec_price = limit_price if limit_price else apply_slippage(market_price, "sell", cfg["slippage_pct"])

    if limit_price and market_price < limit_price:
        console.print(f"[yellow]Limit price ${limit_price:.2f} > market ${market_price:.2f}, order skipped[/yellow]")
        return None

    pos = ledger["positions"].get(symbol)
    if not pos or pos["side"] != "long" or pos["qty"] < qty:
        avail = pos["qty"] if pos and pos["side"] == "long" else 0
        console.print(f"[red]Cannot sell {qty} {symbol}: only {avail} shares available[/red]")
        return None

    commission = calc_commission(cfg)
    proceeds = exec_price * qty - commission
    ledger["cash"] += proceeds

    pnl = round((exec_price - pos["avg_cost"]) * qty - commission, 2)
    pos["qty"] -= qty
    if pos["qty"] == 0:
        del ledger["positions"][symbol]
    else:
        ledger["positions"][symbol] = pos

    ts = resolve_timestamp(override_date)
    entry = _record_trade(
        ledger, ts_override=ts, action="SELL", symbol=symbol, qty=qty,
        market_price=market_price, exec_price=exec_price,
        commission=commission, proceeds=round(proceeds, 2), realized_pnl=pnl,
        price_source=price_src,
    )
    _print_trade_confirmation(entry, ledger["cash"])
    record_equity_snapshot(ledger, ts=ts, price_overrides={symbol: market_price})
    return entry


def execute_short(ledger: dict, symbol: str, qty: int, limit_price: float | None = None,
                  override_price: float | None = None, override_date: date_type | None = None):
    """Open or add to a short position."""
    symbol = symbol.upper()
    cfg = ledger["config"]
    market_price, price_src = resolve_price(symbol, override_price, override_date)
    exec_price = limit_price if limit_price else apply_slippage(market_price, "sell", cfg["slippage_pct"])

    if limit_price and market_price < limit_price:
        console.print(f"[yellow]Limit price ${limit_price:.2f} > market ${market_price:.2f}, short skipped[/yellow]")
        return None

    pos = ledger["positions"].get(symbol, {"qty": 0, "avg_cost": 0.0, "side": "short"})
    if pos["side"] == "long" and pos["qty"] > 0:
        console.print(f"[red]Cannot short while holding long position in {symbol}. Sell first.[/red]")
        return None

    commission = calc_commission(cfg)
    proceeds = exec_price * qty - commission
    ledger["cash"] += proceeds

    old_qty = pos["qty"]
    old_cost = pos["avg_cost"]
    new_qty = old_qty + qty
    pos["avg_cost"] = round((old_cost * old_qty + exec_price * qty) / new_qty, 4) if new_qty else 0
    pos["qty"] = new_qty
    pos["side"] = "short"
    ledger["positions"][symbol] = pos

    ts = resolve_timestamp(override_date)
    entry = _record_trade(
        ledger, ts_override=ts, action="SHORT", symbol=symbol, qty=qty,
        market_price=market_price, exec_price=exec_price,
        commission=commission, proceeds=round(proceeds, 2), price_source=price_src,
    )
    _print_trade_confirmation(entry, ledger["cash"])
    record_equity_snapshot(ledger, ts=ts, price_overrides={symbol: market_price})
    return entry


def execute_cover(ledger: dict, symbol: str, qty: int, limit_price: float | None = None,
                  override_price: float | None = None, override_date: date_type | None = None):
    """Close (cover) a short position."""
    symbol = symbol.upper()
    cfg = ledger["config"]
    market_price, price_src = resolve_price(symbol, override_price, override_date)
    exec_price = limit_price if limit_price else apply_slippage(market_price, "buy", cfg["slippage_pct"])

    if limit_price and market_price > limit_price:
        console.print(f"[yellow]Limit price ${limit_price:.2f} < market ${market_price:.2f}, cover skipped[/yellow]")
        return None

    pos = ledger["positions"].get(symbol)
    if not pos or pos["side"] != "short" or pos["qty"] < qty:
        avail = pos["qty"] if pos and pos["side"] == "short" else 0
        console.print(f"[red]Cannot cover {qty} {symbol}: only {avail} shares shorted[/red]")
        return None

    commission = calc_commission(cfg)
    cost = exec_price * qty + commission
    ledger["cash"] -= cost

    pnl = round((pos["avg_cost"] - exec_price) * qty - commission, 2)
    pos["qty"] -= qty
    if pos["qty"] == 0:
        del ledger["positions"][symbol]
    else:
        ledger["positions"][symbol] = pos

    ts = resolve_timestamp(override_date)
    entry = _record_trade(
        ledger, ts_override=ts, action="COVER", symbol=symbol, qty=qty,
        market_price=market_price, exec_price=exec_price,
        commission=commission, total_cost=round(cost, 2), realized_pnl=pnl,
        price_source=price_src,
    )
    _print_trade_confirmation(entry, ledger["cash"])
    record_equity_snapshot(ledger, ts=ts, price_overrides={symbol: market_price})
    return entry


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _print_trade_confirmation(entry: dict, remaining_cash: float):
    action = entry["action"]
    color = {"BUY": "green", "SELL": "cyan", "SHORT": "red", "COVER": "yellow"}[action]
    pnl_str = ""
    if "realized_pnl" in entry:
        pnl = entry["realized_pnl"]
        pnl_color = "green" if pnl >= 0 else "red"
        pnl_str = f"\n  P&L: [{pnl_color}]${pnl:+,.2f}[/{pnl_color}]"

    src = entry.get("price_source", "live")
    src_tag = f"  [dim]({src})[/dim]" if src != "live" else ""

    content = (
        f"[{color}]{action}[/{color}] {entry['qty']} x {entry['symbol']}{src_tag}\n"
        f"  Market: ${entry['market_price']:,.2f}  →  Exec: ${entry['exec_price']:,.2f}\n"
        f"  Commission: ${entry['commission']:.2f}{pnl_str}\n"
        f"  Cash remaining: [bold]${remaining_cash:,.2f}[/bold]"
    )
    title = f"Trade #{entry['id']}"
    if src != "live":
        title += f"  [{entry['ts'][:10]}]"
    console.print(Panel(content, title=title, border_style=color))


# ---------------------------------------------------------------------------
# Account config
# ---------------------------------------------------------------------------

def cmd_config(ledger: dict, args):
    cfg = ledger["config"]
    changed = False
    if args.slippage is not None:
        cfg["slippage_pct"] = args.slippage
        changed = True
    if args.commission is not None:
        cfg["commission_per_trade"] = args.commission
        changed = True
    if args.initial_cash is not None:
        cfg["initial_cash"] = args.initial_cash
        changed = True
    if getattr(args, "cash_apr", None) is not None:
        cfg["cash_apr"] = args.cash_apr
        changed = True
    if getattr(args, "short_borrow_apr", None) is not None:
        cfg["short_borrow_apr"] = args.short_borrow_apr
        changed = True

    table = Table(title="Account Config")
    table.add_column("Parameter", style="cyan")
    table.add_column("Value", style="magenta")
    table.add_row("Initial Cash", f"${cfg['initial_cash']:,.2f}")
    table.add_row("Slippage", f"{cfg['slippage_pct']:.2f}%")
    table.add_row("Commission / Trade", f"${cfg['commission_per_trade']:.2f}")
    table.add_row("Cash APR", f"{cfg.get('cash_apr', 0):.2f}%")
    table.add_row("Short Borrow APR", f"{cfg.get('short_borrow_apr', 0):.2f}%")
    console.print(table)
    if changed:
        console.print("[green]Config updated.[/green]")
    return changed


def cmd_reset(ledger: dict, args):
    initial = args.cash if args.cash else ledger["config"]["initial_cash"]
    new = _default_ledger_data(initial)
    default_cfg = new["config"]
    old_cfg = ledger.get("config", {})
    merged_cfg = {**default_cfg, **old_cfg}
    merged_cfg["initial_cash"] = initial
    new["config"] = merged_cfg
    new["cash"] = initial
    ledger.clear()
    ledger.update(new)
    console.print(f"[bold green]Ledger reset. Cash: ${initial:,.2f}[/bold green]")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _add_time_travel_args(p):
    """Add --date and --price to a subcommand parser."""
    p.add_argument("--date", type=str, default=None,
                   help="Historical date YYYY-MM-DD (backtest mode)")
    p.add_argument("--price", type=float, default=None,
                   help="Override price (skip Yahoo fetch entirely)")


def _parse_date(date_str: str | None) -> date_type | None:
    if date_str is None:
        return None
    return date_type.fromisoformat(date_str)


def cmd_backtest(ledger: dict, args):
    """Execute trades from a CSV file with automatic daily accrue + corp_actions.

    CSV format: date,action,symbol,qty[,price]
    - date: YYYY-MM-DD
    - action: buy / sell / short / cover
    - symbol: ticker
    - qty: integer
    - price: optional override (if omitted, fetches historical close)

    Rows are sorted by date. On each new day, the engine first:
      1) Accrues interest for all days since last accrual
      2) Applies corporate actions up to that date
    Then executes the day's trades.
    """
    import csv
    from itertools import groupby
    from accrue import accrue_range
    from corp_actions import apply_corp_actions

    csv_path = Path(args.file)
    if not csv_path.exists():
        console.print(f"[red]File not found: {csv_path}[/red]")
        return

    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    if not rows:
        console.print("[yellow]CSV is empty.[/yellow]")
        return

    for r in rows:
        r["_date"] = date_type.fromisoformat(r["date"])
    rows.sort(key=lambda r: r["_date"])

    validate_date(rows[-1]["_date"])

    dispatch = {
        "buy": execute_buy,
        "sell": execute_sell,
        "short": execute_short,
        "cover": execute_cover,
    }

    total_trades = 0
    total_skipped = 0
    prev_date: date_type | None = None
    verbose_accrue = not args.quiet

    for trade_date, day_rows in groupby(rows, key=lambda r: r["_date"]):
        day_rows = list(day_rows)

        # --- Day boundary: accrue + corp_actions ---
        if prev_date is not None:
            accrue_start = prev_date + timedelta(days=1)
        else:
            accrue_start = trade_date

        if accrue_start <= trade_date:
            n_accrued = accrue_range(ledger, accrue_start, trade_date,
                                     verbose=verbose_accrue)
            if n_accrued and verbose_accrue:
                console.print(f"[dim]  Accrued {n_accrued} day(s) up to {trade_date}[/dim]")

        if ledger.get("positions"):
            n_adj = apply_corp_actions(
                ledger, verbose=verbose_accrue,
                as_of_date=trade_date.isoformat(),
            )
            if n_adj and verbose_accrue:
                console.print(f"[dim]  {n_adj} corp action(s) applied for {trade_date}[/dim]")

        # --- Execute day's trades ---
        for r in day_rows:
            action = r["action"].strip().lower()
            fn = dispatch.get(action)
            if fn is None:
                console.print(f"[yellow]Unknown action '{action}' on {r['date']}, skipping[/yellow]")
                total_skipped += 1
                continue

            symbol = r["symbol"].strip().upper()
            qty = int(r["qty"])
            price_str = r.get("price", "").strip()
            override_price = float(price_str) if price_str else None

            result = fn(ledger, symbol, qty,
                        limit_price=None,
                        override_price=override_price,
                        override_date=trade_date)
            if result is not None:
                total_trades += 1
            else:
                total_skipped += 1

        prev_date = trade_date

    # Summary
    console.print(Panel(
        f"Executed: [bold]{total_trades}[/bold] trades\n"
        f"Skipped:  {total_skipped}\n"
        f"Date range: {rows[0]['date']} → {rows[-1]['date']}\n"
        f"Cash: [bold]${ledger['cash']:,.2f}[/bold]  |  "
        f"Positions: {len(ledger.get('positions', {}))}  |  "
        f"Snapshots: {len(ledger.get('equity_snapshots', []))}",
        title="Backtest Complete",
        border_style="bright_green",
    ))


def main():
    parser = argparse.ArgumentParser(description="Paper Trading Engine")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER), help="Path to ledger JSON")
    sub = parser.add_subparsers(dest="cmd")

    # buy
    p_buy = sub.add_parser("buy", help="Buy shares (long)")
    p_buy.add_argument("symbol")
    p_buy.add_argument("qty", type=int)
    p_buy.add_argument("--limit", type=float, default=None, help="Limit price")
    _add_time_travel_args(p_buy)

    # sell
    p_sell = sub.add_parser("sell", help="Sell shares (close long)")
    p_sell.add_argument("symbol")
    p_sell.add_argument("qty", type=int)
    p_sell.add_argument("--limit", type=float, default=None, help="Limit price")
    _add_time_travel_args(p_sell)

    # short
    p_short = sub.add_parser("short", help="Short sell")
    p_short.add_argument("symbol")
    p_short.add_argument("qty", type=int)
    p_short.add_argument("--limit", type=float, default=None, help="Limit price")
    _add_time_travel_args(p_short)

    # cover
    p_cover = sub.add_parser("cover", help="Cover short position")
    p_cover.add_argument("symbol")
    p_cover.add_argument("qty", type=int)
    p_cover.add_argument("--limit", type=float, default=None, help="Limit price")
    _add_time_travel_args(p_cover)

    # backtest
    p_bt = sub.add_parser("backtest", help="Batch replay trades from CSV")
    p_bt.add_argument("file", help="CSV file: date,action,symbol,qty[,price]")
    p_bt.add_argument("--quiet", "-q", action="store_true",
                      help="Suppress daily accrue/corp_actions output")

    # config
    p_cfg = sub.add_parser("config", help="View/edit account config")
    p_cfg.add_argument("--slippage", type=float, default=None, help="Slippage %%")
    p_cfg.add_argument("--commission", type=float, default=None, help="Commission per trade ($)")
    p_cfg.add_argument("--initial-cash", type=float, default=None)
    p_cfg.add_argument("--cash-apr", type=float, default=None, help="Cash interest APR %%")
    p_cfg.add_argument("--short-borrow-apr", type=float, default=None, help="Short borrow APR %%")

    # reset
    p_reset = sub.add_parser("reset", help="Reset ledger to initial state")
    p_reset.add_argument("--cash", type=float, default=None, help="New initial cash")

    # log (last N trades)
    p_log = sub.add_parser("log", help="Show recent trade log")
    p_log.add_argument("-n", type=int, default=20, help="Number of recent trades")

    args = parser.parse_args()
    ledger = load_ledger(args.ledger)

    override_date = _parse_date(getattr(args, "date", None))
    override_price = getattr(args, "price", None)
    validate_date(override_date)

    if args.cmd == "buy":
        execute_buy(ledger, args.symbol, args.qty, args.limit, override_price, override_date)
    elif args.cmd == "sell":
        execute_sell(ledger, args.symbol, args.qty, args.limit, override_price, override_date)
    elif args.cmd == "short":
        execute_short(ledger, args.symbol, args.qty, args.limit, override_price, override_date)
    elif args.cmd == "cover":
        execute_cover(ledger, args.symbol, args.qty, args.limit, override_price, override_date)
    elif args.cmd == "backtest":
        cmd_backtest(ledger, args)
    elif args.cmd == "config":
        cmd_config(ledger, args)
    elif args.cmd == "reset":
        cmd_reset(ledger, args)
    elif args.cmd == "log":
        show_trade_log(ledger, args.n)
    else:
        parser.print_help()
        return

    save_ledger(ledger, args.ledger)


def show_trade_log(ledger: dict, n: int = 20):
    log = ledger.get("trade_log", [])
    if not log:
        console.print("[dim]No trades yet.[/dim]")
        return
    recent = log[-n:]
    table = Table(title=f"Trade Log (last {len(recent)})")
    table.add_column("#", style="dim")
    table.add_column("Time", style="dim")
    table.add_column("Action", style="bold")
    table.add_column("Symbol", style="cyan")
    table.add_column("Detail", justify="right")
    table.add_column("Exec $", justify="right", style="magenta")
    table.add_column("P&L", justify="right")
    for t in recent:
        ts_short = t["ts"][:19].replace("T", " ")
        action = t["action"]

        if action == "SPLIT_ADJ":
            table.add_row(
                t["id"], ts_short, "[yellow]SPLIT[/yellow]", t["symbol"],
                f"{t['old_qty']}→{t['new_qty']}", t.get("split_ratio", ""), "",
            )
        elif action == "DIVIDEND":
            payout = t.get("total_payout", 0)
            table.add_row(
                t["id"], ts_short, "[green]DIV[/green]", t["symbol"],
                str(t.get("qty", "")),
                f"${t.get('dividend_per_share', 0):.3f}/sh",
                f"[green]+{payout:,.2f}[/green]",
            )
        elif action == "INTEREST":
            net = t.get("net", 0)
            net_color = "green" if net >= 0 else "red"
            detail = ""
            if t.get("cash_interest", 0) > 0:
                detail += f"+${t['cash_interest']:.2f}"
            if t.get("borrow_fee", 0) > 0:
                detail += f" -${t['borrow_fee']:.2f}"
            table.add_row(
                t["id"], ts_short, "[blue]INT[/blue]", "",
                detail.strip(), "",
                f"[{net_color}]{net:+,.2f}[/{net_color}]",
            )
        else:
            pnl = t.get("realized_pnl")
            pnl_str = ""
            if pnl is not None:
                color = "green" if pnl >= 0 else "red"
                pnl_str = f"[{color}]{pnl:+,.2f}[/{color}]"
            table.add_row(
                t["id"], ts_short, action, t["symbol"],
                str(t.get("qty", "")), f"{t.get('exec_price', 0):,.2f}", pnl_str,
            )
    console.print(table)


if __name__ == "__main__":
    main()
