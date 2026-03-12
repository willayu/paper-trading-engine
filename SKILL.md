---
name: paper-trading-engine
description: >-
  Virtual paper trading engine with position management: buy, sell, short, cover
  using real-time or historical Yahoo Finance prices. JSON-based ledger with
  slippage and commission simulation. Supports backtesting via --date/--price
  injection. Automatic stock split and dividend adjustment. Use when the user
  wants to paper trade, simulate trades, backtest strategies, manage a virtual
  portfolio, or check paper trading P&L.
---

# Paper Trading Engine

本地 JSON 账本驱动的虚拟撮合系统。基于 Yahoo Finance 实时/历史报价执行买入、卖出、做空、平仓，支持滑点和手续费模拟，支持时间漫游回测，自动处理拆股与分红。

> **前置依赖**: 本 skill 复用 `stock-market-pro` 的 `yf.py` 获取报价（rate-limit bypass）。
> 两个 skill 需在同一 `skills/` 目录下。

---

## 核心脚本

| 脚本 | 用途 |
|------|------|
| `scripts/trade.py` | 交易执行（buy/sell/short/cover）+ 配置 + 重置 |
| `scripts/portfolio.py` | 持仓查看 + 账户总览 + 绩效报告 + 自动校正 |
| `scripts/corp_actions.py` | 拆股/分红检测与调整（可独立运行） |
| `scripts/accrue.py` | 每日利息累积 + 融券费扣除 |
| `scripts/equity_curve.py` | 净值曲线分析 + 图表（drawdown/Sharpe/Sortino） |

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
| `cash_apr` | 4.50% | 闲余现金年化利率 |
| `short_borrow_apr` | 5.00% | 空仓融券年化费率 |

### 重置账户

```bash
python3 scripts/trade.py reset
python3 scripts/trade.py reset --cash 50000
```

---

## 时间漫游（回测模式）

所有交易子命令（buy/sell/short/cover）均支持 `--date` 和 `--price` 参数，可脱离实时行情执行历史回测。

### 三种定价模式

| 模式 | 参数 | 价格来源 |
|------|------|----------|
| 实时 | （无） | Yahoo Finance 当前报价 |
| 历史 | `--date 2024-06-15` | 自动获取该日收盘价 |
| 注入 | `--date 2024-06-15 --price 172.50` | 使用指定价格（跳过 API） |

### 示例

```bash
# 用历史收盘价交易（自动查 Yahoo）
python3 scripts/trade.py buy TSLA 10 --date 2024-12-20

# 直接注入价格（外部回测脚本批量喂价）
python3 scripts/trade.py buy TSLA 10 --date 2024-12-20 --price 420.50

# 半年后卖出
python3 scripts/trade.py sell TSLA 10 --date 2025-06-10 --price 350.00
```

### 批量回测（CSV 模式）

将交易计划写入 CSV，一条命令完成整个回测。引擎自动按日期分组，每跨一天先执行利息累积 + 拆股分红校正，然后执行当天交易。

```bash
python3 scripts/trade.py backtest trades.csv
python3 scripts/trade.py backtest trades.csv -q   # 静默模式（抑制每日利息输出）
```

CSV 格式（`date,action,symbol,qty[,price]`）:

```csv
date,action,symbol,qty,price
2024-05-01,buy,NVDA,50,880.00
2024-07-01,sell,NVDA,200,116.00
2024-09-15,sell,NVDA,300,137.00
```

- `price` 列可选——省略则自动查 Yahoo 历史收盘价
- 行按日期排序执行，同日内按 CSV 顺序
- 每跨入新一天：自动 `accrue`（利息/融券费）+ `corp_actions`（拆股/分红）
- 单进程内存操作，一次保存，比循环调用 CLI 快几十倍

### 单笔时间漫游

单笔交易仍支持 `--date` / `--price` 参数，不触发自动 accrue/corp_actions（保持轻量）:

```bash
python3 scripts/trade.py buy TSLA 10 --date 2024-12-20 --price 420.50
```

> **安全限制**: `--date` 不允许未来日期，防止穿越交易。

---

## 拆股与分红自动校正

每次运行 `portfolio.py show` 或 `portfolio.py perf` 时，系统自动：

1. 通过 Yahoo v8 chart API 查询所有持仓标的的 Corporate Actions
2. 检测自上次校正以来是否有新的拆股或分红
3. 自动调整持仓（`SPLIT_ADJ`）和现金（`DIVIDEND`）
4. 在 trade_log 中插入审计记录，不修改历史交易

### 拆股处理

- 正拆（如 10:1）：`qty × 10`，`avg_cost ÷ 10`
- 反向拆股（如 1:10）：`qty ÷ 10`，碎股按市价补偿为现金

### 分红处理

- 仅多仓受益：`cash += dividend_per_share × qty`
- 空仓不扣除分红（简化处理）

### 手动触发 / 独立运行

```bash
# 仅执行校正，不显示持仓
python3 scripts/portfolio.py adjust

# 独立脚本 + 预览模式
python3 scripts/corp_actions.py --dry-run

# 跳过自动校正
python3 scripts/portfolio.py show --no-adjust
```

### 防重复机制

ledger 中的 `last_corp_action_check` 时间戳确保同一事件不会被重复应用。

---

## 资金时间价值（利息与融券费）

闲余现金每日按 `cash_apr` 生息，空仓每日按 `short_borrow_apr` 扣费。

```bash
# 单日累积（今天）
python3 scripts/accrue.py

# 指定日期
python3 scripts/accrue.py --date 2025-03-01

# 批量回测（日期范围）
python3 scripts/accrue.py --range 2025-01-01:2025-03-10

# 调整利率
python3 scripts/trade.py config --cash-apr 5.0 --short-borrow-apr 8.0
```

公式（每日简单利息）：
- 现金利息 = cash × (cash_apr / 100) / 365
- 融券费 = short_market_value × (short_borrow_apr / 100) / 365
- 净额计入现金，记录为 `INTEREST` 条目

---

## 净值曲线（Equity Curve）

每次交易和利息累积后自动记录 equity snapshot。

```bash
# 分析 + 生成图表
python3 scripts/equity_curve.py

# 仅输出指标，不生成图表
python3 scripts/equity_curve.py --no-chart

# 自定义图表路径
python3 scripts/equity_curve.py --chart /tmp/my_curve.png
```

输出指标：Total Return、Annualized Return、Max Drawdown、Sharpe Ratio、Sortino Ratio。
图表：净值折线 + 回撤区域着色，输出 `CHART_PATH:` 供 agent 发送。

---

## 撮合逻辑

1. **报价获取**: 实时 → Yahoo v8 chart API | 历史 → `--date` 自动查询 | 注入 → `--price` 直接使用
2. **滑点模拟**: 买入 → `price * (1 + slippage%)`，卖出 → `price * (1 - slippage%)`
3. **手续费**: 每笔交易扣除固定费用
4. **限价单**: `--limit` 参数，不满足条件时自动跳过
5. **冲突保护**: 持有多仓时不可做空，持有空仓时不可买多

---

## Agent 工作流

当用户要求执行交易时:

1. 确认操作（买/卖/做空/平仓）、标的、数量
2. 若涉及历史回测，加上 `--date` / `--price`
3. 执行 `trade.py` 对应子命令
4. 输出成交确认（含执行价、滑点、手续费、价格来源）
5. 如需要，用 `portfolio.py show` 展示最新持仓

当用户要求查看账户时:

1. `portfolio.py show -v` 获取完整持仓 + 已实现 P&L（自动触发拆股/分红校正）
2. `portfolio.py perf` 获取精简绩效摘要

## 更多细节

- 账本 JSON 结构和字段说明，见 [reference.md](reference.md)
