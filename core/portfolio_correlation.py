"""组合画像 —— 策略间相关性与互补深度分析

将 kline.html 前端 JS 的 computeDailyReturnCorrelation / computeStrategyComparison
忠实移植为 Python 后端版本，供组合画像 Tab 渲染组合级结论。

性能优化：
  - intervals 每策略只构建 1 次，配对时复用
  - 日频收益每策略只计算 1 次 dict，配对时 O(days) 合并
  - 重叠检测用排序双指针 O(n+m+k) 替代暴力 O(n*m)
"""

import math
from collections import defaultdict
from itertools import combinations


# ======================== 工具函数 ========================

def _build_intervals(decisions):
    """将 identify_decisions() 输出的 decision 列表转为持仓区间列表。"""
    intervals = []
    for d in decisions:
        et = d.get('entry_time')
        xt = d.get('exit_time')
        if et is None or xt is None:
            continue
        start_ts = et.timestamp()
        end_ts = xt.timestamp()
        if end_ts <= start_ts:
            continue
        intervals.append({
            'start_ts': start_ts,
            'end_ts': end_ts,
            'pnl': float(d.get('total_pnl_usdt', 0)),
            'pnl_pct': float(d.get('pnl_pct', 0)),
            'is_win': d.get('total_pnl_usdt', 0) >= 0,
        })
    return sorted(intervals, key=lambda x: x['start_ts'])


def _fmt_duration(seconds):
    """格式化时长为可读字符串。"""
    hours = seconds / 3600
    if hours < 1:
        return f'{seconds / 60:.0f}分钟'
    if hours < 48:
        return f'{hours:.1f}小时'
    return f'{hours / 24:.1f}天'


# ======================== 排序双指针重叠检测 ========================

def _find_overlaps(sorted_a, sorted_b):
    """
    高效查找两个已排序区间列表中所有重叠对。
    前提：同策略内区间不互相重叠，且按 start_ts 升序（end_ts 也自然升序）。
    复杂度 O(n + m + k)，k 为重叠对数量。
    """
    if not sorted_a or not sorted_b:
        return []
    pairs = []
    j_lo = 0
    len_b = len(sorted_b)
    for a in sorted_a:
        a_start = a['start_ts']
        a_end = a['end_ts']
        # 跳过已经结束的 b
        while j_lo < len_b and sorted_b[j_lo]['end_ts'] <= a_start:
            j_lo += 1
        # 从 j_lo 开始扫描，直到 b.start >= a.end
        j = j_lo
        while j < len_b and sorted_b[j]['start_ts'] < a_end:
            pairs.append((a, sorted_b[j]))
            j += 1
    return pairs


# ======================== 日频收益预计算 ========================

_DAY = 86400


def _precompute_daily_returns(intervals):
    """
    将区间列表的 pnl_pct 按比例分配到日历日。
    返回 {day_ts: return_value} 字典。
    每策略只需调用 1 次。
    """
    daily = defaultdict(float)
    for iv in intervals:
        dur = iv['end_ts'] - iv['start_ts']
        if dur <= 0:
            continue
        pnl_pct = iv['pnl_pct']
        # 遍历该区间覆盖的每一天
        d = (iv['start_ts'] // _DAY) * _DAY
        iv_end = iv['end_ts']
        while d < iv_end:
            d_end = d + _DAY
            ov = min(iv_end, d_end) - max(iv['start_ts'], d)
            if ov > 0:
                daily[d] += pnl_pct * (ov / dur)
            d += _DAY
    return daily


def _correlate_daily(daily_a, daily_b):
    """
    根据两个预计算的日频收益字典计算 Pearson 相关系数。
    """
    all_days = set(daily_a.keys()) | set(daily_b.keys())
    arr_a, arr_b = [], []
    for d in all_days:
        ra = daily_a.get(d, 0.0)
        rb = daily_b.get(d, 0.0)
        if ra != 0 or rb != 0:
            arr_a.append(ra)
            arr_b.append(rb)

    n = len(arr_a)
    if n < 5:
        return {'corr': None, 'active_days': n}

    sum_a = sum_b = sum_ab = sum_a2 = sum_b2 = 0.0
    for i in range(n):
        a, b = arr_a[i], arr_b[i]
        sum_a += a
        sum_b += b
        sum_ab += a * b
        sum_a2 += a * a
        sum_b2 += b * b

    denom = math.sqrt((n * sum_a2 - sum_a ** 2) * (n * sum_b2 - sum_b ** 2))
    corr = (n * sum_ab - sum_a * sum_b) / denom if denom > 0 else 0.0
    return {'corr': round(corr, 4), 'active_days': n}


# ======================== 配对比较（优化版） ========================

def _pairwise_comparison(int_a, int_b, daily_a, daily_b, name_a, name_b):
    """
    计算两策略完整配对指标。
    接收预构建的 intervals 和预计算的 daily_returns，避免重复计算。
    使用双指针重叠检测，替代 O(n*m) 暴力循环。
    """
    if not int_a or not int_b:
        return None

    total_a = sum(i['end_ts'] - i['start_ts'] for i in int_a)
    total_b = sum(i['end_ts'] - i['start_ts'] for i in int_b)

    # ---- 一次性查找所有重叠对 ----
    overlap_pairs = _find_overlaps(int_a, int_b)

    # 1. 持仓时间重叠 + 2. 同向胜负率（单次遍历）
    overlap_time = 0.0
    concurrent_pairs = 0
    same_dir = 0
    for a, b in overlap_pairs:
        s = max(a['start_ts'], b['start_ts'])
        e = min(a['end_ts'], b['end_ts'])
        overlap_time += (e - s)
        concurrent_pairs += 1
        if a['is_win'] == b['is_win']:
            same_dir += 1

    min_total = min(total_a, total_b)
    overlap_rate = overlap_time / min_total * 100 if min_total > 0 else 0
    same_dir_rate = same_dir / concurrent_pairs * 100 if concurrent_pairs > 0 else 0

    # 3. 持仓独立率
    b_solo_time = total_b - overlap_time
    complement_rate = b_solo_time / total_b * 100 if total_b > 0 else 0

    # 4. 对冲胜率 + 5. 回撤填补率
    # 只需查找 a_losses 与 int_b 的重叠
    a_losses = [i for i in int_a if not i['is_win']]
    loss_overlaps = _find_overlaps(a_losses, int_b)

    hedge_count = 0
    hedge_total = 0
    a_loss_overlap_pct = 0.0
    b_gain_pct = 0.0
    # 按 a 的 id 分组，统计每个 loss 是否有 overlap
    loss_has_overlap = set()  # 存 a 的 id(内存地址) 标记
    for a, b in loss_overlaps:
        loss_has_overlap.add(id(a))
        hedge_total += 1
        if b['is_win']:
            hedge_count += 1
        # 回撤填补
        if b['pnl_pct'] > 0:
            s = max(a['start_ts'], b['start_ts'])
            e = min(a['end_ts'], b['end_ts'])
            b_dur = b['end_ts'] - b['start_ts']
            b_gain_pct += b['pnl_pct'] * ((e - s) / b_dur) if b_dur > 0 else 0

    hedged_loss_count = len(loss_has_overlap)
    for a in a_losses:
        if id(a) in loss_has_overlap:
            a_loss_overlap_pct += abs(a['pnl_pct'])

    hedge_rate = hedge_count / hedge_total * 100 if hedge_total > 0 else 0
    drawdown_offset = b_gain_pct / a_loss_overlap_pct * 100 if a_loss_overlap_pct > 0 else 0

    # 6. 最大连亏
    def max_consec_loss(arr):
        m = c = 0
        for i in arr:
            if not i['is_win']:
                c += 1
                if c > m:
                    m = c
            else:
                c = 0
        return m

    mc_a = max_consec_loss(int_a)
    combined = sorted(int_a + int_b, key=lambda x: x['start_ts'])
    mc_combined = max_consec_loss(combined)

    # 7. 平均持仓时长 & 周期比
    avg_dur_a = total_a / len(int_a) if int_a else 0
    avg_dur_b = total_b / len(int_b) if int_b else 0
    dur_min = min(avg_dur_a, avg_dur_b)
    dur_ratio = (max(avg_dur_a, avg_dur_b) / dur_min) if dur_min > 0 else 0
    large_dur_gap = dur_ratio > 10

    # 8. 日频收益相关性（使用预计算的 daily dict）
    corr_result = _correlate_daily(daily_a, daily_b)

    # 9. 收益 & 胜率
    pnl_a = sum(i['pnl'] for i in int_a)
    pnl_b = sum(i['pnl'] for i in int_b)
    win_a = sum(1 for i in int_a if i['is_win'])
    win_b = sum(1 for i in int_b if i['is_win'])

    result = {
        'main_name': name_a, 'aux_name': name_b,
        'count_a': len(int_a), 'count_b': len(int_b),
        'overlap_rate': round(overlap_rate, 1),
        'same_dir_rate': round(same_dir_rate, 1),
        'concurrent_pairs': concurrent_pairs,
        'complement_rate': round(complement_rate, 1),
        'hedge_rate': round(hedge_rate, 1),
        'hedge_total': hedge_total,
        'drawdown_offset': round(drawdown_offset, 1),
        'hedged_loss_count': hedged_loss_count,
        'total_loss_count': len(a_losses),
        'pnl_a': round(pnl_a, 2), 'pnl_b': round(pnl_b, 2),
        'combined_pnl': round(pnl_a + pnl_b, 2),
        'win_rate_a': round(win_a / len(int_a) * 100, 1) if int_a else 0,
        'win_rate_b': round(win_b / len(int_b) * 100, 1) if int_b else 0,
        'mc_a': mc_a, 'mc_combined': mc_combined,
        'avg_dur_a': round(avg_dur_a, 1),
        'avg_dur_b': round(avg_dur_b, 1),
        'avg_dur_a_label': _fmt_duration(avg_dur_a),
        'avg_dur_b_label': _fmt_duration(avg_dur_b),
        'dur_ratio': round(dur_ratio, 1),
        'large_dur_gap': large_dur_gap,
        'daily_corr': corr_result['corr'],
        'active_days': corr_result['active_days'],
    }

    # 10. 深度诊断
    result['depth_diagnosis'] = _depth_diagnosis(result)
    return result


# ======================== 深度诊断 ========================

def _depth_diagnosis(r):
    """
    四象限互补深度诊断。
    忠实移植自 kline.html buildConclusion() 的深度诊断逻辑。
    """
    logic_similar = False
    signals = []

    if r['daily_corr'] is not None and r['daily_corr'] > 0.3:
        logic_similar = True
        signals.append(f"日频相关性 {r['daily_corr']:.2f}")

    # 跨周期时提高同向率门槛
    threshold = 80 if r['large_dur_gap'] else 65
    if r['concurrent_pairs'] >= 5 and r['same_dir_rate'] > threshold:
        logic_similar = True
        signals.append(f"同向胜负率 {r['same_dir_rate']:.0f}%")

    time_indep = r['complement_rate'] > 50
    has_enough = r['daily_corr'] is not None or r['concurrent_pairs'] >= 5

    if not has_enough:
        return {'label': None, 'color': '#6b7280', 'description': '数据不足', 'has_enough_data': False}

    signal_str = '、'.join(signals) if signals else ''
    indep_str = f"{r['complement_rate']:.0f}%"

    if not logic_similar and time_indep:
        return {
            'label': '深度互补', 'color': '#059669', 'has_enough_data': True,
            'description': f'两策略收益方向独立，且持仓时间错开（独立率 {indep_str}），既分散了入场时机风险，也分散了市场状态风险。',
        }
    elif not logic_similar and not time_indep:
        return {
            'label': '逻辑分散', 'color': '#3b82f6', 'has_enough_data': True,
            'description': f'策略逻辑不同（收益方向独立），但持仓时间较为重合（独立率 {indep_str}），存在同期仓位集中风险。',
        }
    elif logic_similar and time_indep:
        return {
            'label': '时间互补', 'color': '#d97706', 'has_enough_data': True,
            'description': f'两策略时间上错开（独立率 {indep_str}），但 {signal_str} 表明底层逻辑相似——当共同不利行情出现时，两者可能同时失效，尾部风险增加。',
        }
    else:
        return {
            'label': '策略冗余', 'color': '#dc2626', 'has_enough_data': True,
            'description': f'策略逻辑趋同（{signal_str}）且持仓时间高度重叠（独立率 {indep_str}），本质是重复下注，建议替换为不同逻辑类型的策略。',
        }


# ======================== 组合级汇总 ========================

def compute_portfolio_correlation(strategies_info, decisions_map):
    """
    计算组合内所有策略两两配对的相关性与互补深度。

    性能：intervals 和 daily_returns 每策略只构建/计算 1 次，
    配对用双指针 O(n+m+k) 重叠检测替代 O(n*m) 暴力循环。
    """
    # 1) 每策略构建 intervals + 预计算 daily_returns（各一次）
    valid = []
    for s in strategies_info:
        sid = s['id']
        decs = decisions_map.get(sid, [])
        if not decs:
            continue
        ivs = _build_intervals(decs)
        if not ivs:
            continue
        daily = _precompute_daily_returns(ivs)
        valid.append({
            'id': sid, 'name': s['name'],
            'intervals': ivs, 'daily': daily,
        })

    if len(valid) < 2:
        return None

    names = [v['name'] for v in valid]
    ids = [v['id'] for v in valid]
    n = len(valid)

    # 初始化相关性矩阵
    matrix = [[None] * n for _ in range(n)]
    for i in range(n):
        matrix[i][i] = 1.0

    # 2) 所有配对（复用预计算数据）
    pairwise = []
    for i, j in combinations(range(n), 2):
        r = _pairwise_comparison(
            valid[i]['intervals'], valid[j]['intervals'],
            valid[i]['daily'], valid[j]['daily'],
            valid[i]['name'], valid[j]['name'],
        )
        if r is None:
            continue
        pairwise.append(r)
        matrix[i][j] = r['daily_corr']
        matrix[j][i] = r['daily_corr']

    # ---- 组合汇总 ----
    type_dist = {'深度互补': 0, '逻辑分散': 0, '时间互补': 0, '策略冗余': 0}
    type_scores_map = {'深度互补': 100, '逻辑分散': 70, '时间互补': 40, '策略冗余': 10}
    scored_pairs = []
    corr_values = []

    for p in pairwise:
        diag = p.get('depth_diagnosis', {})
        label = diag.get('label')
        if label and label in type_dist:
            type_dist[label] += 1
            scored_pairs.append(type_scores_map[label])
        if p['daily_corr'] is not None:
            corr_values.append(abs(p['daily_corr']))

    # 分散化评分
    if scored_pairs:
        div_score = sum(scored_pairs) / len(scored_pairs)
    else:
        div_score = 50  # 数据不足时给中间值

    # 平均相关性惩罚
    if corr_values:
        avg_corr = sum(corr_values) / len(corr_values)
        if avg_corr > 0.5:
            div_score *= max(0.3, 1 - (avg_corr - 0.5))
    else:
        avg_corr = 0

    div_score = max(0, min(100, round(div_score, 0)))

    # 风险提示
    key_risks = []
    for p in pairwise:
        diag = p.get('depth_diagnosis', {})
        if diag.get('label') == '策略冗余':
            key_risks.append(f"{p['main_name']} 与 {p['aux_name']} 高度冗余，建议替换其一")
        elif diag.get('label') == '时间互补':
            key_risks.append(f"{p['main_name']} 与 {p['aux_name']} 仅为时间互补（逻辑趋同），注意共同失效风险")
    if avg_corr > 0.4:
        key_risks.append(f'组合整体日频相关性偏高（{avg_corr:.2f}），分散效果有限')
    high_overlap = sum(1 for p in pairwise if p['overlap_rate'] > 60)
    if high_overlap > len(pairwise) * 0.5 and len(pairwise) > 1:
        key_risks.append('超过半数配对持仓时间高度重叠，同期风险敞口集中')

    # 结论
    if div_score >= 70:
        rec = '组合分散化良好，策略间互补性较强。'
        rec_color = '#059669'
    elif div_score >= 40:
        rec = '组合有一定分散效果，但仍有优化空间。'
        rec_color = '#d97706'
    else:
        rec = '组合分散化不足，多个策略高度相关，建议调整组合构成。'
        rec_color = '#dc2626'

    return {
        'strategy_names': names,
        'strategy_ids': ids,
        'correlation_matrix': matrix,
        'pairwise': pairwise,
        'summary': {
            'diversification_score': div_score,
            'avg_correlation': round(avg_corr, 2),
            'pair_type_distribution': type_dist,
            'key_risks': key_risks,
            'recommendation': rec,
            'recommendation_color': rec_color,
        },
    }
