---
name: paper-trading-engine
description: >-
  Virtual paper trading engine with position management: buy, sell, short, cover
  using real-time Yahoo Finance prices. JSON-based ledger with slippage and
  commission simulation. Use when the user wants to paper trade, simulate trades,
  manage a virtual portfolio, or check paper trading P&L.
---

# Paper Trading Engine

本地 JSON 账本驱动的虚拟撮合系统。基于 Yahoo Finance 实时报价执行买入、卖出、做空、平仓，支持滑点和手续费模拟。

> **前置依赖**: 本 skill 复用 `stock-market-pro` 的 `yf.py` 获取报价（rate-limit bypass）。
> 两个 skill 需在同一 `skills/` 目录下。

---

## 核心脚本

| 脚本 | 用途 |
|------|------|
| `scripts/trade.py` | 交易执行（buy/sell/short/cover）+ 配置 + 重置 |
| `scripts/portfolio.py` | 持仓查看 + 账户总览 + 绩效报告 |

账本文件: `ledger.json`（自动创建，初始资金 $100,000）

---

## 快速上手

### 1) 买入

```bash
python3 scripts/trade.py buy TSLA 10
python3 scripts/trade.py buy NVDA 5 --limit 120.00
```

### 2) 卖出（平多仓）

```bash
python3 scripts/trade.py sell TSLA 10
```

### 3) 做空

```bash
python3 scripts/trade.py short AAPL 20
```

### 4) 平空仓

```bash
python3 scripts/trade.py cover AAPL 20
```

### 5) 查看持仓

```bash
python3 scripts/portfolio.py show
python3 scripts/portfolio.py show -v    # 含已实现P&L统计
```

### 6) 绩效概览

```bash
python3 scripts/portfolio.py perf
```

### 7) 交易记录

```bash
python3 scripts/trade.py log
python3 scripts/trade.py log -n 50
```

---

## 市场仿真参数

查看当前配置:

```bash
python3 scripts/trade.py config
```

调整滑点和手续费:

```bash
# 滑点 0.1%，手续费 $2/笔
python3 scripts/trade.py config --slippage 0.1 --commission 2.0
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `slippage_pct` | 0.05% | 买入价上浮、卖出价下浮 |
| `commission_per_trade` | $1.00 | 每笔交易固定手续费 |
| `initial_cash` | $100,000 | 初始虚拟资金 |

### 重置账户

```bash
python3 scripts/trade.py reset
python3 scripts/trade.py reset --cash 50000
```

---

## 撮合逻辑

1. **实时报价**: 通过 Yahoo v8 chart API 获取最新价（无 crumb，抗限流）
2. **滑点模拟**: 买入 → `price * (1 + slippage%)`，卖出 → `price * (1 - slippage%)`
3. **手续费**: 每笔交易扣除固定费用
4. **限价单**: `--limit` 参数，不满足条件时自动跳过
5. **冲突保护**: 持有多仓时不可做空，持有空仓时不可买多

---

## Agent 工作流

当用户要求执行交易时:

1. 确认操作（买/卖/做空/平仓）、标的、数量
2. 执行 `trade.py` 对应子命令
3. 输出成交确认（含执行价、滑点、手续费）
4. 如需要，用 `portfolio.py show` 展示最新持仓

当用户要求查看账户时:

1. `portfolio.py show -v` 获取完整持仓 + 已实现 P&L
2. `portfolio.py perf` 获取精简绩效摘要

## 更多细节

- 账本 JSON 结构和字段说明，见 [reference.md](reference.md)
