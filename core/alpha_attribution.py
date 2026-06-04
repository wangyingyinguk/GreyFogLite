"""Alpha 归因分析 · Phase 1：出场端贡献计算

对每笔实际交易，用入场时间 + K 线数据计算"如果持仓 N 根 K 线的固定出场 PnL"，
与实际出场 PnL 对比，量化风控层（出场工程）对策略 alpha 的贡献。

消费者：
    blueprints/strategy.py → 策略详情页 Alpha 来源区域
"""

import logging
import numpy as np
from core.kline_cache import query_candles_after

log = logging.getLogger('greyfog.alpha_attribution')

# K 线时间框架 → 毫秒
_TF_MS = {
    '5m': 300_000, '15m': 900_000, '30m': 1_800_000,
    '1H': 3_600_000, '2H': 7_200_000, '4H': 14_400_000,
    '1D': 86_400_000, '1W': 604_800_000,
}


def _holding_bars(duration_seconds, tf_ms):
    """持仓时长转换为 K 线根数（向下取整，至少 1）"""
    tf_seconds = tf_ms / 1000
    bars = int(duration_seconds / tf_seconds)
    return max(bars, 1)


def _percentile_bars(bar_counts, percentiles=(25, 50, 75)):
    """计算持仓根数的百分位数（向上取整，至少 1）"""
    if not bar_counts:
        return {f'p{p}': 1 for p in percentiles}
    arr = np.array(bar_counts)
    return {f'p{p}': max(1, int(np.ceil(np.percentile(arr, p))))
            for p in percentiles}


def _extract_entry_price(decision):
    """提取首次入场价格。马丁策略也只用首次入场价。"""
    entries = decision.get('entries')
    if entries is not None and len(entries) > 0:
        price = entries.iloc[0].get('price')
        if price and price > 0:
            return float(price)
    return None


def _calc_fixed_exit_pnl(entry_price, candles, n_bars):
    """计算固定持仓 N 根 K 线后出场的 1x PnL%。

    返回 float（百分比）或 None（K 线数据不足）。
    """
    if not candles or len(candles) < n_bars:
        return None
    exit_price = candles[n_bars - 1]['close']
    if entry_price <= 0:
        return None
    return (exit_price - entry_price) / entry_price * 100


def _aggregate_stats(pnl_list):
    """从 PnL% 列表聚合 WR / PLR / EV。"""
    if not pnl_list:
        return {'wr': 0.0, 'plr': 0.0, 'ev': 0.0, 'n': 0}

    n = len(pnl_list)
    wins = [p for p in pnl_list if p > 0]
    losses = [p for p in pnl_list if p <= 0]

    wr = len(wins) / n * 100 if n > 0 else 0.0
    avg_win = np.mean(wins) if wins else 0.0
    avg_loss = abs(np.mean(losses)) if losses else 0.0
    plr = avg_win / avg_loss if avg_loss > 0 else float('inf')
    ev = (len(wins) / n) * avg_win - (len(losses) / n) * avg_loss if n > 0 else 0.0

    return {
        'wr': round(wr, 2),
        'plr': round(plr, 3),
        'ev': round(ev, 4),
        'n': n,
    }


def compute_exit_attribution(decisions, pair, timeframe, source_tz, leverage=1.0):
    """计算出场端归因（Phase 1）。

    Args:
        decisions: list[dict], identify_decisions() 输出的决策列表
            （需要含 entries DataFrame、entry_time、pnl_pct 等字段）
        pair: 交易对，如 'XRP-USDT'
        timeframe: K 线时间框架，如 '5m'、'4H'
        source_tz: 数据时区（timezone 对象），用于时间戳转换
        leverage: 杠杆倍数（当前未使用，保留扩展）

    Returns:
        dict — 归因结果，结构见 handoff 需求文档。
        None — 数据不足时返回 None。
    """
    if not decisions or timeframe not in _TF_MS:
        return None

    tf_ms = _TF_MS[timeframe]

    # ---- Step 1: 按子策略分组 ----
    sub_groups = {}
    for d in decisions:
        sub = d.get('sub_strategy', '') or '_all'
        sub_groups.setdefault(sub, []).append(d)

    # ---- Step 2: 对每个子策略计算 ----
    sub_results = {}
    all_actual_pnls = []
    all_fixed_pnls = {'p25': [], 'p50': [], 'p75': []}

    for sub_name, sub_decisions in sub_groups.items():
        # 2a. 计算持仓根数分布
        bar_counts = []
        for d in sub_decisions:
            dur = d['holding_duration'].total_seconds()
            bar_counts.append(_holding_bars(dur, tf_ms))

        p_bars = _percentile_bars(bar_counts)
        max_n = p_bars['p75']

        # 2b. 对每笔交易获取 K 线 + 计算固定出场 PnL
        actual_pnls = []
        fixed_pnls = {'p25': [], 'p50': [], 'p75': []}
        skipped = 0

        for d in sub_decisions:
            entry_price = _extract_entry_price(d)
            if entry_price is None:
                skipped += 1
                continue

            # 入场时间转 UTC 毫秒
            entry_time = d['entry_time']
            if hasattr(entry_time, 'timestamp'):
                entry_ts_ms = int(entry_time.timestamp() * 1000)
            else:
                skipped += 1
                continue

            # 查询入场后的 K 线（一次查询取 max_n 根，覆盖 P25/P50/P75）
            candles = query_candles_after(pair, timeframe, entry_ts_ms, max_n)

            # 实际 PnL（1x 口径）
            actual_pnl = d.get('pnl_pct', 0.0)
            actual_pnls.append(actual_pnl)

            # 固定出场 PnL（每个 percentile）
            for key in ('p25', 'p50', 'p75'):
                n = p_bars[key]
                fpnl = _calc_fixed_exit_pnl(entry_price, candles, n)
                if fpnl is not None:
                    fixed_pnls[key].append(fpnl)

        if not actual_pnls:
            continue

        # 2c. 聚合统计
        actual_stats = _aggregate_stats(actual_pnls)
        fixed_stats = {}
        for key in ('p25', 'p50', 'p75'):
            fixed_stats[key] = _aggregate_stats(fixed_pnls[key])

        # 2d. 风控贡献
        p50_ev = fixed_stats['p50']['ev']
        contribution_p50 = round(actual_stats['ev'] - p50_ev, 4) if p50_ev != 0 else None
        p50_plr = fixed_stats['p50']['plr']
        plr_improvement = round(actual_stats['plr'] / p50_plr, 3) if p50_plr and p50_plr > 0 and p50_plr != float('inf') else None

        sub_result = {
            'holding_bars': {
                'p25': p_bars['p25'],
                'p50': p_bars['p50'],
                'p75': p_bars['p75'],
                'sample_size': len(bar_counts),
            },
            'fixed_exit_p25': fixed_stats['p25'],
            'fixed_exit_p50': fixed_stats['p50'],
            'fixed_exit_p75': fixed_stats['p75'],
            'actual': actual_stats,
            'contribution_p50': contribution_p50,
            'plr_improvement': plr_improvement,
            'skipped': skipped,
        }
        sub_results[sub_name] = sub_result

        # 汇总到全策略级别
        all_actual_pnls.extend(actual_pnls)
        for key in ('p25', 'p50', 'p75'):
            all_fixed_pnls[key].extend(fixed_pnls[key])

    if not sub_results:
        return None

    # ---- Step 3: 全策略级别汇总 ----
    total_actual = _aggregate_stats(all_actual_pnls)
    total_fixed = {key: _aggregate_stats(all_fixed_pnls[key]) for key in ('p25', 'p50', 'p75')}

    total_p50_ev = total_fixed['p50']['ev']
    total_contribution = round(total_actual['ev'] - total_p50_ev, 4) if total_p50_ev != 0 else None
    total_p50_plr = total_fixed['p50']['plr']
    total_plr_improvement = round(total_actual['plr'] / total_p50_plr, 3) if total_p50_plr and total_p50_plr > 0 and total_p50_plr != float('inf') else None

    return {
        'exit_attribution': {
            'fixed_exit_p25': total_fixed['p25'],
            'fixed_exit_p50': total_fixed['p50'],
            'fixed_exit_p75': total_fixed['p75'],
            'actual': total_actual,
            'contribution_p50': total_contribution,
            'plr_improvement': total_plr_improvement,
        },
        'by_sub_strategy': sub_results,
    }
