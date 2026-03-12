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
      "ts": "2026-03-12T10:05:00+00:00",
      "action": "BUY",
      "symbol": "TSLA",
      "qty": 10,
      "market_price": 245.00,
      "exec_price": 245.12,
      "commission": 1.0,
      "total_cost": 2452.20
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
