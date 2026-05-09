#!/usr/bin/env python3
'''
Vitalik Sell Radar — Event-Driven Edition
来源: connectfarm1.com / 潜水观察员 Code Vault
WebSocket订阅ERC-20 Transfer事件，实时检测Vitalik卖单，Telegram推送

架构:
1. WebSocket订阅Transfer(from=vitalik)事件 → 亚秒级检测
2. 分类卖单行为(DEX Router / CEX / LP Pool)
3. DexScreener查询代币信息+价格
4. Telegram推送警报
5. 自动重连+多RPC故障转移
'''

import asyncio, json, logging, os, signal, sys, time
from datetime import datetime, timezone
from pathlib import Path
import aiohttp, websockets

def load_env():
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

load_env()

# === 配置 ===
VITALIK_ADDRESS = "0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045"
VITALIK_PADDED = "0x" + VITALIK_ADDRESS[2:].lower().zfill(64)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

WS_ENDPOINTS = [
    "wss://ethereum-rpc.publicnode.com",
    "wss://eth.drpc.org",
    "wss://ethereum.publicnode.com",
]

HTTP_RPC = os.environ.get("HTTP_RPC", "https://eth.drpc.org")
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")

# 已知DEX Router地址
KNOWN_DEX_ROUTERS = {
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": "Uniswap V2 Router",
    "0xe592427a0aece92de3edee1f18e0157c05861564": "Uniswap V3 Router",
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad": "Uniswap Universal Router",
    "0x1111111254eeb25477b68fb85ed929f73a960582": "1inch V5",
    "0x111111125421ca6dc452d289314280a0f8842a65": "1inch V6",
    "0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f": "SushiSwap Router",
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": "0x Exchange Proxy",
}

KNOWN_CEX = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "Binance Hot Wallet",
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": "Binance Hot Wallet 2",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "Binance Hot Wallet 3",
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": "Coinbase",
    "0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43": "Coinbase 10",
    "0x267be1c1d684f78cb4f6a176c4911b741e4ffdc0": "Kraken",
}

MIN_NOTIFY_USD = int(os.environ.get("MIN_NOTIFY_USD", "0"))
RECONNECT_DELAY = 5
MAX_RECONNECT_DELAY = 60

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("vitalik-radar")

seen_txs = set()
seen_txs_list = []
http_session = None
token_cache = {}
running = True

def shorten_addr(addr):
    return f"{addr[:6]}...{addr[-4:]}"

def decode_transfer_value(data_hex, decimals):
    try:
        return int(data_hex, 16) / (10 ** decimals)
    except:
        return 0.0

def topic_to_address(topic):
    return "0x" + topic[-40:]

def classify_recipient(to_addr):
    to_lower = to_addr.lower()
    if to_lower in KNOWN_DEX_ROUTERS:
        return "dex", KNOWN_DEX_ROUTERS[to_lower]
    if to_lower in KNOWN_CEX:
        return "cex", KNOWN_CEX[to_lower]
    return "unknown", ""

async def get_http_session():
    global http_session
    if http_session is None or http_session.closed:
        http_session = aiohttp.ClientSession()
    return http_session

async def rpc_call(method, params):
    session = await get_http_session()
    try:
        async with session.post(HTTP_RPC, json={"jsonrpc":"2.0","id":1,"method":method,"params":params}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            data = await resp.json()
            return data.get("result")
    except Exception as e:
        log.error(f"RPC error: {e}")
        return None

async def get_token_price_usd(token_addr):
    session = await get_http_session()
    try:
        async with session.get(f"https://api.dexscreener.com/latest/dex/tokens/{token_addr}", timeout=aiohttp.ClientTimeout(total=5)) as resp:
            data = await resp.json()
            pairs = data.get("pairs", [])
            if pairs:
                pairs.sort(key=lambda p: float(p.get("liquidity",{}).get("usd",0) or 0), reverse=True)
                price = float(pairs[0].get("priceUsd",0) or 0)
                return price if price > 0 else None
    except:
        pass
    return None

async def send_telegram(text):
    if not TG_BOT_TOKEN: return
    session = await get_http_session()
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        async with session.post(url, json={"chat_id":TG_CHAT_ID,"text":text,"parse_mode":"HTML"}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            result = await resp.json()
            if not result.get("ok"):
                log.error(f"TG error: {result.get('description','')}")
    except Exception as e:
        log.error(f"TG send error: {e}")

async def handle_transfer_event(log_entry):
    tx_hash = log_entry.get("transactionHash","")
    token_addr = log_entry.get("address","")
    topics = log_entry.get("topics",[])
    data = log_entry.get("data","0x0")
    
    dedup_key = f"{tx_hash}:{token_addr}"
    if dedup_key in seen_txs: return
    seen_txs.add(dedup_key)
    seen_txs_list.append(dedup_key)
    while len(seen_txs_list) > 1000:
        old = seen_txs_list.pop(0)
        seen_txs.discard(old)
    
    if len(topics) < 3: return
    from_addr = topic_to_address(topics[1])
    to_addr = topic_to_address(topics[2])
    
    if from_addr.lower() != VITALIK_ADDRESS.lower(): return
    
    amount = decode_transfer_value(data, 18)
    if amount == 0: return
    
    recipient_type, recipient_name = classify_recipient(to_addr)
    is_sell = recipient_type in ("dex","cex","pool")
    
    if not is_sell:
        log.info(f"[Transfer] {amount:,.2f} → {shorten_addr(to_addr)} (regular)")
        return
    
    token_price = await get_token_price_usd(token_addr)
    usd_value = amount * token_price if token_price else None
    
    if usd_value is not None and usd_value < MIN_NOTIFY_USD: return
    
    timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    sell_type_label = {"dex":"🔄 DEX Sell","cex":"🏦 CEX Transfer","pool":"🌊 Pool Sell"}
    
    msg = f"<b>🚨 Vitalik Sell Signal</b>

Token amount: {amount:,.4f}
"
    if usd_value: msg += f"Value: <b>${usd_value:,.0f}</b>
"
    if token_price: msg += f"Price: ${token_price:,.8f}
"
    msg += f"
Type: {sell_type_label.get(recipient_type,'Unknown')}
"
    msg += f"To: {recipient_name or shorten_addr(to_addr)}
"
    msg += f"Time: {timestamp}

"
    msg += f"TX: https://etherscan.io/tx/{tx_hash}"
    
    log.info(f"[SELL] {recipient_name or to_addr} | ${usd_value or '?'}")
    await send_telegram(msg)

async def subscribe_and_listen(ws_url):
    log.info(f"Connecting to {ws_url}...")
    async with websockets.connect(ws_url, ping_interval=20, ping_timeout=30, max_size=2**20) as ws:
        sub_from = {"jsonrpc":"2.0","id":1,"method":"eth_subscribe","params":["logs",{"topics":[TRANSFER_TOPIC, VITALIK_PADDED]}]}
        await ws.send(json.dumps(sub_from))
        resp = await asyncio.wait_for(ws.recv(), timeout=10)
        data = json.loads(resp)
        if "error" in data: raise Exception(f"Subscribe failed: {data['error']}")
        sub_id = data.get("result","")
        log.info(f"✅ Subscribed (id={sub_id[:10]}...)")
        
        async for message in ws:
            if not running: break
            try:
                evt = json.loads(message)
                if "params" in evt:
                    log_entry = evt["params"].get("result",{})
                    await handle_transfer_event(log_entry)
            except json.JSONDecodeError: continue
            except Exception as e: log.error(f"Event error: {e}")

async def main():
    global running
    def shutdown(sig, frame):
        global running
        running = False
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    
    log("="*50)
    log("Vitalik Sell Radar — Started")
    
    endpoint_idx = 0
    reconnect_delay = RECONNECT_DELAY
    
    while running:
        ws_url = WS_ENDPOINTS[endpoint_idx % len(WS_ENDPOINTS)]
        try:
            await subscribe_and_listen(ws_url)
            reconnect_delay = RECONNECT_DELAY
        except Exception as e:
            log.warning(f"WS error: {e}")
        
        if not running: break
        endpoint_idx += 1
        await asyncio.sleep(reconnect_delay)
        reconnect_delay = min(reconnect_delay * 1.5, MAX_RECONNECT_DELAY)
    
    if http_session and not http_session.closed:
        await http_session.close()
    log("Vitalik Sell Radar — Stopped")

if __name__ == "__main__":
    asyncio.run(main())
