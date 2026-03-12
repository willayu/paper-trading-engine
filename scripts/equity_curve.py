#!/usr/bin/env python3
# /// script
# dependencies = [
#   "rich",
#   "pandas",
#   "matplotlib",
# ]
# ///
"""
Equity curve analysis — computes performance metrics and generates charts
from the equity_snapshots recorded in the ledger.

Metrics: total return, max drawdown, Sharpe ratio, Sortino ratio, win rate.
Chart: equity line + drawdown shading, saved as PNG.
"""

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

console = Console()

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_LEDGER = SKILL_DIR / "ledger.json"
RISK_FREE_RATE = 0.045


def load_snapshots(ledger: dict) -> pd.DataFrame:
    snaps = ledger.get("equity_snapshots", [])
    if not snaps:
        return pd.DataFrame()
    df = pd.DataFrame(snaps)
    df["ts"] = pd.to_datetime(df["ts"])
    df = df.sort_values("ts").reset_index(drop=True)
    df = df.drop_duplicates(subset=["ts"], keep="last")
    return df


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def calc_metrics(df: pd.DataFrame, initial_capital: float) -> dict:
    if df.empty or len(df) < 2:
        return {}

    equity = df["equity"]
    first = equity.iloc[0]
    last = equity.iloc[-1]

    total_return = (last - initial_capital) / initial_capital
    peak = equity.cummax()
    drawdown = (equity - peak) / peak
    max_dd = drawdown.min()

    days = (df["ts"].iloc[-1] - df["ts"].iloc[0]).days or 1
    ann_factor = 365 / days
    ann_return = (1 + total_return) ** ann_factor - 1

    returns = equity.pct_change().dropna()
    if len(returns) < 2:
        return {
            "total_return": total_return,
            "max_drawdown": max_dd,
            "ann_return": ann_return,
        }

    daily_rf = (1 + RISK_FREE_RATE) ** (1 / 252) - 1
    excess = returns - daily_rf

    sharpe = (excess.mean() / excess.std() * math.sqrt(252)) if excess.std() > 0 else 0

    downside = excess[excess < 0]
    downside_std = downside.std() if len(downside) > 1 else 0
    sortino = (excess.mean() / downside_std * math.sqrt(252)) if downside_std > 0 else 0

    return {
        "total_return": total_return,
        "ann_return": ann_return,
        "max_drawdown": max_dd,
        "sharpe": sharpe,
        "sortino": sortino,
        "snapshots": len(df),
        "days": days,
        "peak_equity": peak.max(),
        "final_equity": last,
    }


def print_metrics(metrics: dict, initial: float):
    if not metrics:
        console.print("[yellow]Not enough snapshots for metrics.[/yellow]")
        return

    table = Table(title="Equity Curve Metrics")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="magenta")

    table.add_row("Initial Capital", f"${initial:,.2f}")
    table.add_row("Final Equity", f"${metrics.get('final_equity', 0):,.2f}")

    tr = metrics.get("total_return", 0)
    tr_color = "green" if tr >= 0 else "red"
    table.add_row("Total Return", f"[{tr_color}]{tr:+.2%}[/{tr_color}]")

    ar = metrics.get("ann_return", 0)
    ar_color = "green" if ar >= 0 else "red"
    table.add_row("Annualized Return", f"[{ar_color}]{ar:+.2%}[/{ar_color}]")

    dd = metrics.get("max_drawdown", 0)
    table.add_row("Max Drawdown", f"[red]{dd:.2%}[/red]")
    table.add_row("Peak Equity", f"${metrics.get('peak_equity', 0):,.2f}")

    table.add_row("Sharpe Ratio", f"{metrics.get('sharpe', 0):.2f}")
    table.add_row("Sortino Ratio", f"{metrics.get('sortino', 0):.2f}")
    table.add_row("Period", f"{metrics.get('days', 0)} days ({metrics.get('snapshots', 0)} snapshots)")

    console.print(table)


# ---------------------------------------------------------------------------
# Chart
# ---------------------------------------------------------------------------

def save_chart(df: pd.DataFrame, initial: float, path: str) -> str:
    if df.empty or len(df) < 2:
        console.print("[yellow]Not enough data for chart.[/yellow]")
        return ""

    equity = df["equity"]
    ts = df["ts"]
    peak = equity.cummax()
    drawdown_pct = (equity - peak) / peak * 100

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), height_ratios=[3, 1],
                                    sharex=True, gridspec_kw={"hspace": 0.08})

    ax1.plot(ts, equity, color="#2196F3", linewidth=1.5, label="Equity")
    ax1.axhline(initial, color="gray", linestyle="--", linewidth=0.8, alpha=0.6, label="Initial")
    ax1.fill_between(ts, equity, initial, where=(equity >= initial),
                     color="#4CAF50", alpha=0.15)
    ax1.fill_between(ts, equity, initial, where=(equity < initial),
                     color="#F44336", alpha=0.15)
    ax1.set_ylabel("Equity ($)")
    ax1.legend(loc="upper left", fontsize=9)
    ax1.set_title("Equity Curve")
    ax1.grid(True, alpha=0.3)

    ax2.fill_between(ts, drawdown_pct, 0, color="#F44336", alpha=0.4)
    ax2.plot(ts, drawdown_pct, color="#F44336", linewidth=0.8)
    ax2.set_ylabel("Drawdown (%)")
    ax2.set_xlabel("Date")
    ax2.grid(True, alpha=0.3)

    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d"))
    fig.autofmt_xdate(rotation=30)

    plt.tight_layout()
    plt.savefig(path, dpi=150, bbox_inches="tight")
    plt.close()
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Equity curve analysis & charting")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--chart", type=str, default="/tmp/equity_curve.png",
                        help="Output path for chart PNG")
    parser.add_argument("--no-chart", action="store_true", help="Skip chart generation")
    args = parser.parse_args()

    ledger_path = Path(args.ledger)
    if not ledger_path.exists():
        console.print("[red]No ledger found.[/red]")
        sys.exit(1)

    with open(ledger_path) as f:
        ledger = json.load(f)

    df = load_snapshots(ledger)
    if df.empty:
        console.print("[yellow]No equity snapshots found. Execute some trades first.[/yellow]")
        sys.exit(0)

    initial = ledger.get("config", {}).get("initial_cash", 100000)
    metrics = calc_metrics(df, initial)
    print_metrics(metrics, initial)

    if not args.no_chart:
        chart_path = save_chart(df, initial, args.chart)
        if chart_path:
            print(f"CHART_PATH:{chart_path}")


if __name__ == "__main__":
    main()
