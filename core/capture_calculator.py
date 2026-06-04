"""灰雾 — 策略趋势捕捉率计算器（机会宇宙 L1）

衡量策略对趋势机会的捕捉能力：
  趋势段列表 + 交易记录 → 捕捉率 / 捕捉深度 / 误信号率 / 未捕捉段

数据源：trend_detector.detect_trends() + cache.cached_decisions()
消费者：blueprints/kline.py (/api/kline/capture)
"""

from core.utils import dt_to_utc_ms


def calculate_capture(
    trend_segments: list[dict],
    decisions: list[dict],
    capturable_direction: str = 'both',
    source_tz=None,
) -> dict:
    """计算策略对趋势段的捕捉率。

    Parameters
    ----------
    trend_segments : list[dict]
        来自 detect_trends() 的趋势段列表，每项含 start_ts, end_ts, direction, amplitude 等。
    decisions : list[dict]
        来自 cached_decisions() 的决策列表，每项含 entry_time, exit_time, entries, exits 等。
    capturable_direction : str
        'up' | 'down' | 'both'。做多策略传 'up'，分母只算上涨段。
    source_tz : timezone, optional
        策略交易时间的源时区（用于 datetime → UTC ms 转换）。

    Returns
    -------
    dict
        包含 capture_rate, capture_depth, false_signal_ratio 等指标。
    """
    if not trend_segments:
        return _empty_result()

    # ── 1. 按方向过滤可捕捉的趋势段 ──
    if capturable_direction == 'both':
        capturable = trend_segments
    else:
        capturable = [s for s in trend_segments if s['direction'] == capturable_direction]

    if not capturable:
        return _empty_result()

    # ── 2. 将 decisions 转为 (entry_ts_ms, exit_ts_ms) 区间 ──
    decision_intervals = []
    for d in decisions:
        entry_time = d.get('entry_time')
        exit_time = d.get('exit_time')
        if entry_time is None or exit_time is None:
            continue
        entry_ms = dt_to_utc_ms(entry_time, source_tz=source_tz) if source_tz else dt_to_utc_ms(entry_time)
        exit_ms = dt_to_utc_ms(exit_time, source_tz=source_tz) if source_tz else dt_to_utc_ms(exit_time)
        decision_intervals.append({
            'entry_ts': entry_ms,
            'exit_ts': exit_ms,
            'decision_id': d.get('decision_id'),
            'is_win': bool(d.get('is_win', False)),
            'pnl_pct': float(d.get('pnl_pct', 0)),
        })

    if not decision_intervals:
        return {
            'capture_rate': 0.0,
            'capture_depth': 0.0,
            'false_signal_ratio': 0.0,
            'total_segments': len(capturable),
            'captured_segments': 0,
            'missed_segments': capturable,
            'total_decisions': 0,
            'matched_decisions': 0,
            'unmatched_decisions': 0,
            'matched_details': [],
        }

    # ── 3. 匹配：每个趋势段是否被至少一个 decision 覆盖 ──
    captured_indices = set()
    matched_decision_ids = set()
    matched_details = []

    for seg_idx, seg in enumerate(capturable):
        seg_start = seg['start_ts']
        seg_end = seg['end_ts']

        for di in decision_intervals:
            # 重叠检测
            overlap_start = max(di['entry_ts'], seg_start)
            overlap_end = min(di['exit_ts'], seg_end)
            if overlap_start >= overlap_end:
                continue

            # 命中
            captured_indices.add(seg_idx)
            matched_decision_ids.add(di['decision_id'])

            # 计算捕捉深度：重叠区间占趋势段总区间的比例
            seg_duration = seg_end - seg_start
            overlap_duration = overlap_end - overlap_start
            overlap_ratio = overlap_duration / seg_duration if seg_duration > 0 else 0

            matched_details.append({
                'segment_start_ts': seg_start,
                'segment_end_ts': seg_end,
                'segment_direction': seg['direction'],
                'segment_amplitude': seg['amplitude'],
                'decision_id': di['decision_id'],
                'overlap_ratio': round(overlap_ratio, 4),
                'decision_is_win': di['is_win'],
                'decision_pnl_pct': di['pnl_pct'],
            })

    # ── 4. 汇总指标 ──
    captured_count = len(captured_indices)
    total_segments = len(capturable)
    capture_rate = captured_count / total_segments * 100 if total_segments > 0 else 0

    # 捕捉深度：所有命中段中 overlap_ratio 的平均值
    if matched_details:
        # 每个趋势段取最大 overlap_ratio（可能被多个 decision 覆盖）
        seg_best_overlap = {}
        for md in matched_details:
            key = (md['segment_start_ts'], md['segment_end_ts'])
            seg_best_overlap[key] = max(seg_best_overlap.get(key, 0), md['overlap_ratio'])
        capture_depth = sum(seg_best_overlap.values()) / len(seg_best_overlap) * 100
    else:
        capture_depth = 0.0

    # 误信号率：未命中任何趋势段的 decision 占比
    total_decisions = len(decision_intervals)
    matched_dec_count = len(matched_decision_ids)
    unmatched_dec_count = total_decisions - matched_dec_count
    false_signal_ratio = unmatched_dec_count / total_decisions * 100 if total_decisions > 0 else 0

    # 未捕捉段
    missed = [capturable[i] for i in range(total_segments) if i not in captured_indices]

    return {
        'capture_rate': round(capture_rate, 2),
        'capture_depth': round(capture_depth, 2),
        'false_signal_ratio': round(false_signal_ratio, 2),
        'total_segments': total_segments,
        'captured_segments': captured_count,
        'missed_segments': missed,
        'total_decisions': total_decisions,
        'matched_decisions': matched_dec_count,
        'unmatched_decisions': unmatched_dec_count,
        'matched_details': matched_details,
    }


def _empty_result() -> dict:
    return {
        'capture_rate': 0.0,
        'capture_depth': 0.0,
        'false_signal_ratio': 0.0,
        'total_segments': 0,
        'captured_segments': 0,
        'missed_segments': [],
        'total_decisions': 0,
        'matched_decisions': 0,
        'unmatched_decisions': 0,
        'matched_details': [],
    }
