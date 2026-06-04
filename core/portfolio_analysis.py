"""组合分析 v2.1 —— 基于日K线的真实日频收益还原 + 双维度相关性 + 六分类诊断

替代 portfolio_correlation.py 中基于均匀分摊的相关性计算。
核心改进：
  1. 用日K线收盘价还原每天真实收益，不再均匀分摊 pnl_pct
  2. 双维度相关性：全局（含空仓0值）+ 共同持仓期
  3. 六分类诊断：互补 / 入场共振 / 市场联动 / 隐形共振 / 冗余 / 对冲
  4. 共持仓倍数指标：检测入场时机是否受同一因素驱动
"""

import math
from datetime import datetime, timezone
from itertools import combinations

from core.kline_cache import query_candles
from core.portfolio_correlation import _build_intervals

# ======================== 阈值配置 ========================

DEFAULT_THRESHOLDS = {
    'complementary_g_max': 0.3,
    'complementary_c_max': 0.3,
    'resonance_g_max': 0.3,
    'resonance_c_min': 0.65,           # v2.1: 从 0.5 提高到 0.65
    'market_linkage_c_min': 0.4,       # v2.1: 市场联动下限
    'market_linkage_c_max': 0.65,      # v2.1: 市场联动上限
    'entry_resonance_multiplier': 5,   # v2.1: 入场共振的共持仓倍数阈值
    'redundant_g_min': 0.5,
    'redundant_c_min': 0.5,
    'hedge_g_max': -0.2,
    'hedge_c_max': -0.3,
    'min_co_holding_days': 15,
    # 尾部共振检测
    'stress_percentile': 10,
    'tail_ratio_threshold': 2.0,
    'tail_stress_co_loss_min': 0.7,
    # 双层诊断：风险等级
    'joint_loss_warn': 25,        # 联合亏损 median >= 此值触发 Group A
    'downside_ratio_warn': 3.0,   # 下行比值 >= 此值触发 Group B
    'drawdown_warn': 50,          # 并行回撤 >= 此值触发 Group B
}

_DAY_S = 86400  # seconds per day


# ======================== 工具函数 ========================

def _ts_to_date(ts_seconds):
    """Unix epoch 秒 → 'YYYY-MM-DD' (UTC)"""
    return datetime.fromtimestamp(ts_seconds, tz=timezone.utc).strftime('%Y-%m-%d')


def _date_to_ts_ms(date_str):
    """'YYYY-MM-DD' → UTC 毫秒时间戳"""
    dt = datetime.strptime(date_str, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _active_dates(intervals):
    """将 intervals（epoch 秒）转为活跃日期字符串集合。"""
    dates = set()
    for iv in intervals:
        d = (iv['start_ts'] // _DAY_S) * _DAY_S
        iv_end = iv['end_ts']
        while d < iv_end:
            dates.add(_ts_to_date(d))
            d += _DAY_S
    return dates


def _pearson(xs, ys):
    """纯 Python Pearson 相关系数。样本 < 5 返回 None。"""
    n = len(xs)
    if n < 5:
        return None
    sum_x = sum_y = sum_xy = sum_x2 = sum_y2 = 0.0
    for i in range(n):
        x, y = xs[i], ys[i]
        sum_x += x
        sum_y += y
        sum_xy += x * y
        sum_x2 += x * x
        sum_y2 += y * y
    denom = math.sqrt((n * sum_x2 - sum_x ** 2) * (n * sum_y2 - sum_y ** 2))
    if denom == 0:
        return 0.0
    return round((n * sum_xy - sum_x * sum_y) / denom, 4)


# ======================== 日频收益还原 ========================

def build_daily_returns(intervals, candles, leverage=1.0):
    """用日K线收盘价还原每天真实收益。

    Args:
        intervals: _build_intervals() 输出，ts 为 epoch 秒
        candles:   query_candles(pair, '1D', ...) 输出，ts 为毫秒
        leverage:  策略杠杆倍数

    Returns:
        {date_str: return_value}，包含整个时间范围所有日期（空仓日 = 0.0）
    """
    if not intervals or not candles:
        return {}

    # 1. 构建 {date_str: close} 查找表
    close_map = {}
    sorted_dates = []
    for c in candles:
        d = _ts_to_date(c['ts'] / 1000)
        close_map[d] = c['close']
        sorted_dates.append(d)
    sorted_dates.sort()

    if len(sorted_dates) < 2:
        return {}

    # 2. 构建前一日收盘价查找表
    prev_close_map = {}
    for i in range(1, len(sorted_dates)):
        prev_close_map[sorted_dates[i]] = close_map[sorted_dates[i - 1]]

    # 3. 确定活跃日期
    active = _active_dates(intervals)

    # 4. 确定全局日期范围（从第一根 K 线到最后一根）
    all_dates_set = set(sorted_dates)

    # 5. 计算收益
    returns = {}
    for d in sorted_dates:
        if d in active and d in prev_close_map:
            prev = prev_close_map[d]
            cur = close_map[d]
            if prev > 0:
                returns[d] = round((cur - prev) / prev * leverage, 6)
            else:
                returns[d] = 0.0
        else:
            returns[d] = 0.0

    return returns


# ======================== 相关性计算 ========================

def compute_global_correlation(returns_a, returns_b):
    """全日期 Pearson 相关性（含空仓 0 值）。

    Returns:
        {'corr': float|None, 'n_days': int}
    """
    all_dates = sorted(set(returns_a.keys()) | set(returns_b.keys()))
    xs, ys = [], []
    for d in all_dates:
        ra = returns_a.get(d, 0.0)
        rb = returns_b.get(d, 0.0)
        # 滤掉双方都为 0 的日期（无信息量）
        if ra != 0 or rb != 0:
            xs.append(ra)
            ys.append(rb)

    return {'corr': _pearson(xs, ys), 'n_days': len(xs)}


def compute_coholding_correlation(returns_a, returns_b,
                                  active_dates_a, active_dates_b,
                                  min_days=15):
    """仅双方同时持仓日期的 Pearson。

    Returns:
        {'corr': float|None, 'co_holding_days': int, 'insufficient': bool}
    """
    co_dates = sorted(active_dates_a & active_dates_b)
    n = len(co_dates)
    if n < min_days:
        return {'corr': None, 'co_holding_days': n, 'insufficient': True}

    xs = [returns_a.get(d, 0.0) for d in co_dates]
    ys = [returns_b.get(d, 0.0) for d in co_dates]

    return {
        'corr': _pearson(xs, ys),
        'co_holding_days': n,
        'insufficient': False,
    }


# ======================== 诊断 ========================

_DIAGNOSIS_MAP = {
    'complementary': {
        'label': '互补', 'color': '#059669', 'icon': '🟢',
        'rebalance_hint': '逻辑独立且入场独立，真正的分散化，可同时重配',
        'risk_hint': '逻辑独立且入场时机独立，真正的分散化',
    },
    'entry_resonance': {
        'label': '入场共振', 'color': '#d97706', 'icon': '🟠',
        'rebalance_hint': '不可同时重配，极端行情下合并计算风险敞口',
        'risk_hint': '日频不相关但入场时机重叠，致命场景同时暴露',
    },
    'market_linkage': {
        'label': '市场联动', 'color': '#8b5cf6', 'icon': '🟣',
        'rebalance_hint': '不可通过策略调整消除，只能通过加入非加密标的分散',
        'risk_hint': '加密 beta 效应，需跨资产对冲才能消除',
    },
    'hidden_resonance': {
        'label': '隐形共振', 'color': '#eab308', 'icon': '🟡',
        'rebalance_hint': '审视两策略是否本质做同一件事，考虑合并或差异化',
        'risk_hint': '表面不相关，策略逻辑趋同，可通过策略调整消除',
    },
    'redundant': {
        'label': '冗余', 'color': '#dc2626', 'icon': '🔴',
        'rebalance_hint': '二选一，或刻意保留但合并计算配额',
        'risk_hint': '完全重复，浪费分散化预算',
    },
    'hedge': {
        'label': '对冲', 'color': '#3b82f6', 'icon': '🔵',
        'rebalance_hint': '极端行情下的安全组合',
        'risk_hint': '反向关系，天然风险对冲',
    },
    'weak': {
        'label': '弱关联', 'color': '#9ca3af', 'icon': '⚪',
        'rebalance_hint': '关系不明显，需更多数据',
        'risk_hint': '关系特征不鲜明',
    },
    'insufficient': {
        'label': '样本不足', 'color': '#6b7280', 'icon': '—',
        'rebalance_hint': '共持仓天数不足，无法判断',
        'risk_hint': '数据不足',
    },
}


def compute_co_holding_multiplier(co_holding_days, active_dates_a,
                                  active_dates_b, total_days):
    """计算共持仓倍数：实际共持仓天数 / 独立预期共持仓天数。

    倍数越高，说明入场时机越受同一因素驱动。
    """
    if total_days <= 0:
        return 0.0
    rate_a = len(active_dates_a) / total_days
    rate_b = len(active_dates_b) / total_days
    expected = rate_a * rate_b * total_days
    if expected < 1:
        return co_holding_days  # 预期极低时直接用实际天数
    return round(co_holding_days / expected, 1)


def diagnose_pair(global_corr, coholding_corr, co_holding_days,
                  multiplier=1.0, thresholds=None):
    """六分类诊断。

    判断顺序：样本不足 → 对冲 → 冗余 → 隐形共振 → 入场共振 → 市场联动 → 互补 → 弱关联。
    """
    t = {**DEFAULT_THRESHOLDS, **(thresholds or {})}

    def _result(key, desc):
        return {**_DIAGNOSIS_MAP[key], '_key': key, 'description': desc}

    # 样本不足
    if global_corr is None or co_holding_days < t['min_co_holding_days']:
        return _result('insufficient',
            f'共持仓天数仅 {co_holding_days} 天（需至少 {t["min_co_holding_days"]} 天），无法可靠判断关系类型。')

    g = global_corr
    c = coholding_corr if coholding_corr is not None else 0.0

    # 1. 对冲（负相关明确）
    if g < t['hedge_g_max'] or c < t['hedge_c_max']:
        return _result('hedge',
            f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}，两策略呈反向关系，极端行情下可相互保护。')

    # 2. 冗余（双高）
    if g >= t['redundant_g_min'] and c >= t['redundant_c_min']:
        return _result('redundant',
            f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}，策略逻辑趋同且持仓时间高度重叠，本质是重复下注。')

    # 3. 隐形共振（共持仓高相关，策略逻辑趋同）
    if g < t['resonance_g_max'] and c >= t['resonance_c_min']:
        return _result('hidden_resonance',
            f'全局相关性仅 {g:.2f}（看似独立），但共持仓相关性高达 {c:.2f} '
            f'— 当两策略同时在场时，策略逻辑趋同，可通过策略调整消除。')

    # 4. 入场共振（日频不相关但入场时机高度重叠）
    if g < t['complementary_g_max'] and c < t['complementary_c_max'] and \
       multiplier >= t['entry_resonance_multiplier']:
        return _result('entry_resonance',
            f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}（看似互补），'
            f'但共持仓倍数高达 {multiplier:.1f}x — 入场时机受同一因素驱动，'
            f'致命场景同时暴露。比隐形共振更隐蔽。')

    # 5. 市场联动（共持仓中等相关，加密 beta 效应）
    if g < t['resonance_g_max'] and \
       t['market_linkage_c_min'] <= c < t['market_linkage_c_max']:
        return _result('market_linkage',
            f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}，'
            f'属于加密市场 beta 效应导致的系统性联动，非策略逻辑问题。'
            f'无法通过策略调整消除，需加入非加密标的分散。')

    # 6. 互补（双低 + 入场时机独立）
    if g < t['complementary_g_max'] and c < t['complementary_c_max'] and \
       multiplier < t['entry_resonance_multiplier']:
        return _result('complementary',
            f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}，共持仓倍数 {multiplier:.1f}x，'
            f'策略逻辑独立且入场时机独立，真正的分散化组合。')

    # 弱关联（兜底）
    return _result('weak',
        f'全局相关性 {g:.2f}，共持仓相关性 {c:.2f}，不满足任何明确分类条件，关系特征不鲜明。')


# ======================== 尾部共振检测 ========================

def _build_btc_daily_returns():
    """获取 BTC-USDT 日K线收益率序列，用于压力日计算。"""
    candles = query_candles('BTC-USDT', '1D')
    if not candles or len(candles) < 2:
        return {}
    returns = {}
    for i in range(1, len(candles)):
        d = _ts_to_date(candles[i]['ts'] / 1000)
        prev_close = candles[i - 1]['close']
        if prev_close > 0:
            returns[d] = (candles[i]['close'] - prev_close) / prev_close
    return returns


def detect_tail_resonance(returns_a, returns_b,
                          active_dates_a, active_dates_b,
                          btc_returns, thresholds=None):
    """在六分类之上，独立检测尾部共振。

    比较"普通日"和"压力日"的共持仓同亏率，
    如果压力日同亏率远高于普通日，标记尾部共振。

    Args:
        returns_a, returns_b: 日频收益 dict
        active_dates_a, active_dates_b: 活跃日期集合
        btc_returns: BTC 日频收益 dict（用于定义压力日）
        thresholds: 阈值覆盖

    Returns:
        {is_tail_resonance, stress_threshold_pct, stress_co_loss_rate,
         normal_co_loss_rate, tail_resonance_ratio,
         stress_day_count, normal_day_count}
    """
    t = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    stress_pct = t.get('stress_percentile', 10)
    ratio_thresh = t.get('tail_ratio_threshold', 2.0)
    co_loss_min = t.get('tail_stress_co_loss_min', 0.7)

    empty = {
        'is_tail_resonance': False,
        'stress_threshold_pct': 0,
        'stress_co_loss_rate': 0,
        'normal_co_loss_rate': 0,
        'tail_resonance_ratio': 0,
        'stress_day_count': 0,
        'normal_day_count': 0,
    }

    if not btc_returns:
        return empty

    # 1. 计算压力日阈值（BTC 日收益最差 X%）
    btc_vals = sorted(btc_returns.values())
    if not btc_vals:
        return empty
    idx = max(0, int(len(btc_vals) * stress_pct / 100) - 1)
    stress_threshold = btc_vals[idx]

    # 2. 共持仓日
    co_dates = sorted(active_dates_a & active_dates_b)
    if len(co_dates) < 15:
        return empty

    # 3. 分组
    stress_days = []
    normal_days = []
    for d in co_dates:
        btc_r = btc_returns.get(d)
        if btc_r is None:
            continue
        if btc_r <= stress_threshold:
            stress_days.append(d)
        else:
            normal_days.append(d)

    if len(stress_days) < 5:
        return empty

    # 4. 同亏率
    def co_loss_rate(days):
        if not days:
            return 0.0
        both_neg = sum(1 for d in days
                       if returns_a.get(d, 0) < 0 and returns_b.get(d, 0) < 0)
        return both_neg / len(days)

    stress_co = co_loss_rate(stress_days)
    normal_co = co_loss_rate(normal_days)

    # 5. 联合亏损深度：|return_a| + |return_b| for days where both < 0
    def joint_loss_stats(days):
        losses = []
        for d in days:
            ra = returns_a.get(d, 0)
            rb = returns_b.get(d, 0)
            if ra < 0 and rb < 0:
                losses.append(abs(ra) + abs(rb))
        if not losses:
            return 0.0, 0.0
        losses.sort()
        median = losses[len(losses) // 2]
        p90_idx = min(int(len(losses) * 0.9), len(losses) - 1)
        p90 = losses[p90_idx]
        return round(median * 100, 2), round(p90 * 100, 2)

    stress_jl_median, stress_jl_p90 = joint_loss_stats(stress_days)
    normal_jl_median, _ = joint_loss_stats(normal_days)

    # 6. 判断
    ratio = stress_co / max(normal_co, 0.01)
    is_tail = ratio >= ratio_thresh and stress_co >= co_loss_min

    return {
        'is_tail_resonance': is_tail,
        'stress_threshold_pct': round(stress_threshold * 100, 2),
        'stress_co_loss_rate': round(stress_co, 3),
        'normal_co_loss_rate': round(normal_co, 3),
        'tail_resonance_ratio': round(ratio, 2),
        'stress_day_count': len(stress_days),
        'normal_day_count': len(normal_days),
        'stress_joint_loss_median': stress_jl_median,
        'stress_joint_loss_p90': stress_jl_p90,
        'normal_joint_loss_median': normal_jl_median,
    }


# ======================== 维度 A：下行条件相关性 ========================

def compute_downside_correlation(returns_a, returns_b,
                                  active_dates_a, active_dates_b):
    """下行条件相关性：双方都亏时 vs 其余时候的 Pearson。

    检测"晴天互补、雨天共死"模式。
    """
    co_dates = sorted(active_dates_a & active_dates_b)
    if len(co_dates) < 15:
        return {
            'downside_corr': None, 'other_corr': None,
            'downside_ratio': None,
            'downside_day_count': 0, 'other_day_count': 0,
        }

    down_xs, down_ys = [], []
    other_xs, other_ys = [], []

    for d in co_dates:
        ra = returns_a.get(d, 0.0)
        rb = returns_b.get(d, 0.0)
        if ra < 0 and rb < 0:
            down_xs.append(ra)
            down_ys.append(rb)
        else:
            other_xs.append(ra)
            other_ys.append(rb)

    down_corr = _pearson(down_xs, down_ys) if len(down_xs) >= 10 else None
    other_corr = _pearson(other_xs, other_ys) if len(other_xs) >= 10 else None

    if down_corr is not None and other_corr is not None:
        ratio = round(down_corr / max(abs(other_corr), 0.01), 2)
    else:
        ratio = None

    return {
        'downside_corr': down_corr,
        'other_corr': other_corr,
        'downside_ratio': ratio,
        'downside_day_count': len(down_xs),
        'other_day_count': len(other_xs),
    }


# ======================== 维度 B：策略级压力日 ========================

def detect_strategy_stress_resonance(returns_a, returns_b,
                                      active_dates_a, active_dates_b,
                                      stress_percentile=10):
    """策略级压力日共振：用每个策略自己的最差日检测双向拖累。

    A 出事时 B 是否也在亏？反过来呢？
    """
    def _one_direction(ret_main, ret_other, active_main, active_other, pct):
        """主策略的压力日 → 对方的表现。"""
        # 主策略的活跃日收益
        main_vals = [(d, ret_main[d]) for d in sorted(active_main)
                     if d in ret_main and ret_main[d] != 0]
        if len(main_vals) < 20:
            return None

        # 压力日阈值 = 主策略收益最差 P{pct}
        sorted_rets = sorted(v for _, v in main_vals)
        idx = max(0, int(len(sorted_rets) * pct / 100) - 1)
        threshold = sorted_rets[idx]

        stress_days = [d for d, v in main_vals if v <= threshold]
        if len(stress_days) < 5:
            return None

        # 对方在主策略压力日的表现
        other_active_in_stress = [d for d in stress_days if d in active_other]
        if not other_active_in_stress:
            return {
                'stress_days': len(stress_days),
                'other_active_count': 0,
                'co_loss_rate': 0.0,
                'loss_median_pct': 0.0,
            }

        # 对方亏损率和深度
        other_losses = []
        co_loss_count = 0
        for d in other_active_in_stress:
            rb = ret_other.get(d, 0.0)
            if rb < 0:
                co_loss_count += 1
                other_losses.append(abs(rb))

        co_loss_rate = co_loss_count / len(other_active_in_stress)
        loss_median = 0.0
        if other_losses:
            other_losses.sort()
            loss_median = round(other_losses[len(other_losses) // 2] * 100, 2)

        return {
            'stress_days': len(stress_days),
            'other_active_count': len(other_active_in_stress),
            'co_loss_rate': round(co_loss_rate, 3),
            'loss_median_pct': loss_median,
        }

    a_stress = _one_direction(returns_a, returns_b,
                               active_dates_a, active_dates_b,
                               stress_percentile)
    b_stress = _one_direction(returns_b, returns_a,
                               active_dates_b, active_dates_a,
                               stress_percentile)

    asymmetry = 0.0
    if a_stress and b_stress:
        asymmetry = round(abs(a_stress['co_loss_rate'] - b_stress['co_loss_rate']), 3)

    return {
        'a_stress': a_stress,
        'b_stress': b_stress,
        'asymmetry': asymmetry,
    }


# ======================== 维度 C：最大并行回撤 ========================

def compute_max_concurrent_drawdown(returns_a, returns_b):
    """模拟等权组合的最大回撤。"""
    all_dates = sorted(set(returns_a.keys()) | set(returns_b.keys()))
    if not all_dates:
        return {'max_drawdown_pct': 0, 'max_dd_start': '', 'max_dd_end': '',
                'max_dd_duration_days': 0}

    # 构建净值曲线
    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    dd_start = dd_end = all_dates[0]
    cur_start = all_dates[0]

    for d in all_dates:
        ra = returns_a.get(d, 0.0)
        rb = returns_b.get(d, 0.0)
        port_ret = 0.5 * ra + 0.5 * rb
        nav *= (1 + port_ret)

        if nav > peak:
            peak = nav
            cur_start = d

        dd = (peak - nav) / peak if peak > 0 else 0
        if dd > max_dd:
            max_dd = dd
            dd_start = cur_start
            dd_end = d

    # 持续天数
    duration = 0
    if dd_start and dd_end and dd_start != dd_end:
        try:
            from datetime import datetime
            d1 = datetime.strptime(dd_start, '%Y-%m-%d')
            d2 = datetime.strptime(dd_end, '%Y-%m-%d')
            duration = (d2 - d1).days
        except Exception:
            pass

    return {
        'max_drawdown_pct': round(max_dd * 100, 2),
        'max_dd_start': dd_start,
        'max_dd_end': dd_end,
        'max_dd_duration_days': duration,
    }



# ======================== 风险等级（第二层） ========================

_RISK_LABELS = {0: '低风险', 1: '中风险', 2: '高风险', 3: '极高风险'}
_RISK_COLORS = {0: '#16a34a', 1: '#ca8a04', 2: '#ea580c', 3: '#dc2626'}
_RISK_ICONS = {0: '🟢', 1: '🟡', 2: '🟠', 3: '🔴'}

# 关系类型地板：结构性问题的最低关注度
_TYPE_FLOOR = {
    'complementary': 0, 'hedge': 0, 'weak': 0, 'market_linkage': 0,
    'hidden_resonance': 1, 'entry_resonance': 1,  # 策略逻辑趋同至少🟡
    'redundant': 2,                                # 资本效率问题至少🟠
}

_TYPE_FLOOR_REASONS = {
    'hidden_resonance': '策略逻辑趋同',
    'entry_resonance': '入场时机重叠',
    'redundant': '完全冗余',
}


def _severity_grade(val, t1, t2, t3):
    """将连续数值映射到 0-3 等级。"""
    if val >= t3:
        return 3
    if val >= t2:
        return 2
    if val >= t1:
        return 1
    return 0


def compute_risk_grade(diagnosis_key, tail, downside, drawdown, thresholds):
    """计算配对风险等级（双层诊断第二层）。

    架构：severity-primary, type-as-floor
    - 严重度从联合亏损 + 并行回撤推导（不依赖关系类型）
    - 关系类型只设最低地板（隐形共振≥🟡，冗余≥🟠）
    - 最终等级 = max(严重度, 地板)

    Returns:
        {'grade': int, 'label': str, 'color': str, 'icon': str, 'reason': str}
    """
    if diagnosis_key == 'insufficient':
        return {'grade': -1, 'label': '无法评估', 'color': '#6b7280',
                'icon': '—', 'reason': '共持仓天数不足'}

    # 1. 严重度得分（主驱动）
    jl = tail.get('stress_joint_loss_median', 0) if tail else 0
    mdd = drawdown.get('max_drawdown_pct', 0) if drawdown else 0

    jl_sev = _severity_grade(jl, 15, 30, 50)    # <15→0, 15-30→1, 30-50→2, ≥50→3
    mdd_sev = _severity_grade(mdd, 30, 50, 70)  # <30→0, 30-50→1, 50-70→2, ≥70→3
    severity = max(jl_sev, mdd_sev)

    # 2. 类型地板
    floor = _TYPE_FLOOR.get(diagnosis_key, 0)

    # 3. 最终等级
    grade = max(severity, floor)

    # 4. 原因拼接
    parts = []
    if jl >= 15:
        co_rate = tail.get('stress_co_loss_rate', 0) if tail else 0
        part = f'联合暴露{jl:.0f}%'
        if co_rate:
            part += f'（压力日同亏{co_rate * 100:.0f}%）'
        parts.append(part)
    if mdd >= 30:
        parts.append(f'并行回撤{mdd:.0f}%')
    if not parts and floor > 0:
        floor_reason = _TYPE_FLOOR_REASONS.get(diagnosis_key, '')
        if floor_reason:
            parts.append(floor_reason)
    reason = '。'.join(parts) if parts else '各维度均在安全范围内'

    return {
        'grade': grade,
        'label': _RISK_LABELS[grade],
        'color': _RISK_COLORS[grade],
        'icon': _RISK_ICONS[grade],
        'reason': reason,
    }


# ======================== 汇总 ========================

def _build_summary(pairwise, strategy_count):
    """构建组合级汇总。"""
    type_dist = {}
    type_scores = {
        '互补': 100, '对冲': 80, '弱关联': 60,
        '市场联动': 45, '入场共振': 25,
        '隐形共振': 20, '冗余': 10, '样本不足': 50,
    }
    scored = []
    global_corrs = []
    coholding_corrs = []
    hidden_resonance_count = 0

    for p in pairwise:
        label = p['diagnosis']['label']
        type_dist[label] = type_dist.get(label, 0) + 1
        if label in type_scores:
            scored.append(type_scores[label])
        if label == '隐形共振':
            hidden_resonance_count += 1
        if p['global_corr'] is not None:
            global_corrs.append(abs(p['global_corr']))
        if p['coholding_corr'] is not None:
            coholding_corrs.append(abs(p['coholding_corr']))

    # 评分
    div_score = sum(scored) / len(scored) if scored else 50
    avg_g = sum(global_corrs) / len(global_corrs) if global_corrs else 0
    avg_c = sum(coholding_corrs) / len(coholding_corrs) if coholding_corrs else 0

    # 惩罚
    if avg_g > 0.5:
        div_score *= max(0.3, 1 - (avg_g - 0.5))
    if hidden_resonance_count >= 2:
        div_score *= 0.8

    div_score = max(0, min(100, round(div_score)))

    # 风险提示
    risks = []
    entry_resonance_count = 0
    market_linkage_count = 0
    for p in pairwise:
        label = p['diagnosis']['label']
        if label == '冗余':
            risks.append(f"{p['name_a']} 与 {p['name_b']} 高度冗余，建议替换其一")
        elif label == '隐形共振':
            risks.append(f"🟠 {p['name_a']} 与 {p['name_b']} 隐形共振 — 策略逻辑趋同，可通过策略调整消除")
        elif label == '入场共振':
            entry_resonance_count += 1
            risks.append(f"🟠⚠️ {p['name_a']} 与 {p['name_b']} 入场共振 — 入场时机重叠（{p.get('multiplier', 0):.0f}x），致命场景同时暴露")
        elif label == '市场联动':
            market_linkage_count += 1
    if market_linkage_count > 0:
        risks.append(f'{market_linkage_count} 对市场联动（加密 beta 效应），需跨资产对冲才能消除')
    if avg_g > 0.4:
        risks.append(f'组合整体全局相关性偏高（{avg_g:.2f}），分散效果有限')
    if avg_c > 0.5:
        risks.append(f'共持仓期平均相关性高达 {avg_c:.2f}，同时在场时风险集中')

    # 结论
    if div_score >= 70:
        rec = '组合分散化良好，策略间互补性较强。'
        rec_color = '#059669'
    elif div_score >= 40:
        rec = '组合有一定分散效果，但仍有优化空间。'
        rec_color = '#d97706'
    else:
        rec = '组合分散化不足，建议调整组合构成。'
        rec_color = '#dc2626'

    return {
        'diversification_score': div_score,
        'avg_global_corr': round(avg_g, 2),
        'avg_coholding_corr': round(avg_c, 2),
        'pair_type_distribution': type_dist,
        'key_risks': risks,
        'hidden_resonance_count': hidden_resonance_count,
        'recommendation': rec,
        'recommendation_color': rec_color,
    }


# ======================== 主入口 ========================

def analyze_portfolio(strategies_info, decisions_map,
                      thresholds=None):
    """组合分析主入口。

    Args:
        strategies_info: [{id, name, pair, leverage, ...}]
        decisions_map:   {strategy_id: [decisions from identify_decisions()]}
        thresholds:      诊断阈值覆盖

    Returns:
        完整分析结果 dict，或 None（策略数 < 2）
    """
    # 1. 逐策略：intervals → K线 → 日频收益
    valid = []
    warnings = []
    for s in strategies_info:
        sid = s['id']
        decs = decisions_map.get(sid, [])
        if not decs:
            continue
        ivs = _build_intervals(decs)
        if not ivs:
            continue

        pair = s.get('pair', 'BTC-USDT')
        leverage = float(s.get('leverage', 1.0))

        # 确定 K 线查询范围（intervals 的最早到最晚，扩展 1 天用于前一日收盘价）
        min_ts = min(iv['start_ts'] for iv in ivs)
        max_ts = max(iv['end_ts'] for iv in ivs)
        start_ms = int((min_ts - _DAY_S) * 1000)  # 提前 1 天
        end_ms = int((max_ts + _DAY_S) * 1000)

        candles = query_candles(pair, '1D', start_ts=start_ms, end_ts=end_ms)
        if not candles:
            warnings.append(f'{s["name"]}：缺少 {pair} 日K线数据')
            continue

        daily = build_daily_returns(ivs, candles, leverage)
        if not daily:
            warnings.append(f'{s["name"]}：日频收益还原失败')
            continue

        active = _active_dates(ivs)

        valid.append({
            'id': sid,
            'name': s['name'],
            'intervals': ivs,
            'daily': daily,
            'active_dates': active,
        })

    if len(valid) < 2:
        return None

    names = [v['name'] for v in valid]
    ids = [v['id'] for v in valid]
    n = len(valid)

    # 全局日期范围
    all_dates = set()
    for v in valid:
        all_dates.update(v['daily'].keys())
    date_range = {
        'start': min(all_dates) if all_dates else '',
        'end': max(all_dates) if all_dates else '',
    }

    # 2. 逐配对计算
    global_matrix = [[None] * n for _ in range(n)]
    coholding_matrix = [[None] * n for _ in range(n)]
    for i in range(n):
        global_matrix[i][i] = 1.0
        coholding_matrix[i][i] = 1.0

    pairwise = []
    t = {**DEFAULT_THRESHOLDS, **(thresholds or {})}

    total_days = len(all_dates)

    # BTC 日频收益（用于尾部共振检测）
    btc_returns = _build_btc_daily_returns()

    for i, j in combinations(range(n), 2):
        g_result = compute_global_correlation(
            valid[i]['daily'], valid[j]['daily'])
        c_result = compute_coholding_correlation(
            valid[i]['daily'], valid[j]['daily'],
            valid[i]['active_dates'], valid[j]['active_dates'],
            min_days=t['min_co_holding_days'])

        # 共持仓倍数
        mult = compute_co_holding_multiplier(
            c_result['co_holding_days'],
            valid[i]['active_dates'], valid[j]['active_dates'],
            total_days)

        diag = diagnose_pair(
            g_result['corr'], c_result['corr'],
            c_result['co_holding_days'],
            multiplier=mult, thresholds=thresholds)

        pair_data = {
            'name_a': valid[i]['name'],
            'name_b': valid[j]['name'],
            'id_a': valid[i]['id'],
            'id_b': valid[j]['id'],
            'global_corr': g_result['corr'],
            'coholding_corr': c_result['corr'],
            'co_holding_days': c_result['co_holding_days'],
            'multiplier': mult,
            'n_global_days': g_result['n_days'],
            'diagnosis': diag,
        }

        # 尾部共振检测
        tail = detect_tail_resonance(
            valid[i]['daily'], valid[j]['daily'],
            valid[i]['active_dates'], valid[j]['active_dates'],
            btc_returns, thresholds)
        pair_data['tail_resonance'] = tail

        # 维度 A：下行条件相关性
        pair_data['downside'] = compute_downside_correlation(
            valid[i]['daily'], valid[j]['daily'],
            valid[i]['active_dates'], valid[j]['active_dates'])

        # 维度 B：策略级压力日
        pair_data['strategy_stress'] = detect_strategy_stress_resonance(
            valid[i]['daily'], valid[j]['daily'],
            valid[i]['active_dates'], valid[j]['active_dates'],
            stress_percentile=t.get('stress_percentile', 10))

        # 维度 C：最大并行回撤
        pair_data['concurrent_dd'] = compute_max_concurrent_drawdown(
            valid[i]['daily'], valid[j]['daily'])

        # 风险等级（第二层）
        pair_data['risk_grade'] = compute_risk_grade(
            pair_data['diagnosis']['_key'],
            tail, pair_data['downside'], pair_data['concurrent_dd'], t)

        pairwise.append(pair_data)
        global_matrix[i][j] = g_result['corr']
        global_matrix[j][i] = g_result['corr']
        coholding_matrix[i][j] = c_result['corr']
        coholding_matrix[j][i] = c_result['corr']

    # 3. 汇总
    summary = _build_summary(pairwise, n)

    # 4. 日频收益数据（前端热力条用）
    daily_returns = {v['id']: v['daily'] for v in valid}

    return {
        'strategy_names': names,
        'strategy_ids': ids,
        'daily_returns': daily_returns,
        'date_range': date_range,
        'global_matrix': global_matrix,
        'coholding_matrix': coholding_matrix,
        'pairwise': pairwise,
        'summary': summary,
        'warnings': warnings,
    }
