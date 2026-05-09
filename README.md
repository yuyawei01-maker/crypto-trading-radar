# 🏴‍☠️ Crypto Trading Radar

加密货币交易雷达系统 — 链上叙事监控 + 动量追踪 + 聪明钱跟单

## 代码来源

来自 [潜水观察员 Code Vault](https://connectfarm1.com) 的学习代码，经整理适配。

## 当前包含

### 1. Vitalik Sell Radar (`vitalik_sell_radar_full.py`)
- WebSocket 事件驱动，监听 Vitalik Buterin 钱包的 ERC-20 卖单
- 自动分类接收地址（DEX Router / CEX / LP Pool）
- DexScreener 实时价格 + Telegram 推送
- 多 RPC 故障转移 + 自动重连

### 2. On-Chain Narrative Radar (`narrative_radar_full.py`)
- 跨链（ETH/SOL/BSC/Base）meme 币叙事发现
- 动量追踪引擎：连涨 3 轮 + 涨幅 >5% 才推送
- 叙事分类：马斯克/川普 ★★★ | 币安/CZ ★★★ | 名人热点 ★★
- SQLite 去重 + 模糊匹配 + 安全检查（RugCheck/GoPlus）
- GMGN + DexScreener + Pump.fun 多数据源

## 后续计划

- [ ] 补充 Solana meme 币专用监控
- [ ] BTC/ETH 合约资金费率异动扫描
- [ ] OI 暴增 + 费率翻转检测
- [ ] 聪明钱地址跟单

---

> Built with Hermes Agent · 2026
