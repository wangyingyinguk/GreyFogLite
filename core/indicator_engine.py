"""
指标引擎 — 核心计算模块
======================
基于 pandas 向量化运算，支持：
  • 内置指标: EMA, RSI, MACD, Bollinger Bands, ATR, Volume MA
  • 回测模式 vs 实盘模式
  • 自定义指标扩展接口（预留）

所有指标函数统一签名:
    func(df: pd.DataFrame, **params) -> pd.DataFrame
    输入 df 至少包含列: ts, open, high, low, close, vol
    返回的 df 会新增对应的指标列
"""

import numpy as np
import pandas as pd
from typing import Dict, List, Optional

# ────────────────────────────────────────
# 指标注册表
# ────────────────────────────────────────

# 每个内置指标的元信息
BUILTIN_INDICATORS: Dict[str, dict] = {
    "ema": {
        "name": "EMA",
        "display": "指数移动平均线",
        "category": "main",          # main=主图叠加, sub=副图
        "default_params": {"periods": [15, 50, 200]},
        "param_schema": {
            "periods": {"type": "list_int", "label": "周期", "default": [15, 50, 200]}
        },
    },
    "boll": {
        "name": "BOLL",
        "display": "布林带",
        "category": "main",
        "default_params": {"period": 20, "mult": 2.0},
        "param_schema": {
            "period": {"type": "int", "label": "周期", "default": 20, "min": 5, "max": 200},
            "mult":   {"type": "float", "label": "倍数", "default": 2.0, "min": 0.5, "max": 5.0},
        },
    },
    "macd": {
        "name": "MACD",
        "display": "MACD",
        "category": "sub",
        "default_params": {"fast": 12, "slow": 26, "signal": 9},
        "param_schema": {
            "fast":   {"type": "int", "label": "快线", "default": 12, "min": 2, "max": 100},
            "slow":   {"type": "int", "label": "慢线", "default": 26, "min": 2, "max": 200},
            "signal": {"type": "int", "label": "信号", "default": 9,  "min": 2, "max": 100},
        },
    },
    "rsi": {
        "name": "RSI",
        "display": "RSI 相对强弱",
        "category": "sub",
        "default_params": {"period": 14},
        "param_schema": {
            "period": {"type": "int", "label": "周期", "default": 14, "min": 2, "max": 100},
        },
    },
    "atr": {
        "name": "ATR",
        "display": "平均真实波幅",
        "category": "sub",
        "default_params": {"period": 14},
        "param_schema": {
            "period": {"type": "int", "label": "周期", "default": 14, "min": 2, "max": 100},
        },
    },
    "vol_ma": {
        "name": "VolMA",
        "display": "成交量均线",
        "category": "volume",         # 成交量图叠加
        "default_params": {"period": 20},
        "param_schema": {
            "period": {"type": "int", "label": "周期", "default": 20, "min": 2, "max": 200},
        },
    },
    "adx": {
        "name": "ADX",
        "display": "平均趋向指数",
        "category": "sub",
        "default_params": {"period": 14},
        "param_schema": {
            "period": {"type": "int", "label": "周期", "default": 14, "min": 5, "max": 50},
        },
    },
}


# ────────────────────────────────────────
# 基础工具
# ────────────────────────────────────────

def _ema(series: pd.Series, period: int) -> pd.Series:
    """标准 EMA（与交易所一致的 Wilder 平滑）"""
    return series.ewm(span=period, adjust=False).mean()


def _sma(series: pd.Series, period: int) -> pd.Series:
    """简单移动平均"""
    return series.rolling(window=period, min_periods=period).mean()


def _wilder_smooth(series: pd.Series, period: int) -> pd.Series:
    """Wilder 平滑法（用于 RSI、ATR）"""
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


# ────────────────────────────────────────
# 内置指标计算函数
# ────────────────────────────────────────

def calc_ema(df: pd.DataFrame, periods: List[int] = None, **kw) -> pd.DataFrame:
    """
    计算 EMA 指标。
    新增列: ema_{period} (e.g. ema_15, ema_50, ema_200)
    """
    if periods is None:
        periods = [15, 50, 200]
    for p in periods:
        col = f"ema_{p}"
        df[col] = _ema(df["close"], p)
    return df


def calc_boll(df: pd.DataFrame, period: int = 20, mult: float = 2.0, **kw) -> pd.DataFrame:
    """
    计算布林带。
    新增列: boll_mid, boll_upper, boll_lower
    """
    mid = _sma(df["close"], period)
    std = df["close"].rolling(window=period, min_periods=period).std(ddof=0)
    df["boll_mid"] = mid
    df["boll_upper"] = mid + mult * std
    df["boll_lower"] = mid - mult * std
    return df


def calc_macd(df: pd.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9, **kw) -> pd.DataFrame:
    """
    计算 MACD。
    新增列: macd_dif, macd_dea, macd_hist
    """
    ema_fast = _ema(df["close"], fast)
    ema_slow = _ema(df["close"], slow)
    dif = ema_fast - ema_slow
    dea = _ema(dif, signal)
    hist = 2 * (dif - dea)          # 国内常用 ×2
    df["macd_dif"] = dif
    df["macd_dea"] = dea
    df["macd_hist"] = hist
    return df


def calc_rsi(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    计算 RSI（Wilder 平滑法）。
    新增列: rsi_{period}
    """
    delta = df["close"].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = _wilder_smooth(gain, period)
    avg_loss = _wilder_smooth(loss, period)
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    df[f"rsi_{period}"] = rsi
    return df


def calc_atr(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    计算 ATR。
    新增列: atr_{period}
    """
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        (high - low),
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    df[f"atr_{period}"] = _wilder_smooth(tr, period)
    return df


def calc_vol_ma(df: pd.DataFrame, period: int = 20, **kw) -> pd.DataFrame:
    """
    计算成交量均线。
    新增列: vol_ma_{period}
    """
    df[f"vol_ma_{period}"] = _sma(df["vol"], period)
    return df


def calc_adx(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    计算 ADX（平均趋向指数）及 +DI / -DI。
    新增列: adx_{period}, di_plus_{period}, di_minus_{period}

    计算步骤：
    1. +DM = max(high - prev_high, 0)  当 high-prev_high > prev_low-low
    2. -DM = max(prev_low - low, 0)    当 prev_low-low > high-prev_high
    3. TR = max(high-low, |high-prev_close|, |low-prev_close|)
    4. 用 Wilder 平滑 +DM, -DM, TR
    5. +DI = smoothed(+DM) / smoothed(TR) * 100
    6. -DI = smoothed(-DM) / smoothed(TR) * 100
    7. DX = |+DI - -DI| / (+DI + -DI) * 100
    8. ADX = Wilder smoothed DX
    """
    high = df["high"]
    low = df["low"]
    prev_high = high.shift(1)
    prev_low = low.shift(1)
    prev_close = df["close"].shift(1)

    # Directional Movement
    up_move = high - prev_high
    down_move = prev_low - low

    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up_move > down_move) & (up_move > 0)] = up_move
    minus_dm[(down_move > up_move) & (down_move > 0)] = down_move

    # True Range
    tr = pd.concat([
        (high - low),
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    # Wilder Smoothing
    smooth_tr = _wilder_smooth(tr, period)
    smooth_plus_dm = _wilder_smooth(plus_dm, period)
    smooth_minus_dm = _wilder_smooth(minus_dm, period)

    # +DI, -DI
    di_plus = (smooth_plus_dm / smooth_tr.replace(0, np.nan)) * 100
    di_minus = (smooth_minus_dm / smooth_tr.replace(0, np.nan)) * 100

    # DX → ADX
    di_sum = di_plus + di_minus
    dx = (di_plus - di_minus).abs() / di_sum.replace(0, np.nan) * 100
    adx = _wilder_smooth(dx, period)

    df[f"adx_{period}"] = adx
    df[f"di_plus_{period}"] = di_plus
    df[f"di_minus_{period}"] = di_minus
    return df


# 指标 key → 计算函数映射
_CALC_MAP = {
    "ema":    calc_ema,
    "boll":   calc_boll,
    "macd":   calc_macd,
    "rsi":    calc_rsi,
    "atr":    calc_atr,
    "vol_ma": calc_vol_ma,
    "adx":    calc_adx,
}


# ────────────────────────────────────────
# 核心计算入口
# ────────────────────────────────────────

def compute_indicators(
    candles: List[dict],
    indicators: Dict[str, dict] = None,
    mode: str = "backtest",
) -> List[dict]:
    """
    核心入口：接收 K 线列表，计算指标，返回增强数据。

    Parameters
    ----------
    candles : list[dict]
        K 线数据，每条至少包含 ts, open, high, low, close, vol
    indicators : dict | None
        要计算的指标及参数，格式:
        {
            "ema": {"periods": [15, 50, 200]},
            "rsi": {"period": 14},
            "macd": {},          # 使用默认参数
            "boll": {"period": 20, "mult": 2},
            "atr": {"period": 14},
            "vol_ma": {"period": 20},
        }
        为 None 时计算所有内置指标（默认参数）。
    mode : str
        "backtest" — 只用已收盘K线（去掉最后一根未收盘的）
        "live"     — 使用全部K线（当前周期未收盘K线的指标值标记为参考值）

    Returns
    -------
    list[dict]
        原始 K 线数据 + 指标列，NaN 替换为 None 方便 JSON 序列化
    """
    if not candles:
        return []

    df = pd.DataFrame(candles)

    # 确保数据类型正确
    for col in ["open", "high", "low", "close", "vol"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # 按时间排序
    df = df.sort_values("ts").reset_index(drop=True)

    # 回测模式：标记最后一根为未收盘（如果需要的话由调用方处理）
    # 这里 mode 主要影响是否输出最后一根的指标值
    last_idx = len(df) - 1

    # 使用所有内置指标（默认参数）或自定义选择
    if indicators is None:
        indicators = {k: v["default_params"] for k, v in BUILTIN_INDICATORS.items()}

    # 逐一计算
    for ind_key, params in indicators.items():
        calc_fn = _CALC_MAP.get(ind_key)
        if calc_fn:
            if params is None:
                params = BUILTIN_INDICATORS[ind_key]["default_params"]
            calc_fn(df, **params)

    # 实盘模式下，标记最后一根的指标值（可选，前端可用此标记显示"参考"样式）
    if mode == "live":
        df.loc[last_idx, "_is_live"] = True

    # NaN → None，确保 JSON 可序列化
    df = df.replace({np.nan: None, np.inf: None, -np.inf: None})

    return df.to_dict(orient="records")


def compute_snapshot(
    candles: List[dict],
    target_ts: int,
    indicators: Dict[str, dict] = None,
) -> Optional[dict]:
    """
    计算某一时刻的指标快照（Phase 2 信号匹配用）。

    Parameters
    ----------
    candles : list[dict]
        包含 target_ts 之前足够多的 K 线数据（至少 200 根用于 EMA200）
    target_ts : int
        目标时间戳（毫秒）
    indicators : dict | None
        同 compute_indicators

    Returns
    -------
    dict | None
        该时刻的 K 线 + 所有指标值，找不到时返回 None
    """
    if not candles:
        return None

    # 计算所有指标
    enriched = compute_indicators(candles, indicators, mode="backtest")

    # 查找目标时间戳
    for item in enriched:
        if item["ts"] == target_ts:
            return item

    # 精确匹配不到，查找最接近且不超过 target_ts 的
    best = None
    for item in enriched:
        if item["ts"] <= target_ts:
            best = item
    return best


# ────────────────────────────────────────
# 辅助：获取指标元信息（前端用）
# ────────────────────────────────────────

def get_indicator_meta() -> Dict[str, dict]:
    """返回所有内置指标的元信息，供前端渲染指标配置面板"""
    return BUILTIN_INDICATORS


# ════════════════════════════════════════════════════════════════
# 回归分析特征体系（28 个特征）
# ════════════════════════════════════════════════════════════════
#
# 基于 7 个基础指标 + OHLCV 原始数据，衍生出 23 个归一化特征，
# 用于回归分析引擎的相关性计算和分桶分析。
#
# 分 4 大类：趋势动量(13) / 波动风险(4) / 量能(3) / 跨标的(3, 含 funding_rate)
#
# 依赖顺序：基础指标 → 衍生特征 → 跨标的特征
# ════════════════════════════════════════════════════════════════

REGRESSION_FEATURES: Dict[str, dict] = {
    # ── 趋势 / 动量（12 个）──
    'rsi_14':              {'label': 'RSI(14)',         'category': 'trend_momentum', 'col': 'rsi_14'},
    'adx_14':              {'label': 'ADX(14)',         'category': 'trend_momentum', 'col': 'adx_14'},
    'di_spread':           {'label': 'DI差值',           'category': 'trend_momentum', 'col': 'di_spread'},
    'ema_trend_short':     {'label': 'EMA短趋势%',       'category': 'trend_momentum', 'col': 'ema_trend_short'},
    'ema_trend_long':      {'label': '价格vs EMA200%',   'category': 'trend_momentum', 'col': 'ema_trend_long'},
    'price_vs_ema50_pct':  {'label': '价格vs EMA50%',    'category': 'trend_momentum', 'col': 'price_vs_ema50_pct'},
    'ema15_slope_pct':     {'label': 'EMA15斜率%',       'category': 'trend_momentum', 'col': 'ema15_slope_pct'},
    'ema50_slope_pct':     {'label': 'EMA50斜率%',       'category': 'trend_momentum', 'col': 'ema50_slope_pct'},
    'rsi_roc':             {'label': 'RSI变化率',         'category': 'trend_momentum', 'col': 'rsi_roc'},
    'adx_roc':             {'label': 'ADX变化率',         'category': 'trend_momentum', 'col': 'adx_roc'},
    'macd_hist_norm':      {'label': 'MACD柱(归一化)',    'category': 'trend_momentum', 'col': 'macd_hist_norm'},
    'macd_cross_dist':     {'label': 'MACD金死叉距离',    'category': 'trend_momentum', 'col': 'macd_cross_dist'},
    'consecutive_candles': {'label': '连续阳/阴线数',     'category': 'trend_momentum', 'col': 'consecutive_candles'},
    # body_ratio_pct: 已移除（噪声高，信息量低）

    # ── 波动 / 风险（3 个）──
    'atr_pct':             {'label': 'ATR/价格%',        'category': 'volatility_risk', 'col': 'atr_pct'},
    'atr_roc_pct':         {'label': 'ATR变化率%',        'category': 'volatility_risk', 'col': 'atr_roc_pct'},
    'tr_ratio':            {'label': '真实波幅比',         'category': 'volatility_risk', 'col': 'tr_ratio'},
    'boll_position':       {'label': '布林位置(0-1)',     'category': 'volatility_risk', 'col': 'boll_position'},
    # boll_width_pct: 已移除（≈atr_pct 冗余）
    # boll_width_roc: 已移除（≈atr_roc_pct 冗余）
    # channel_position: 已移除（≈boll_position 冗余）
    # shadow_ratio: 已移除（噪声高，信息量低）

    # ── 量能（3 个）──
    'volume_ratio':        {'label': '成交量比',          'category': 'volume', 'col': 'volume_ratio'},
    'vol_price_divergence':{'label': '量价背离',          'category': 'volume', 'col': 'vol_price_divergence'},
    'obv_trend':           {'label': 'OBV趋势',         'category': 'volume', 'col': 'obv_trend'},
    # vol_roc: 已移除（≈volume_ratio 冗余）

    # ── 跨标的（3 个，仅 crypto）──
    'btc_return_pct':      {'label': 'BTC同期涨跌%',     'category': 'cross_asset', 'col': 'btc_return_pct'},
    'btc_correlation':     {'label': '与BTC相关性',       'category': 'cross_asset', 'col': 'btc_correlation'},
    'funding_rate':        {'label': '资金费率',          'category': 'cross_asset', 'col': 'funding_rate'},
}


# ────────────────────────────────────────
# 衍生特征计算函数（依赖基础指标已计算）
# ────────────────────────────────────────

def calc_ema_derived(df: pd.DataFrame, **kw) -> pd.DataFrame:
    """
    EMA 衍生特征（5 个）：
    - ema_trend_short:    (EMA15 - EMA50) / Close × 100
    - ema_trend_long:     (Close - EMA200) / EMA200 × 100
    - price_vs_ema50_pct: (Close - EMA50) / EMA50 × 100
    - ema15_slope_pct:    EMA15 近 3 根变化率
    - ema50_slope_pct:    EMA50 近 5 根变化率
    """
    close = df['close'].replace(0, np.nan)

    if 'ema_15' in df.columns and 'ema_50' in df.columns:
        df['ema_trend_short'] = (df['ema_15'] - df['ema_50']) / close * 100
        df['ema15_slope_pct'] = df['ema_15'].pct_change(3) * 100

    if 'ema_50' in df.columns:
        df['price_vs_ema50_pct'] = (df['close'] - df['ema_50']) / df['ema_50'].replace(0, np.nan) * 100
        df['ema50_slope_pct'] = df['ema_50'].pct_change(5) * 100

    if 'ema_200' in df.columns:
        df['ema_trend_long'] = (df['close'] - df['ema_200']) / df['ema_200'].replace(0, np.nan) * 100

    return df


def calc_boll_derived(df: pd.DataFrame, **kw) -> pd.DataFrame:
    """
    布林带衍生特征（1 个）：
    - boll_position:   (Close - Lower) / (Upper - Lower)
    """
    if 'boll_upper' not in df.columns:
        return df

    span_safe = (df['boll_upper'] - df['boll_lower']).replace(0, np.nan)
    df['boll_position'] = (df['close'] - df['boll_lower']) / span_safe

    return df


def calc_macd_derived(df: pd.DataFrame, **kw) -> pd.DataFrame:
    """
    MACD 衍生特征（2 个）：
    - macd_hist_norm:   MACD柱 / Close × 1000
    - macd_cross_dist:  距最近一次 DIF/DEA 交叉的根数（正=金叉后，负=死叉后）
    """
    if 'macd_dif' not in df.columns or 'macd_dea' not in df.columns:
        return df

    df['macd_hist_norm'] = df['macd_hist'] / df['close'].replace(0, np.nan) * 1000

    # 金死叉距离：DIF > DEA 为正（金叉后），DIF < DEA 为负（死叉后）
    above = df['macd_dif'] > df['macd_dea']
    cross_points = above.astype(int).diff().abs().fillna(0)  # 交叉点 = 1

    distances = np.zeros(len(df))
    last_cross_idx = -1
    last_was_golden = True
    for i in range(len(df)):
        if cross_points.iloc[i] == 1:
            last_cross_idx = i
            last_was_golden = above.iloc[i]
        if last_cross_idx >= 0:
            dist = i - last_cross_idx
            distances[i] = dist if last_was_golden else -dist
        else:
            distances[i] = np.nan
    df['macd_cross_dist'] = distances

    return df


def calc_rsi_derived(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    RSI 衍生特征（1 个）：
    - rsi_roc: RSI 近 3 根的差值（动量加速/减速）
    """
    col = f'rsi_{period}'
    if col in df.columns:
        df['rsi_roc'] = df[col].diff(3)
    return df


def calc_atr_derived(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    ATR 衍生特征（3 个）：
    - atr_pct:     ATR / Close × 100
    - atr_roc_pct: ATR 近 5 根的变化率
    - tr_ratio:    当根 TR / ATR（波动突变检测）
    """
    col = f'atr_{period}'
    if col not in df.columns:
        return df

    atr = df[col]
    atr_safe = atr.replace(0, np.nan)

    df['atr_pct'] = atr / df['close'].replace(0, np.nan) * 100
    df['atr_roc_pct'] = atr.pct_change(5) * 100

    # 当根 True Range
    high, low, prev_close = df['high'], df['low'], df['close'].shift(1)
    tr = pd.concat([
        (high - low),
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    df['tr_ratio'] = tr / atr_safe

    return df


def calc_adx_derived(df: pd.DataFrame, period: int = 14, **kw) -> pd.DataFrame:
    """
    ADX 衍生特征（2 个）：
    - di_spread: +DI - -DI（方向力度净值）
    - adx_roc:   ADX 近 5 根的差值（趋势加强/减弱）
    """
    plus_col = f'di_plus_{period}'
    minus_col = f'di_minus_{period}'
    adx_col = f'adx_{period}'

    if plus_col in df.columns and minus_col in df.columns:
        df['di_spread'] = df[plus_col] - df[minus_col]

    if adx_col in df.columns:
        df['adx_roc'] = df[adx_col].diff(5)

    return df


def calc_vol_derived(df: pd.DataFrame, **kw) -> pd.DataFrame:
    """
    量能衍生特征（3 个）：
    - volume_ratio:        Vol / VolMA20
    - vol_price_divergence: 量价背离信号（-1/0/+1）
    - obv_trend:           OBV 的 EMA20 斜率
    """
    vol = df['vol']

    # 成交量比（使用基础 vol_ma_20）
    if 'vol_ma_20' in df.columns:
        df['volume_ratio'] = vol / df['vol_ma_20'].replace(0, np.nan)

    # 量价背离：10 根窗口内，价格创新高但量缩 = -1，价格创新低但量增 = +1
    lookback = 10
    price_roc = df['close'].pct_change(lookback)
    vol_roc_10 = vol.rolling(lookback).mean().pct_change(lookback)
    div = pd.Series(0.0, index=df.index)
    div[(price_roc > 0) & (vol_roc_10 < -0.05)] = -1.0   # 价升量缩 → 看空背离
    div[(price_roc < 0) & (vol_roc_10 > 0.05)] = 1.0     # 价跌量增 → 看多背离
    df['vol_price_divergence'] = div

    # OBV 趋势：OBV 的 EMA20 近 5 根斜率
    sign = np.where(df['close'] > df['close'].shift(1), 1,
                    np.where(df['close'] < df['close'].shift(1), -1, 0))
    obv = pd.Series((sign * vol.values).cumsum(), index=df.index, dtype=float)
    obv_ema = _ema(obv, 20)
    df['obv_trend'] = obv_ema.pct_change(5) * 100

    return df


def calc_candle_features(df: pd.DataFrame, **kw) -> pd.DataFrame:
    """
    K 线形态特征（1 个）：
    - consecutive_candles: 连续阳/阴线计数（正=阳线，负=阴线）
    """
    # 连续阳/阴线（向量化）
    bullish = (df['close'] >= df['open']).astype(int)
    change = bullish.diff().ne(0).cumsum()
    counts_raw = bullish.groupby(change).cumcount() + 1
    df['consecutive_candles'] = np.where(bullish == 1, counts_raw, -counts_raw)

    return df


def calc_btc_features(df: pd.DataFrame, btc_close: pd.Series = None, **kw) -> pd.DataFrame:
    """
    跨标的特征（2 个，仅 crypto）：
    - btc_return_pct:  BTC 同期涨跌百分比
    - btc_correlation: 近 20 根与 BTC 的 rolling 相关系数

    Parameters
    ----------
    btc_close : pd.Series
        BTC 收盘价，必须与 df 的 index 对齐（同 ts 排序）
    """
    if btc_close is None or btc_close.empty:
        return df

    # 确保长度对齐（截断或填充）
    btc = btc_close.reindex(df.index)

    df['btc_return_pct'] = btc.pct_change() * 100
    df['btc_correlation'] = (
        df['close'].pct_change()
        .rolling(20, min_periods=10)
        .corr(btc.pct_change())
    )
    return df


def calc_funding_rate_feature(df: pd.DataFrame, funding_data: list = None, **kw) -> pd.DataFrame:
    """
    资金费率特征（1 个，仅 crypto 永续合约）。

    funding_data 为 [{ ts, funding_rate }, ...] 列表（8h 频率）。
    使用 merge_asof 将最近一次 funding rate 匹配到每根 K 线。

    Parameters
    ----------
    funding_data : list of dict
        每个 dict 包含 ts(ms) 和 funding_rate
    """
    if not funding_data:
        df['funding_rate'] = np.nan
        return df

    fr_df = pd.DataFrame(funding_data).sort_values('ts').reset_index(drop=True)
    fr_df['ts'] = fr_df['ts'].astype(int)

    # 确保 df 有 int 类型的 ts
    df_ts = df['ts'].astype(int) if 'ts' in df.columns else df.index

    # merge_asof：每根 K 线匹配其之前最近的 funding rate
    df_sorted = df.sort_values('ts').reset_index(drop=True) if 'ts' in df.columns else df.reset_index(drop=True)
    merged = pd.merge_asof(
        df_sorted[['ts']],
        fr_df,
        on='ts',
        direction='backward',
    )
    df['funding_rate'] = merged['funding_rate'].values

    return df


# ────────────────────────────────────────
# 回归分析：一键计算全部特征
# ────────────────────────────────────────

def compute_regression_features(
    df: pd.DataFrame,
    btc_close: pd.Series = None,
    funding_data: list = None,
) -> pd.DataFrame:
    """
    计算回归分析所需的全部特征（22 + funding_rate = 23）。

    调用顺序：
      1. 基础指标（EMA/BOLL/MACD/RSI/ATR/VolMA/ADX）
      2. 衍生特征（趋势动量/波动风险/量能/K线形态）
      3. 跨标的特征（BTC 相关 + funding rate，可选）

    Parameters
    ----------
    df : pd.DataFrame
        K 线数据，至少包含列: ts, open, high, low, close, vol
    btc_close : pd.Series, optional
        BTC 收盘价序列（index 与 df 对齐），用于跨标的特征
    funding_data : list of dict, optional
        Funding rate 数据 [{ ts, funding_rate }, ...]，用于资金费率特征

    Returns
    -------
    pd.DataFrame
        原始数据 + 全部特征列
    """
    # 确保数据类型
    for col in ['open', 'high', 'low', 'close', 'vol']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    # Phase 1：全部基础指标（默认参数）
    for ind_key, meta in BUILTIN_INDICATORS.items():
        calc_fn = _CALC_MAP.get(ind_key)
        if calc_fn:
            calc_fn(df, **meta['default_params'])

    # Phase 2：衍生特征（有依赖顺序）
    calc_ema_derived(df)
    calc_boll_derived(df)
    calc_macd_derived(df)
    calc_rsi_derived(df)
    calc_atr_derived(df)
    calc_adx_derived(df)
    calc_vol_derived(df)
    calc_candle_features(df)

    # Phase 3：跨标的特征
    if btc_close is not None:
        calc_btc_features(df, btc_close)

    # Phase 4：资金费率特征
    calc_funding_rate_feature(df, funding_data)

    return df


def get_regression_feature_meta() -> Dict[str, dict]:
    """返回全部回归特征的元信息（v2: 22 个），供前端渲染热力图"""
    return REGRESSION_FEATURES
