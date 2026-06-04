"""灰雾 — 趋势段检测引擎（机会宇宙 L0）

基于 zigzag 变体算法识别历史趋势机会：
  局部极值点交替 → 幅度 + 时长双重过滤 → 趋势段列表

数据源：kline_cache.query_candles()
消费者：blueprints/kline.py (/api/kline/trends, /api/kline/capture, /api/kline/opportunity-stats)
"""

import numpy as np

# ── 时间级别默认参数 ──────────────────────────────────────────────
# zigzag_window: 局部极值检测窗口（单侧根数）
# min_amplitude: 最小趋势幅度 (%)
# min_duration:  最小趋势时长（根数）

TIMEFRAME_DEFAULTS = {
    '5m':  {'zigzag_window': 36, 'min_amplitude': 8.0,  'min_duration': 72, 'merge_threshold': 60},
    '15m': {'zigzag_window': 24, 'min_amplitude': 10.0, 'min_duration': 48, 'merge_threshold': 60},
    '1H':  {'zigzag_window': 12, 'min_amplitude': 10.0, 'min_duration': 36, 'merge_threshold': 60},
    '4H':  {'zigzag_window': 18, 'min_amplitude': 10.0, 'min_duration': 18, 'merge_threshold': 60},
    '1D':  {'zigzag_window': 5,  'min_amplitude': 15.0, 'min_duration': 5,  'merge_threshold': 60},
    '1W':  {'zigzag_window': 3,  'min_amplitude': 20.0, 'min_duration': 3,  'merge_threshold': 60},
    '1M':  {'zigzag_window': 2,  'min_amplitude': 25.0, 'min_duration': 2,  'merge_threshold': 60},
}

# 时间级别 → 毫秒（用于 duration_days 计算）
_TF_APPROX_MS = {
    '5m': 5 * 60_000, '15m': 15 * 60_000, '1H': 3_600_000,
    '4H': 4 * 3_600_000, '1D': 86_400_000, '1W': 7 * 86_400_000,
    '1M': 30 * 86_400_000,
}

_MS_PER_DAY = 86_400_000


def get_timeframe_defaults(timeframe: str) -> dict:
    """返回指定时间级别的默认检测参数。未知级别回退到 4H。"""
    return dict(TIMEFRAME_DEFAULTS.get(timeframe, TIMEFRAME_DEFAULTS['4H']))


def detect_trends(
    candles: list[dict],
    min_amplitude: float = 10.0,
    min_duration: int = 18,
    direction: str = 'both',
    zigzag_window: int = 5,
    merge_threshold: float = 40.0,
) -> list[dict]:
    """检测趋势段。

    Parameters
    ----------
    candles : list[dict]
        K 线数据，每项至少含 {ts, open, high, low, close}，按 ts 升序。
    min_amplitude : float
        最小趋势幅度百分比，如 10.0 表示 10%。
    min_duration : int
        最小趋势持续根数。
    direction : str
        'up' | 'down' | 'both'
    zigzag_window : int
        局部极值检测窗口（单侧根数）。
    merge_threshold : float
        同向合并阈值百分比（0-100）。两个同方向段之间夹一个反向段，
        若反向段幅度 < 前后两段较小者的此比例，则三段合并为一个大趋势段。
        设为 0 禁用合并。

    Returns
    -------
    list[dict]
        趋势段列表，按 start_ts 升序。
    """
    if not candles or len(candles) < 3:
        return []

    # ── 1. 提取价格数组 ──
    n = len(candles)
    highs = np.array([c['high'] for c in candles], dtype=np.float64)
    lows = np.array([c['low'] for c in candles], dtype=np.float64)
    timestamps = [c['ts'] for c in candles]

    # ── 2. 标记局部极值 ──
    local_maxima = _find_local_extrema(highs, zigzag_window, mode='max')
    local_minima = _find_local_extrema(lows, zigzag_window, mode='min')

    # ── 3. 合并并强制交替 ──
    pivots = _alternate_pivots(local_maxima, local_minima, highs, lows)

    if len(pivots) < 2:
        return []

    # ── 4. 构建所有原始趋势段（不过滤）──
    raw_segments = []
    for i in range(len(pivots) - 1):
        idx_a, type_a = pivots[i]
        idx_b, type_b = pivots[i + 1]

        duration_bars = idx_b - idx_a

        if type_a == 'low' and type_b == 'high':
            seg_direction = 'up'
            trough_price = lows[idx_a]
            peak_price = highs[idx_b]
            start_price = trough_price
            end_price = peak_price
        else:
            seg_direction = 'down'
            peak_price = highs[idx_a]
            trough_price = lows[idx_b]
            start_price = peak_price
            end_price = trough_price

        if trough_price <= 0:
            continue

        amplitude = abs(peak_price - trough_price) / trough_price * 100
        start_ts = timestamps[idx_a]
        end_ts = timestamps[idx_b]
        duration_days = (end_ts - start_ts) / _MS_PER_DAY

        raw_segments.append({
            'start_ts': start_ts,
            'end_ts': end_ts,
            'direction': seg_direction,
            'amplitude': round(amplitude, 2),
            'duration_bars': duration_bars,
            'duration_days': round(duration_days, 1),
            'peak_price': round(peak_price, 6),
            'trough_price': round(trough_price, 6),
            'start_price': round(start_price, 6),
            'end_price': round(end_price, 6),
        })

    # ── 5. 同向合并（在过滤前执行，解决碎片化问题）──
    if merge_threshold > 0 and len(raw_segments) >= 3:
        raw_segments = _merge_same_direction(raw_segments, merge_threshold)

    # ── 6. 幅度 + 时长 + 方向过滤 ──
    segments = []
    for seg in raw_segments:
        if seg['amplitude'] < min_amplitude:
            continue
        if seg['duration_bars'] < min_duration:
            continue
        if direction != 'both' and seg['direction'] != direction:
            continue
        segments.append(seg)

    return segments


# ── 内部函数 ──────────────────────────────────────────────────────


def _merge_same_direction(segments: list[dict], threshold_pct: float) -> list[dict]:
    """同向合并后处理器。

    扫描连续三个段 [A, B, C]，若 A 和 C 同方向、B 反方向，
    且 B 的幅度 < min(A.amplitude, C.amplitude) × threshold_pct/100，
    则合并为一个大趋势段。

    合并后的段：
    - start_ts = A.start_ts, end_ts = C.end_ts
    - peak/trough 从 A 和 C 的 peak/trough 中取极值
    - amplitude 从合并后的 peak/trough 重算
    - duration 从首段 start 到末段 end

    迭代执行直到无更多可合并的段。
    """
    threshold = threshold_pct / 100.0
    changed = True
    while changed:
        changed = False
        merged = []
        i = 0
        while i < len(segments):
            if i + 2 < len(segments):
                a, b, c = segments[i], segments[i + 1], segments[i + 2]
                # 条件：A 和 C 同方向，B 反方向，B 幅度足够小
                if (a['direction'] == c['direction']
                        and b['direction'] != a['direction']
                        and b['amplitude'] < min(a['amplitude'], c['amplitude']) * threshold):
                    # 合并 A + B + C 为一个段
                    peak = max(a['peak_price'], c['peak_price'])
                    trough = min(a['trough_price'], c['trough_price'])
                    amplitude = abs(peak - trough) / trough * 100 if trough > 0 else 0
                    duration_days = (c['end_ts'] - a['start_ts']) / _MS_PER_DAY
                    duration_bars = a['duration_bars'] + b['duration_bars'] + c['duration_bars']
                    if a['direction'] == 'up':
                        start_price, end_price = trough, peak
                    else:
                        start_price, end_price = peak, trough
                    merged.append({
                        'start_ts': a['start_ts'],
                        'end_ts': c['end_ts'],
                        'direction': a['direction'],
                        'amplitude': round(amplitude, 2),
                        'duration_bars': duration_bars,
                        'duration_days': round(duration_days, 1),
                        'peak_price': round(peak, 6),
                        'trough_price': round(trough, 6),
                        'start_price': round(start_price, 6),
                        'end_price': round(end_price, 6),
                    })
                    i += 3  # 跳过已合并的三段
                    changed = True
                    continue
            merged.append(segments[i])
            i += 1
        segments = merged

    return segments


def _find_local_extrema(
    prices: np.ndarray,
    window: int,
    mode: str,
) -> list[int]:
    """找局部极值点索引。

    对每个位置 i，检查 prices[i] 是否为 [i-window, i+window] 范围内的
    最大值（mode='max'）或最小值（mode='min'）。

    边界处理：窗口自动截断到数组边界。
    """
    n = len(prices)
    if n == 0:
        return []

    result = []
    for i in range(n):
        lo = max(0, i - window)
        hi = min(n, i + window + 1)
        window_slice = prices[lo:hi]

        if mode == 'max':
            if prices[i] == np.max(window_slice):
                result.append(i)
        else:
            if prices[i] == np.min(window_slice):
                result.append(i)

    return result


def _alternate_pivots(
    maxima: list[int],
    minima: list[int],
    highs: np.ndarray,
    lows: np.ndarray,
) -> list[tuple]:
    """合并极值点并强制交替。

    将 maxima（高点）和 minima（低点）合并为时间序列，
    强制交替出现。连续同类型取更极端的那个。

    Returns
    -------
    list[tuple]
        [(index, 'high'|'low'), ...] 按索引升序。
    """
    # 合并为 (index, type) 列表
    combined = [(idx, 'high') for idx in maxima] + [(idx, 'low') for idx in minima]
    combined.sort(key=lambda x: x[0])

    if not combined:
        return []

    # 强制交替
    alternated = [combined[0]]
    for i in range(1, len(combined)):
        idx, ptype = combined[i]
        last_idx, last_type = alternated[-1]

        if ptype == last_type:
            # 同类型：保留更极端的
            if ptype == 'high':
                if highs[idx] >= highs[last_idx]:
                    alternated[-1] = (idx, ptype)
            else:
                if lows[idx] <= lows[last_idx]:
                    alternated[-1] = (idx, ptype)
        else:
            alternated.append((idx, ptype))

    return alternated
