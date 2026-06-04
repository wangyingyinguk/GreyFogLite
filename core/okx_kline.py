"""OKX K线数据获取模块 —— 通过OKX公开API拉取K线数据，无需认证
   使用本地代理（ClashX）访问 OKX API"""

import requests
import time
import os

# ======================== 代理配置 ========================
# 自动检测：优先环境变量，其次默认 ClashX 端口
_proxy_host = os.environ.get("PROXY_HOST", "127.0.0.1")
_proxy_port = os.environ.get("PROXY_PORT", "7890")
PROXIES = {
    "http": f"http://{_proxy_host}:{_proxy_port}",
    "https": f"http://{_proxy_host}:{_proxy_port}",
}

# ======================== OKX API ========================
OKX_API_BASE = "https://www.okx.com"
CANDLES_URL = f"{OKX_API_BASE}/api/v5/market/candles"
HISTORY_CANDLES_URL = f"{OKX_API_BASE}/api/v5/market/history-candles"
TICKER_URL = f"{OKX_API_BASE}/api/v5/market/ticker"
FUNDING_RATE_URL = f"{OKX_API_BASE}/api/v5/public/funding-rate"
FUNDING_RATE_HISTORY_URL = f"{OKX_API_BASE}/api/v5/public/funding-rate-history"

# 支持的时间周期
TIMEFRAME_MAP = {
    "5m": "5m", "15m": "15m",
    "1H": "1H", "4H": "4H",
    "1D": "1D", "1W": "1W", "1M": "1Mutc",
}

# 默认交易对
DEFAULT_PAIRS = [
    "BTC-USDT", "ETH-USDT",
    "XRP-USDT", "DOGE-USDT",
]

# 显示名映射
PAIR_DISPLAY = {p: p.replace("-", "/") for p in DEFAULT_PAIRS}


def _get(url, params, timeout=15):
    """带代理的 GET 请求，代理失败时尝试直连"""
    try:
        resp = requests.get(url, params=params, proxies=PROXIES, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        # 代理不可用时尝试直连
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            raise e


def _parse_candles(raw):
    """将 OKX 原始数据解析为标准 dict 列表"""
    candles = []
    for item in raw:
        candles.append({
            "ts": int(item[0]),
            "open": float(item[1]),
            "high": float(item[2]),
            "low": float(item[3]),
            "close": float(item[4]),
            "vol": float(item[5]),
            "vol_ccy": float(item[6]),
        })
    return candles


# ======================== 单次拉取（K线页面用） ========================

def fetch_kline(inst_id="BTC-USDT", bar="1H", limit=200):
    """
    获取OKX K线数据（单次请求，最多300条）。
    返回 { success, data, inst_id, bar, error }
    """
    try:
        params = {
            "instId": inst_id,
            "bar": bar,
            "limit": str(min(limit, 300)),
        }
        result = _get(CANDLES_URL, params)

        if result.get("code") != "0":
            return {
                "success": False, "data": [], "inst_id": inst_id, "bar": bar,
                "error": result.get("msg", "未知错误"),
            }

        raw = result.get("data", [])
        candles = _parse_candles(reversed(raw))

        return {"success": True, "data": candles, "inst_id": inst_id, "bar": bar, "error": ""}

    except requests.exceptions.Timeout:
        return {"success": False, "data": [], "inst_id": inst_id, "bar": bar,
                "error": "请求超时，请检查代理（ClashX）是否开启"}
    except requests.exceptions.ConnectionError:
        return {"success": False, "data": [], "inst_id": inst_id, "bar": bar,
                "error": "网络连接失败，请检查代理（ClashX）是否开启"}
    except Exception as e:
        return {"success": False, "data": [], "inst_id": inst_id, "bar": bar, "error": str(e)}


def fetch_kline_extended(inst_id="BTC-USDT", bar="1H", count=500):
    """
    获取更多K线数据（超过300条时自动分页，最多2000条）。
    用于K线页面实时请求。
    """
    count = min(count, 2000)
    all_candles = []
    after = ""

    while len(all_candles) < count:
        batch = min(300, count - len(all_candles))
        try:
            params = {"instId": inst_id, "bar": bar, "limit": str(batch)}
            if after:
                params["after"] = after

            result = _get(CANDLES_URL, params)

            if result.get("code") != "0" or not result.get("data"):
                break

            raw = result["data"]
            all_candles.extend(_parse_candles(reversed(raw)))

            after = raw[-1][0]  # 最早一条的时间戳

            if len(raw) < batch:
                break

            time.sleep(0.1)

        except Exception:
            break

    # 去重排序
    seen = set()
    unique = []
    for c in all_candles:
        if c["ts"] not in seen:
            seen.add(c["ts"])
            unique.append(c)
    unique.sort(key=lambda x: x["ts"])

    return {
        "success": len(unique) > 0,
        "data": unique,
        "inst_id": inst_id,
        "bar": bar,
        "error": "" if unique else "无数据",
    }


# ======================== 历史深度拉取（缓存同步用） ========================

def fetch_historical_range(inst_id, bar, start_ts, end_ts=None, on_batch=None):
    """
    拉取指定时间范围的 K 线数据。自动分页，先用 /candles，
    数据不够时切换到 /history-candles。

    Args:
        inst_id:   交易对 (e.g. 'BTC-USDT')
        bar:       K线周期 (e.g. '1H', '4H', '1D')
        start_ts:  起始时间戳(ms)
        end_ts:    结束时间戳(ms)，默认当前时间
        on_batch:  每批回调 on_batch(fetched_count)

    Returns:
        list of candle dicts, sorted by ts ascending
    """
    all_candles = []
    seen = set()

    # 从 end_ts 向前回溯
    after_val = str(end_ts) if end_ts else ''

    # 两阶段 API：先用 candles（近期），再用 history-candles（远期）
    api_urls = [CANDLES_URL, HISTORY_CANDLES_URL]
    api_idx = 0
    consecutive_empty = 0
    max_retries = 3

    while api_idx < len(api_urls):
        url = api_urls[api_idx]

        params = {"instId": inst_id, "bar": bar, "limit": "100"}
        if after_val:
            params["after"] = after_val

        # 请求（带重试）
        result = None
        for attempt in range(max_retries):
            try:
                result = _get(url, params, timeout=20)
                break
            except Exception:
                if attempt < max_retries - 1:
                    time.sleep(1 + attempt)
                continue

        # 请求失败 → 切换到下一个 API
        if not result or result.get("code") != "0":
            api_idx += 1
            consecutive_empty = 0
            continue

        raw = result.get("data", [])

        # 空数据 → 切换到下一个 API
        if not raw:
            api_idx += 1
            consecutive_empty = 0
            continue

        # 解析数据
        reached_start = False
        batch_new = 0
        for item in raw:
            ts = int(item[0])
            if ts < start_ts:
                reached_start = True
                continue
            if ts not in seen:
                seen.add(ts)
                all_candles.append({
                    "ts": ts,
                    "open": float(item[1]),
                    "high": float(item[2]),
                    "low": float(item[3]),
                    "close": float(item[4]),
                    "vol": float(item[5]),
                    "vol_ccy": float(item[6]),
                })
                batch_new += 1

        if on_batch:
            on_batch(len(all_candles))

        # 已到达目标起点
        if reached_start:
            break

        # 本批无新数据（可能重复了）
        if batch_new == 0:
            consecutive_empty += 1
            if consecutive_empty >= 3:
                api_idx += 1
                consecutive_empty = 0
                continue
        else:
            consecutive_empty = 0

        # 不满 100 条 → 当前 API 已耗尽，切换
        if len(raw) < 100:
            api_idx += 1
            # 不要重置 after_val，让下一个 API 从同一位置继续
            continue

        # 下一页：本批最早一条的 ts
        after_val = raw[-1][0]

        # 限速（0.12s ≈ 8 req/s，远低于 OKX 20 req/2s 限制）
        time.sleep(0.12)

    # 按时间升序排列
    all_candles.sort(key=lambda x: x["ts"])
    return all_candles


# ======================== 24h Ticker ========================

def fetch_24h_ticker(inst_id="BTC-USDT"):
    """
    获取 OKX 24h Ticker 数据，返回实时价格、24h涨跌、最高最低、成交额等。
    Returns: { success, last, open24h, high24h, low24h, change24h, changePct24h, vol24h, volCcy24h }
    """
    try:
        result = _get(TICKER_URL, {"instId": inst_id})
        if result.get("code") != "0" or not result.get("data"):
            return {"success": False, "error": result.get("msg", "无数据")}
        t = result["data"][0]
        last = float(t.get("last", 0))
        open24h = float(t.get("open24h", 0))
        high24h = float(t.get("high24h", 0))
        low24h = float(t.get("low24h", 0))
        vol_ccy24h = float(t.get("volCcy24h", 0))
        change = last - open24h
        pct = (change / open24h * 100) if open24h else 0
        return {
            "success": True,
            "last": last,
            "open24h": open24h,
            "high24h": high24h,
            "low24h": low24h,
            "change24h": round(change, 6),
            "changePct24h": round(pct, 2),
            "volCcy24h": vol_ccy24h,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


# ======================== Funding Rate ========================

def _inst_id_to_swap(inst_id):
    """将现货交易对转为永续合约 instId（BTC-USDT → BTC-USDT-SWAP）"""
    if inst_id.endswith("-SWAP"):
        return inst_id
    return f"{inst_id}-SWAP"


def fetch_funding_rate_current(inst_id="BTC-USDT"):
    """
    获取当前 funding rate。
    Returns: { success, fundingRate, fundingTime, nextFundingTime }
    """
    try:
        swap_id = _inst_id_to_swap(inst_id)
        result = _get(FUNDING_RATE_URL, {"instId": swap_id})
        if result.get("code") != "0" or not result.get("data"):
            return {"success": False, "error": result.get("msg", "无数据")}
        d = result["data"][0]
        return {
            "success": True,
            "fundingRate": float(d.get("fundingRate", 0)),
            "fundingTime": int(d.get("fundingTime", 0)),
            "nextFundingTime": int(d.get("nextFundingTime", 0)),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def fetch_funding_rate_history(inst_id="BTC-USDT", start_ts=None, end_ts=None, limit=100):
    """
    获取历史 funding rate（OKX 每 8h 一个值，单次最多 100 条）。

    Args:
        inst_id:  交易对（自动转为 SWAP）
        start_ts: 起始时间戳(ms)，不含
        end_ts:   结束时间戳(ms)，不含
        limit:    单次最多条数

    Returns:
        list of { ts, funding_rate } 按时间升序
    """
    try:
        swap_id = _inst_id_to_swap(inst_id)
        params = {"instId": swap_id, "limit": str(min(limit, 100))}
        if start_ts:
            params["before"] = str(start_ts)
        if end_ts:
            params["after"] = str(end_ts)

        result = _get(FUNDING_RATE_HISTORY_URL, params)
        if result.get("code") != "0":
            return []

        records = []
        for item in result.get("data", []):
            records.append({
                "ts": int(item.get("fundingTime", 0)),
                "funding_rate": float(item.get("realizedRate", 0) or item.get("fundingRate", 0)),
            })

        records.sort(key=lambda x: x["ts"])
        return records

    except Exception:
        return []


def fetch_funding_rate_extended(inst_id="BTC-USDT", start_ts=None, end_ts=None):
    """
    分页拉取历史 funding rate（从 end_ts 向前回溯到 start_ts）。

    Returns:
        list of { ts, funding_rate } 按时间升序
    """
    swap_id = _inst_id_to_swap(inst_id)
    all_records = []
    seen = set()
    after_val = str(end_ts) if end_ts else ''

    for _ in range(200):  # 安全上限：200 × 100 = 20000 条 ≈ 6.6 年
        params = {"instId": swap_id, "limit": "100"}
        if after_val:
            params["after"] = after_val

        try:
            result = _get(FUNDING_RATE_HISTORY_URL, params, timeout=20)
        except Exception:
            break

        if not result or result.get("code") != "0":
            break

        raw = result.get("data", [])
        if not raw:
            break

        reached_start = False
        for item in raw:
            ts = int(item.get("fundingTime", 0))
            if start_ts and ts < start_ts:
                reached_start = True
                continue
            if ts not in seen:
                seen.add(ts)
                all_records.append({
                    "ts": ts,
                    "funding_rate": float(item.get("realizedRate", 0) or item.get("fundingRate", 0)),
                })

        if reached_start:
            break

        if len(raw) < 100:
            break

        after_val = raw[-1].get("fundingTime", "")
        time.sleep(0.12)

    all_records.sort(key=lambda x: x["ts"])
    return all_records
