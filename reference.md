# Reference — Paper Trading Engine

## Ledger JSON 结构

```json
{
  "created_at": "2026-03-12T10:00:00+00:00",
  "config": {
    "initial_cash": 100000.0,
    "slippage_pct": 0.05,
    "commission_per_trade": 1.0
  },
  "cash": 95230.50,
  "positions": {
    "TSLA": { "qty": 10, "avg_cost": 245.30, "side": "long" },
    "AAPL": { "qty": 20, "avg_cost": 178.50, "side": "short" }
  },
  "trade_log": [
    {
      "id": "a1b2c3d4",
      "ts": "2024-12-20T20:00:00+00:00",
      "action": "BUY",
      "symbol": "TSLA",
      "qty": 10,
      "market_price": 420.50,
      "exec_price": 420.71,
      "commission": 1.0,
      "total_cost": 4208.10,
      "price_source": "injected"
    }
  ]
}
```

## 字段说明

### config

| 字段 | 类型 | 说明 |
|------|------|------|
| `initial_cash` | float | 初始资金，用于计算总收益率 |
| `slippage_pct` | float | 滑点百分比。0.05 = 0.05%，买入加价/卖出减价 |
| `commission_per_trade` | float | 每笔交易的固定手续费（美元） |
| `cash_apr` | float | 闲余现金年化利率（%）。默认 4.5 |
| `short_borrow_apr` | float | 空仓融券年化费率（%）。默认 5.0 |

### positions[symbol]

| 字段 | 类型 | 说明 |
|------|------|------|
| `qty` | int | 持仓数量 |
| `avg_cost` | float | 加权平均成本价 |
| `side` | str | `"long"` 或 `"short"` |

### trade_log[]

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | str | 8位 UUID 片段 |
| `ts` | str | ISO 8601 时间戳 (UTC) |
| `action` | str | `BUY` / `SELL` / `SHORT` / `COVER` |
| `symbol` | str | 股票代码 |
| `qty` | int | 交易数量 |
| `market_price` | float | 下单时的市场报价 |
| `exec_price` | float | 含滑点的实际成交价 |
| `commission` | float | 手续费 |
| `total_cost` | float | BUY/COVER: 总支出 |
| `proceeds` | float | SELL/SHORT: 总收入 |
| `realized_pnl` | float | SELL/COVER: 已实现盈亏（含手续费） |
| `price_source` | str | 价格来源: `"live"` / `"historical(YYYY-MM-DD)"` / `"injected"` |

## 时间漫游（回测模式）

### 定价优先级

```
--price 提供 → 直接使用（source: "injected"）
--date 提供  → Yahoo 历史收盘价（source: "historical(date)"）
均未提供    → Yahoo 实时报价（source: "live"）
```

### 时间戳规则

- `--date` 指定时，trade_log.ts 设为该日 20:00 UTC（模拟美东收盘）
- 未指定时，使用当前 UTC 时间
- `--date` 不允许未来日期（> today），拒绝执行

### 历史价格查找

当 `--date` 指定但 `--price` 未指定时：
1. 从 Yahoo v8 chart API 拉取足够长度的日线数据
2. 查找 <= target_date 的最近一个交易日收盘价
3. 自动处理周末/节假日（回退到前一个交易日）

## 批量回测（backtest 子命令）

### CSV 格式

```
date,action,symbol,qty[,price]
```

| 列 | 类型 | 必填 | 说明 |
|----|------|------|------|
| `date` | YYYY-MM-DD | 是 | 交易日期 |
| `action` | str | 是 | `buy` / `sell` / `short` / `cover` |
| `symbol` | str | 是 | 股票代码 |
| `qty` | int | 是 | 交易数量 |
| `price` | float | 否 | 省略则自动查历史收盘价 |

### 执行流程

按日期升序排列后，对每一天：

```
1. accrue: 从上次累积日到当天，逐日计息（利息 + 融券费）
2. corp_actions: 处理截止当天的拆股/分红（as_of_date=当天）
3. 执行当天 CSV 中的所有交易
```

### 单笔 vs 批量对比

| | 单笔 (`buy/sell --date`) | 批量 (`backtest CSV`) |
|---|---|---|
| accrue | 不自动触发 | 每跨一天自动触发 |
| corp_actions | 不自动触发 | 每跨一天自动触发 |
| 进程开销 | 每笔一个进程 | 单进程处理全部 |
| 适用场景 | 手动交易、调试 | 策略回测、批量重放 |

## 撮合公式

### 滑点

```
买入执行价 = market_price × (1 + slippage_pct / 100)
卖出执行价 = market_price × (1 - slippage_pct / 100)
```

### P&L 计算

```
多仓 P&L = (exec_sell - avg_cost) × qty - commission
空仓 P&L = (avg_cost - exec_cover) × qty - commission
```

### 权益

```
总权益 = 现金 + 多仓市值 - 空仓负债
总收益 = 总权益 - 初始资金
收益率 = 总收益 / 初始资金 × 100%
```

## 限价单行为

| 操作 | 条件 | 结果 |
|------|------|------|
| `buy --limit 100` | 市价 > 100 | 订单跳过 |
| `buy --limit 100` | 市价 ≤ 100 | 以 limit 价成交（不额外加滑点） |
| `sell --limit 200` | 市价 < 200 | 订单跳过 |
| `sell --limit 200` | 市价 ≥ 200 | 以 limit 价成交 |

## 冲突保护

- 持有 `TSLA` 多仓时，不能 `short TSLA`（需先 `sell` 清仓）
- 持有 `AAPL` 空仓时，不能 `buy AAPL`（需先 `cover` 平仓）
- 卖出数量不能超过持仓数量
- 买入金额不能超过可用现金

## 拆股与分红（Corporate Actions）

### 数据来源

Yahoo v8 chart API `events=div,splits` 参数，无需 crumb，与报价获取共享抗限流机制。

### 防重复：last_corp_action_check

ledger 顶层字段 `last_corp_action_check` (YYYY-MM-DD)，记录上次校正日期。
只有日期 > last_check 且 <= today 的事件才会被处理。

### SPLIT_ADJ 记录

```json
{
  "id": "SPLIT-NVDA-2024-06-10",
  "ts": "2024-06-10T20:00:00+00:00",
  "action": "SPLIT_ADJ",
  "symbol": "NVDA",
  "split_ratio": "10:1",
  "old_qty": 50,
  "new_qty": 500,
  "old_avg_cost": 1150.575,
  "new_avg_cost": 115.0575
}
```

调整规则：
- 正拆（ratio >= 1）：`new_qty = old_qty × ratio`，`new_avg = old_avg ÷ ratio`
- 反向拆股（ratio < 1）：`new_qty = floor(old_qty × ratio)`，碎股补偿为现金

### DIVIDEND 记录

```json
{
  "id": "DIV-NVDA-2024-12-05",
  "ts": "2024-12-05T20:00:00+00:00",
  "action": "DIVIDEND",
  "symbol": "NVDA",
  "dividend_per_share": 0.01,
  "qty": 500,
  "total_payout": 5.00
}
```

规则：
- 仅多仓获得分红派发：`cash += dividend × qty`
- 空仓暂不扣除分红（简化处理）
- 分红金额为 Yahoo 报告的每股税前金额

## 利息与融券费（INTEREST 条目）

### 日度累积公式

```
cash_interest = max(0, cash) × (cash_apr / 100) / 365
borrow_fee    = short_market_value × (short_borrow_apr / 100) / 365
net           = cash_interest - borrow_fee
```

### INTEREST 记录

```json
{
  "id": "ACCRUE-2025-03-10",
  "ts": "2025-03-10T20:00:00+00:00",
  "action": "INTEREST",
  "cash_interest": 8.80,
  "borrow_fee": 0.00,
  "net": 8.80,
  "cash_balance": 71290.93,
  "short_mkt_value": 0.00
}
```

### 防重复：last_accrue_date

ledger 顶层字段 `last_accrue_date` (YYYY-MM-DD)。同一日期重复调用会跳过。

### 批量累积（回测）

`accrue.py --range START:END` 逐日累积，安全处理重复日期。

## 净值曲线（Equity Snapshots）

### 数据结构

```json
{
  "equity_snapshots": [
    {
      "ts": "2025-01-02T20:00:00+00:00",
      "equity": 99998.85,
      "cash": 47671.85,
      "long_value": 52327.00,
      "short_liability": 0.00
    }
  ]
}
```

### 自动记录时机

- 每次交易执行后（buy/sell/short/cover）
- 每日利息累积后（accrue.py）

### 分析指标

| 指标 | 说明 |
|------|------|
| Total Return | (final_equity - initial) / initial |
| Annualized Return | 复合年化，按实际天数折算 |
| Max Drawdown | equity 相对历史峰值的最大回撤百分比 |
| Sharpe Ratio | 年化超额收益 / 年化波动率（rf = 4.5%） |
| Sortino Ratio | 年化超额收益 / 年化下行波动率 |
