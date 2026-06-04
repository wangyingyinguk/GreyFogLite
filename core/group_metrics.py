"""策略组合评估引擎 —— 合并多策略资金曲线，计算组合指标

指标计算原则：
- 组合层面：所有百分比以「总资金」(total_capital) 为基准
  - 回撤 = (peak - trough) / peak（peak-based 标准算法）
  - 收益率 = total_pnl / total_capital
  - 浮亏 = 重叠决策最大浮亏合计 / 当时组合权益
- 单策略层面：以各自 initial_capital 为基准（标准 peak-based 回撤）
"""

import logging
from datetime import datetime
from collections import OrderedDict

from core.metrics import resolve_1x_capital, advance_1x_capital, forward_fill_daily

log = logging.getLogger('greyfog.group_metrics')


def calculate_group_metrics(strategies_info, start_year, decisions_map, total_capital,
                            end_year=None, _skip_contribution=False):
    """
    计算策略组合的合并指标。

    参数：
    - strategies_info: list of dict（策略信息）
    - start_year: int，起始年份
    - decisions_map: dict {strategy_id: all_decisions}
    - total_capital: float，组合总资金（含备用资金）
    - end_year: int or None，截止年份（None = 到最后）

    返回 (group_metrics, per_strategy)
    """
    per_strategy = []
    all_curves = []
    all_floating_events = []

    trading_capital = sum(s['initial_capital'] for s in strategies_info)
    reserve_capital = total_capital - trading_capital

    # 组合级别胜率/盈亏比聚合
    group_wins = 0
    group_decisions = 0
    group_win_pnls = []   # 每笔盈利的美元金额
    group_loss_pnls = []  # 每笔亏损的美元金额（正数）
    strategy_plr_weights = []  # [(资金权重, 策略PLR)] 用于资金加权平均PLR
    strategy_flat_weights = []  # [(资金权重, 策略flat_ratio)] 用于资金加权平均空仓率
    all_holding_intervals = []  # [(entry_time, exit_time), ...] 汇总所有策略的持仓区间

    for s in strategies_info:
        # ★ 资金为 0 的策略不参与计算
        if s['initial_capital'] <= 0:
            per_strategy.append({
                **_base_strategy(s),
                'total_pnl': 0, 'total_return_pct': 0, 'max_drawdown_pct': 0,
                'win_rate': 0, 'profit_loss_ratio': 0, 'expected_value': 0,
                'decision_count': 0, 'max_floating_loss_pct': 0,
                'skipped': True,
            })
            continue

        all_decisions = decisions_map.get(s['id'])
        if all_decisions is None:
            per_strategy.append(_error_strategy(s, '交易清单文件不存在'))
            all_curves.append((s['initial_capital'], OrderedDict()))
            continue

        # ★ 累积 start_year 之前的 1x 资金（保证百分比正确）
        original_cap = s.get('original_capital', s['initial_capital'])
        capital_1x_at_start = original_cap
        for d in all_decisions:
            if d.get('exit_time') and d['exit_time'].year >= start_year:
                break
            capital_1x_at_start += d['total_pnl_usdt']

        # 筛选时间范围
        if end_year:
            filtered = [
                d for d in all_decisions
                if d.get('exit_time') and start_year <= d['exit_time'].year <= end_year
            ]
        else:
            filtered = [
                d for d in all_decisions
                if d.get('exit_time') and d['exit_time'].year >= start_year
            ]

        if not filtered:
            per_strategy.append({
                **_base_strategy(s),
                'total_pnl': 0, 'total_return_pct': 0, 'max_drawdown_pct': 0,
                'win_rate': 0, 'profit_loss_ratio': 0, 'expected_value': 0,
                'decision_count': 0, 'max_floating_loss_pct': 0,
            })
            all_curves.append((s['initial_capital'], OrderedDict()))
            continue

        try:
            summary = _lightweight_metrics(
                filtered, s['initial_capital'], s.get('leverage', 1),
                capital_1x_start=capital_1x_at_start
            )
            all_curves.append((s['initial_capital'], summary['equity_curve']))
            all_floating_events.extend(summary['floating_events'])

            # 聚合组合级别胜率（用美元金额）
            group_wins += summary['wins']
            group_decisions += summary['decision_count']
            group_win_pnls.extend(summary['win_pnls'])
            group_loss_pnls.extend(summary['loss_pnls'])
            # 收集各策略 PLR 用于资金加权平均
            if summary['profit_loss_ratio'] > 0:
                strategy_plr_weights.append((s['initial_capital'], summary['profit_loss_ratio']))
            # 收集各策略空仓率用于资金加权平均
            strategy_flat_weights.append((s['initial_capital'], summary['flat_ratio']))
            # 收集持仓区间用于同时空仓分布
            for d in filtered:
                if d.get('entry_time') and d.get('exit_time'):
                    all_holding_intervals.append((d['entry_time'], d['exit_time']))

            per_strategy.append({
                **_base_strategy(s),
                'total_pnl': summary['total_pnl'],
                'total_return_pct': summary['total_return_pct'],
                'max_drawdown_pct': summary['max_drawdown_pct'],
                'win_rate': summary['win_rate'],
                'profit_loss_ratio': summary['profit_loss_ratio'],
                'expected_value': summary['expected_value'],
                'decision_count': summary['decision_count'],
                'max_floating_loss_pct': summary['max_floating_loss_pct'],
                'flat_ratio': summary['flat_ratio'],
            })
        except Exception:
            log.exception('策略 %s 指标计算失败', s.get('name', s['id']))
            per_strategy.append(_error_strategy(s, '计算失败'))
            all_curves.append((s['initial_capital'], OrderedDict()))

    # ============================== 合并资金曲线 ==============================
    all_times = set()
    for _, curve_dict in all_curves:
        all_times.update(curve_dict.keys())

    if not all_times:
        return _empty_group_metrics(total_capital), per_strategy

    sorted_times = sorted(all_times, key=_parse_time)

    start_time = f'{start_year}-01-01 00:00'
    combined_curve = [{'time': start_time, 'equity': round(total_capital, 2)}]

    latest_equity = {}
    for i, (init_cap, _) in enumerate(all_curves):
        latest_equity[i] = init_cap

    for t in sorted_times:
        for i, (_, curve_dict) in enumerate(all_curves):
            if t in curve_dict:
                latest_equity[i] = curve_dict[t]
        total_equity = sum(latest_equity.values()) + reserve_capital
        combined_curve.append({'time': t, 'equity': round(total_equity, 2)})

    # ============================== 组合指标 ==============================
    final_equity = combined_curve[-1]['equity']
    total_pnl = final_equity - total_capital
    total_return_pct = (total_pnl / total_capital * 100) if total_capital > 0 else 0

    max_dd, max_dd_pct, dd_start, dd_end, dd_days = _calc_drawdown(combined_curve)
    max_fl, max_fl_pct = _calc_group_floating_loss(all_floating_events, combined_curve, total_capital)

    total_days = 0
    if len(combined_curve) >= 2:
        try:
            t1 = _parse_time(combined_curve[0]['time'])
            t2 = _parse_time(combined_curve[-1]['time'])
            total_days = (t2 - t1).days
        except Exception:
            pass

    calmar_ratio = 0
    if total_days > 0 and max_fl_pct > 0:
        annualized_return = (total_return_pct / 100) * (365 / total_days)
        calmar_ratio = annualized_return / (max_fl_pct / 100)

    drawdown_curve = _calc_drawdown_curve(combined_curve)

    # 组合级别胜率/盈亏比/期望值
    group_win_rate = (group_wins / group_decisions * 100) if group_decisions > 0 else 0

    # ★ 盈亏比：使用资金加权平均 PLR
    #   group_PLR = Σ(策略资金 × 策略PLR) / Σ(策略资金)
    #   这样增加低PLR策略的资金，组合PLR就会下降；增加高PLR策略的资金，组合PLR就会上升。
    #   旧方式（将所有交易混合计算）会被高频策略的交易笔数主导，
    #   且因为高胜率低PLR策略的总盈利/总亏损比值可能反而更高，导致调整资金方向相反。
    plr_total_weight = sum(w for w, _ in strategy_plr_weights)
    if plr_total_weight > 0 and strategy_plr_weights:
        group_plr = sum(w * plr for w, plr in strategy_plr_weights) / plr_total_weight
    else:
        group_plr = 0

    # 期望值：每笔交易的平均盈亏占总资金百分比
    #   数学上 EV = total_pnl / n / total_capital * 100，不受 PLR 计算方式影响
    total_win_dollars = sum(group_win_pnls)
    total_loss_dollars = sum(group_loss_pnls)
    avg_win_dollar = total_win_dollars / len(group_win_pnls) if group_win_pnls else 0
    avg_loss_dollar = total_loss_dollars / len(group_loss_pnls) if group_loss_pnls else 0
    gwr = group_win_rate / 100
    avg_win_pct = (avg_win_dollar / total_capital * 100) if total_capital > 0 else 0
    avg_loss_pct = (avg_loss_dollar / total_capital * 100) if total_capital > 0 else 0
    group_ev = gwr * avg_win_pct - (1 - gwr) * avg_loss_pct

    # ★ 资金加权平均空仓率 + 全资金利用率
    flat_total_weight = sum(w for w, _ in strategy_flat_weights)
    if flat_total_weight > 0 and strategy_flat_weights:
        group_flat_ratio = sum(w * fr for w, fr in strategy_flat_weights) / flat_total_weight
    else:
        group_flat_ratio = 0
    # capital_utilization = (1 - flat_ratio) × trading_capital / total_capital
    if total_capital > 0:
        capital_utilization = (1 - group_flat_ratio / 100) * trading_capital / total_capital * 100
    else:
        capital_utilization = 0

    # ★ Sharpe / Sortino（基于合并权益曲线的日频回报率）
    group_sharpe, group_sortino = _calc_sharpe_sortino(combined_curve)

    # ★ 同时空仓分布（事件扫描法）
    idle_distribution = _calc_idle_distribution(
        all_holding_intervals, len(strategies_info)
    )

    # ★ 组合回撤修复周期
    group_recovery = _calc_group_recovery(combined_curve)

    # ★ 同步回撤风险
    sync_drawdown = _calc_sync_drawdown(all_curves, start_year)

    # ★ 策略贡献度分析（边际计算时跳过，防止递归炸弹）
    if _skip_contribution:
        contribution = []
    else:
        contribution = _calc_contribution(
            strategies_info, per_strategy, start_year, decisions_map,
            total_capital, end_year=end_year
        )

    group_metrics = {
        'total_capital': round(total_capital, 2),
        'trading_capital': round(trading_capital, 2),
        'reserve_capital': round(reserve_capital, 2),
        'total_initial': round(total_capital, 2),
        'final_equity': round(final_equity, 2),
        'total_pnl': round(total_pnl, 2),
        'total_return_pct': round(total_return_pct, 2),
        'max_drawdown': round(max_dd, 2),
        'max_drawdown_pct': round(max_dd_pct, 2),
        'drawdown_start': dd_start,
        'drawdown_end': dd_end,
        'drawdown_duration_days': dd_days,
        'max_floating_loss': round(max_fl, 2),
        'max_floating_loss_pct': round(max_fl_pct, 2),
        'calmar_ratio': round(calmar_ratio, 2),
        'drawdown_curve': drawdown_curve,
        'total_days': total_days,
        'combined_curve': combined_curve,
        'strategy_count': len(strategies_info),
        'win_rate': round(group_win_rate, 2),
        'profit_loss_ratio': round(group_plr, 2),
        'expected_value': round(group_ev, 4),
        'decision_count': group_decisions,
        'flat_ratio': round(idle_distribution[0]['pct'], 2) if idle_distribution else 0,
        'avg_flat_ratio': round(group_flat_ratio, 2),
        'capital_utilization': round(capital_utilization, 2),
        'sharpe_ratio': float(group_sharpe),
        'sortino_ratio': float(group_sortino),
        'idle_distribution': idle_distribution,
        'group_recovery': group_recovery,
        'sync_drawdown': sync_drawdown,
        'contribution': contribution,
    }

    return group_metrics, per_strategy


def calculate_yearly_breakdown(strategies_info, decisions_map, total_capital, earliest_year):
    """
    计算年度收益明细（始终从最早年份到最新年份，不受日期筛选影响）。
    轻量级：直接构建合并曲线，不调用 calculate_group_metrics。
    """
    active_strategies = [s for s in strategies_info if s['initial_capital'] > 0]
    trading_capital = sum(s['initial_capital'] for s in active_strategies)
    reserve_capital = total_capital - trading_capital

    # ====== 快速构建合并资金曲线 + 收集浮亏事件 ======
    all_equity_points = {}  # {time_str: {sid: equity}}
    all_floating_events = []

    for s in strategies_info:
        # ★ 资金为 0 的策略不参与计算
        if s['initial_capital'] <= 0:
            continue

        all_decisions = decisions_map.get(s['id'])
        if not all_decisions:
            continue

        original_cap = s.get('original_capital', s['initial_capital'])
        cap_1x = original_cap
        for d in all_decisions:
            if d.get('exit_time') and d['exit_time'].year >= earliest_year:
                break
            if d.get('_is_simple_format'):
                bet = d.get('bet_pct')
                if bet and bet > 0:
                    cap_1x += cap_1x * d['pnl_pct'] / 100 * bet / 100
                else:
                    cap_1x += cap_1x * d['pnl_pct'] / 100
            else:
                cap_1x += d['total_pnl_usdt']

        cap_1x_run = cap_1x
        cap_lev = s['initial_capital']
        leverage = s.get('leverage', 1)

        filtered = [d for d in all_decisions if d.get('exit_time') and d['exit_time'].year >= earliest_year]
        for d in filtered:
            cap_lev_before = cap_lev

            if d.get('_is_simple_format'):
                # Simple 格式：从 pnl_pct + bet_pct 计算收益率
                bet = d.get('bet_pct')
                if bet and bet > 0:
                    r_1x = d['pnl_pct'] / 100 * bet / 100
                else:
                    r_1x = d['pnl_pct'] / 100
                cap_1x_base = cap_1x_run
            else:
                # ★ TV 格式：通过共享核心确定 1x 资金基数（信号资金优先）
                cap_1x_base = resolve_1x_capital(d, cap_1x_run)
                r_1x = d['total_pnl_usdt'] / cap_1x_base if cap_1x_base > 0 else 0

            r_lev = r_1x * leverage
            lev_pnl = cap_lev_before * r_lev

            adv_usdt_1x = d.get('total_adv_usdt', 0)
            if cap_1x_base > 0 and adv_usdt_1x < 0:
                adv_r_1x = adv_usdt_1x / cap_1x_base
                adv_r_lev = adv_r_1x * leverage
                leveraged_adv_usdt = cap_lev_before * adv_r_lev
                all_floating_events.append({
                    'entry_time': d['entry_time'],
                    'exit_time': d['exit_time'],
                    'adv_usdt': abs(leveraged_adv_usdt),
                })

            # ★ 更新 1x 资金线
            if d.get('_is_simple_format'):
                cap_1x_run += cap_1x_run * r_1x
            else:
                cap_1x_run = advance_1x_capital(d, cap_1x_run)
            cap_lev += lev_pnl

            t = d['exit_time']
            t_str = t.strftime('%Y-%m-%d %H:%M') if hasattr(t, 'strftime') else str(t)
            if t_str not in all_equity_points:
                all_equity_points[t_str] = {}
            all_equity_points[t_str][s['id']] = round(cap_lev, 2)

    if not all_equity_points:
        return []

    sorted_times = sorted(all_equity_points.keys(), key=_parse_time)

    # 构建合并曲线（仅含活跃策略）
    latest_equity = {s['id']: s['initial_capital'] for s in active_strategies}
    combined_curve = [{'time': f'{earliest_year}-01-01 00:00', 'equity': round(total_capital, 2)}]

    for t in sorted_times:
        for sid, eq in all_equity_points[t].items():
            latest_equity[sid] = eq
        total_eq = sum(latest_equity.values()) + reserve_capital
        combined_curve.append({'time': t, 'equity': round(total_eq, 2)})

    # ====== 按年分割 ======
    year_curves = OrderedDict()
    for point in combined_curve:
        try:
            yr = _parse_time(point['time']).year
        except Exception:
            continue
        if yr not in year_curves:
            year_curves[yr] = []
        year_curves[yr].append(point)

    # 预建浮亏事件按年份索引（加速查找）
    fl_by_year = {}
    for fe in all_floating_events:
        for yr in range(fe['entry_time'].year, fe['exit_time'].year + 1):
            if yr not in fl_by_year:
                fl_by_year[yr] = []
            fl_by_year[yr].append(fe)

    results = []
    running_capital = total_capital

    for yr, yr_curve in year_curves.items():
        year_end_equity = yr_curve[-1]['equity']
        year_pnl = year_end_equity - running_capital
        year_return = (year_pnl / running_capital * 100) if running_capital > 0 else 0

        full_yr_curve = [{'time': yr_curve[0]['time'], 'equity': running_capital}] + yr_curve
        _, yr_dd_pct, _, _, _ = _calc_drawdown(full_yr_curve)

        yr_fl_events = fl_by_year.get(yr, [])
        _, yr_fl_pct = _calc_group_floating_loss(yr_fl_events, full_yr_curve, running_capital) if yr_fl_events else (0, 0)

        results.append({
            'period': str(yr),
            'pnl': round(year_pnl, 2),
            'return_pct': round(year_return, 2),
            'capital_start': round(running_capital, 2),
            'capital_end': round(year_end_equity, 2),
            'max_drawdown_pct': round(yr_dd_pct, 2),
            'max_floating_loss_pct': round(yr_fl_pct, 2),
        })
        running_capital = year_end_equity

    return results


# ============================== 轻量级单策略指标 ==============================

def _lightweight_metrics(decisions, initial_capital, leverage, capital_1x_start=None):
    """
    轻量级策略指标计算 —— 双资金线模型，不修改原始 decision 对象。
    """
    if not decisions:
        return {
            'total_pnl': 0, 'total_return_pct': 0, 'max_drawdown_pct': 0,
            'win_rate': 0, 'profit_loss_ratio': 0, 'decision_count': 0,
            'max_floating_loss_pct': 0, 'flat_ratio': 0,
            'equity_curve': OrderedDict(), 'floating_events': [],
            'wins': 0, 'win_pcts': [], 'loss_pcts': [],
            'win_pnls': [], 'loss_pnls': [],
        }

    if capital_1x_start is None:
        capital_1x_start = initial_capital

    capital_1x = capital_1x_start
    capital_lev = initial_capital
    curve = OrderedDict()

    wins = 0
    win_pcts = []
    loss_pcts = []
    win_pnls = []   # 每笔盈利的美元金额
    loss_pnls = []  # 每笔亏损的美元金额（正数）

    max_floating_loss_pct = 0.0
    floating_events = []

    for d in decisions:
        cap_lev_before = capital_lev

        if d.get('_is_simple_format'):
            # Simple 格式：有 bet_pct 时按仓位比例折算，否则全仓
            bet = d.get('bet_pct')
            if bet and bet > 0:
                r_1x = d['pnl_pct'] / 100 * bet / 100
            else:
                r_1x = d['pnl_pct'] / 100
            cap_1x_base = capital_1x
            # 反算 USDT 盈亏（lightweight 不修改原 decision，仅本地使用）
            pnl_usdt = cap_1x_base * r_1x
        else:
            # ★ TV 格式：通过共享核心确定 1x 资金基数（信号资金优先）
            cap_1x_base = resolve_1x_capital(d, capital_1x)
            r_1x = d['total_pnl_usdt'] / cap_1x_base if cap_1x_base > 0 else 0
            pnl_usdt = d['total_pnl_usdt']
        r_lev = r_1x * leverage
        lev_pnl = cap_lev_before * r_lev
        lev_pct = r_lev * 100

        if lev_pnl > 0:
            wins += 1
            win_pcts.append(lev_pct)
            win_pnls.append(lev_pnl)
        else:
            loss_pcts.append(lev_pct)
            loss_pnls.append(abs(lev_pnl))

        adv_usdt_1x = d.get('total_adv_usdt', 0)
        if cap_1x_base > 0 and adv_usdt_1x != 0:
            adv_r_1x = adv_usdt_1x / cap_1x_base
            adv_r_lev = adv_r_1x * leverage
            leveraged_adv_pct = adv_r_lev * 100
            leveraged_adv_usdt = cap_lev_before * adv_r_lev

            if leveraged_adv_pct < max_floating_loss_pct:
                max_floating_loss_pct = leveraged_adv_pct

            if adv_usdt_1x < 0:
                floating_events.append({
                    'entry_time': d['entry_time'],
                    'exit_time': d['exit_time'],
                    'adv_usdt': abs(leveraged_adv_usdt),
                })

        # ★ 更新 1x 资金线
        if d.get('_is_simple_format'):
            # Simple 格式：lightweight 不修改原 decision，直接用本地反算值推进
            capital_1x += pnl_usdt
        else:
            capital_1x = advance_1x_capital(d, capital_1x)
        capital_lev += lev_pnl
        # 安全下限：杠杆资金线不低于 0（已爆仓则不再复利），与 metrics.py 保持一致
        if capital_lev < 0:
            capital_lev = 0

        t = d['exit_time']
        t_str = t.strftime('%Y-%m-%d %H:%M') if hasattr(t, 'strftime') else str(t)
        curve[t_str] = round(capital_lev, 2)

    n = len(decisions)
    total_pnl = capital_lev - initial_capital
    total_return_pct = total_pnl / initial_capital * 100 if initial_capital > 0 else 0
    win_rate = wins / n * 100 if n > 0 else 0

    avg_win = sum(win_pcts) / len(win_pcts) if win_pcts else 0
    avg_loss = abs(sum(loss_pcts) / len(loss_pcts)) if loss_pcts else 0
    plr = avg_win / avg_loss if avg_loss > 0 else 0
    wr = win_rate / 100  # 转换为 0~1
    ev = wr * avg_win - (1 - wr) * avg_loss

    peak = initial_capital
    max_dd_pct = 0
    for eq in curve.values():
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        if dd > max_dd_pct:
            max_dd_pct = dd

    # ---- 空仓时间占比（与 metrics.py _calculate_flat_ratio 同口径）----
    flat_ratio = 0.0
    if len(decisions) >= 2:
        total_start = decisions[0]['entry_time']
        total_end = decisions[-1]['exit_time']
        total_duration = (total_end - total_start).total_seconds()
        if total_duration > 0:
            flat_seconds = 0
            for i in range(len(decisions) - 1):
                gap = (decisions[i + 1]['entry_time'] - decisions[i]['exit_time']).total_seconds()
                if gap > 0:
                    flat_seconds += gap
            flat_ratio = flat_seconds / total_duration

    return {
        'total_pnl': round(total_pnl, 2),
        'total_return_pct': round(total_return_pct, 2),
        'max_drawdown_pct': round(max_dd_pct, 2),
        'win_rate': round(win_rate, 2),
        'profit_loss_ratio': round(plr, 2),
        'expected_value': round(ev, 4),
        'decision_count': n,
        'max_floating_loss_pct': round(max_floating_loss_pct, 2),
        'flat_ratio': round(flat_ratio * 100, 2),
        'equity_curve': curve,
        'floating_events': floating_events,
        'wins': wins,
        'win_pcts': win_pcts,
        'loss_pcts': loss_pcts,
        'win_pnls': win_pnls,
        'loss_pnls': loss_pnls,
    }


# ============================== 组合浮亏计算 ==============================

def _calc_group_floating_loss(floating_events, combined_curve, total_capital):
    """组合最大浮亏（扫描线算法）"""
    if not floating_events or total_capital <= 0:
        return 0, 0

    equity_timeline = []
    for point in combined_curve:
        t = _parse_time(point['time'])
        equity_timeline.append((t, point['equity']))

    events = []
    for fe in floating_events:
        entry = fe['entry_time']
        exit_t = fe['exit_time']
        adv = fe['adv_usdt']
        events.append((entry, adv))
        events.append((exit_t, -adv))

    events.sort(key=lambda x: x[0])

    current_sum = 0
    max_pct = 0
    max_pct_usdt = 0

    for event_time, delta in events:
        current_sum += delta
        if current_sum > 0:
            equity = _lookup_equity(equity_timeline, event_time, total_capital)
            if equity > 0:
                pct = current_sum / equity * 100
                if pct > max_pct:
                    max_pct = pct
                    max_pct_usdt = current_sum

    return round(max_pct_usdt, 2), round(max_pct, 2)


def _lookup_equity(equity_timeline, target_time, default):
    """二分查找最近的权益值"""
    if not equity_timeline:
        return default
    lo, hi = 0, len(equity_timeline) - 1
    if target_time < equity_timeline[0][0]:
        return default
    if target_time >= equity_timeline[-1][0]:
        return equity_timeline[-1][1]
    while lo <= hi:
        mid = (lo + hi) // 2
        if equity_timeline[mid][0] <= target_time:
            lo = mid + 1
        else:
            hi = mid - 1
    return equity_timeline[hi][1] if hi >= 0 else default


# ============================== 内部工具函数 ==============================

def _base_strategy(s):
    return {
        'id': s['id'],
        'name': s['name'],
        'version': s.get('version', ''),
        'pair': s.get('pair', ''),
        'market_type': s.get('market_type', 'swap'),
        'initial_capital': s['initial_capital'],
        'leverage': s.get('leverage', 1),
        'strategy_type': s.get('strategy_type', ''),
    }


def _error_strategy(s, msg):
    return {**_base_strategy(s), 'error': msg}


def _parse_time(t_str):
    if isinstance(t_str, datetime):
        return t_str
    try:
        return datetime.strptime(t_str, '%Y-%m-%d %H:%M')
    except Exception:
        try:
            return datetime.strptime(t_str.split('（')[0], '%Y-%m-%d %H:%M')
        except Exception:
            return datetime.now()


def _calc_drawdown_curve(curve):
    if not curve:
        return []
    result = []
    peak = curve[0]['equity']
    for point in curve:
        eq = point['equity']
        if eq > peak:
            peak = eq
        dd_pct = -((peak - eq) / peak * 100) if peak > 0 else 0
        result.append({'time': point['time'], 'drawdown': round(float(dd_pct), 2)})
    return result


def _calc_drawdown(curve):
    """最大回撤（peak-based 标准算法）。"""
    if len(curve) < 2:
        return 0, 0, None, None, 0

    peak = curve[0]['equity']
    peak_time = curve[0]['time']
    max_dd = 0
    max_dd_pct = 0
    dd_start = None
    dd_end = None

    for point in curve[1:]:
        eq = point['equity']
        t = point['time']
        if eq > peak:
            peak = eq
            peak_time = t
        dd = peak - eq
        if dd > 0:
            dd_pct = dd / peak * 100 if peak > 0 else 0
            if dd_pct > max_dd_pct:
                max_dd = dd
                max_dd_pct = dd_pct
                dd_start = peak_time
                dd_end = t

    dd_days = 0
    if dd_start and dd_end:
        try:
            t1 = _parse_time(dd_start)
            t2 = _parse_time(dd_end)
            dd_days = (t2 - t1).days
        except Exception:
            pass

    return max_dd, max_dd_pct, dd_start, dd_end, dd_days


def _empty_group_metrics(total_capital):
    return {
        'total_capital': round(total_capital, 2),
        'trading_capital': 0,
        'reserve_capital': round(total_capital, 2),
        'total_initial': round(total_capital, 2),
        'final_equity': round(total_capital, 2),
        'total_pnl': 0,
        'total_return_pct': 0,
        'max_drawdown': 0,
        'max_drawdown_pct': 0,
        'drawdown_start': None,
        'drawdown_end': None,
        'drawdown_duration_days': 0,
        'max_floating_loss': 0,
        'max_floating_loss_pct': 0,
        'calmar_ratio': 0,
        'total_days': 0,
        'combined_curve': [],
        'drawdown_curve': [],
        'strategy_count': 0,
        'win_rate': 0,
        'profit_loss_ratio': 0,
        'expected_value': 0,
        'decision_count': 0,
        'flat_ratio': 0,
        'avg_flat_ratio': 0,
        'capital_utilization': 0,
        'sharpe_ratio': 0.0,
        'sortino_ratio': 0.0,
        'idle_distribution': [],
        'group_recovery': {
            'max_recovery_days': 0, 'recovery_start': None, 'recovery_end': None,
            'is_recovering': False, 'current_recovery_days': 0,
        },
        'sync_drawdown': {'distribution': [], 'max_sync_depth': 0, 'worst_period': None},
        'contribution': [],
    }


def _calc_sharpe_sortino(combined_curve):
    """
    基于日频权益回报率计算组合 Sharpe 和 Sortino ratio。
    复用 forward_fill_daily() 构建日频序列。
    """
    import math

    if len(combined_curve) < 3:
        return 0.0, 0.0

    # 提取有效时间点
    points = []
    for p in combined_curve:
        if p['time'] is None:
            continue
        try:
            t = _parse_time(p['time'])
            points.append((t, p['equity']))
        except Exception:
            continue

    if len(points) < 2:
        return 0.0, 0.0

    daily = forward_fill_daily(points)
    if len(daily) < 3:
        return 0.0, 0.0

    daily_equity = [eq for _, eq in daily]

    # 日频收益率
    daily_returns = []
    for i in range(1, len(daily_equity)):
        prev = daily_equity[i - 1]
        if prev > 0:
            daily_returns.append((daily_equity[i] - prev) / prev)
        else:
            daily_returns.append(0.0)

    if not daily_returns:
        return 0.0, 0.0

    n = len(daily_returns)
    mean_r = sum(daily_returns) / n

    # Sharpe
    variance = sum((r - mean_r) ** 2 for r in daily_returns) / n
    std_r = math.sqrt(variance) if variance > 0 else 0
    sharpe = (mean_r / std_r * math.sqrt(365)) if std_r > 0 else 0.0

    # Sortino
    downside_sq = [r ** 2 for r in daily_returns if r < 0]
    if downside_sq:
        downside_var = sum(downside_sq) / n
        downside_std = math.sqrt(downside_var) if downside_var > 0 else 0
        sortino = (mean_r / downside_std * math.sqrt(365)) if downside_std > 0 else 0.0
    else:
        sortino = 0.0

    return round(sharpe, 2), round(sortino, 2)


def _calc_group_recovery(combined_curve):
    """
    缺漏四：组合回撤修复周期。

    扫描合并权益曲线，计算：
    - max_recovery_days：最长一次从谷底回到前峰的天数
    - recovery_start/end：对应的起止日期
    - is_recovering：当前是否仍在回撤中
    - current_recovery_days：如果 is_recovering，已持续天数
    """
    points = []
    for p in combined_curve:
        if p['time'] is None:
            continue
        try:
            t = _parse_time(p['time'])
            points.append((t, p['equity']))
        except Exception:
            continue

    daily = forward_fill_daily(points)
    if len(daily) < 2:
        return {
            'max_recovery_days': 0,
            'recovery_start': None,
            'recovery_end': None,
            'is_recovering': False,
            'current_recovery_days': 0,
        }

    peak = daily[0][1]
    trough_date = None           # 回撤开始日（peak 后第一次下跌的日期）
    max_recovery = 0
    recovery_start = None
    recovery_end = None

    for date, equity in daily:
        if equity >= peak:
            # 新高——如果之前在回撤中，结算修复周期
            if trough_date is not None:
                recovery_days = (date - trough_date).days
                if recovery_days > max_recovery:
                    max_recovery = recovery_days
                    recovery_start = str(trough_date)
                    recovery_end = str(date)
            peak = equity
            trough_date = None
        else:
            if trough_date is None:
                trough_date = date  # 回撤开始

    # 判断是否当前正在回撤中
    is_recovering = trough_date is not None
    current_recovery_days = 0
    if is_recovering:
        current_recovery_days = (daily[-1][0] - trough_date).days

    return {
        'max_recovery_days': max_recovery,
        'recovery_start': recovery_start,
        'recovery_end': recovery_end,
        'is_recovering': is_recovering,
        'current_recovery_days': current_recovery_days,
    }


def _calc_sync_drawdown(all_curves, start_year, threshold_pct=3.0):
    """
    缺漏五：同步回撤风险。

    为每个策略构建独立日频权益曲线，按日扫描同时处于回撤的策略数量。
    回撤定义：(peak - equity) / peak > threshold_pct / 100

    返回：
    - distribution: [{count: n, label: 'N个策略回撤', pct: X, days: Y}, ...]
    - max_sync_depth: 所有策略同时回撤时的资金加权最深回撤幅度
    - worst_period: 最严峻同步回撤区间 {start, end, depth, count}
    """
    from datetime import timedelta

    threshold = threshold_pct / 100.0
    strategy_count = len(all_curves)

    if strategy_count < 2:
        return {'distribution': [], 'max_sync_depth': 0, 'worst_period': None}

    # 为每策略构建日频权益曲线
    strategy_dailies = []   # [(initial_cap, [(date, equity), ...]), ...]
    global_start = None
    global_end = None

    for init_cap, curve_dict in all_curves:
        if not curve_dict:
            strategy_dailies.append((init_cap, []))
            continue

        points = []
        for time_str, equity in curve_dict.items():
            try:
                t = _parse_time(time_str)
                if t.year >= start_year:
                    points.append((t, equity))
            except Exception:
                continue

        if not points:
            strategy_dailies.append((init_cap, []))
            continue

        # 加上 start_year 起点
        start_dt = datetime(start_year, 1, 1)
        if points[0][0] > start_dt:
            points.insert(0, (start_dt, init_cap))

        daily = forward_fill_daily(points)
        strategy_dailies.append((init_cap, daily))

        if daily:
            sd, ed = daily[0][0], daily[-1][0]
            if global_start is None or sd < global_start:
                global_start = sd
            if global_end is None or ed > global_end:
                global_end = ed

    if global_start is None or global_end is None:
        return {'distribution': [], 'max_sync_depth': 0, 'worst_period': None}

    # 为每策略建立日期→权益的映射 + 逐日 peak 追踪
    # 先转换为 dict 加速查找
    strategy_maps = []
    for init_cap, daily in strategy_dailies:
        d_map = {}
        for dt, eq in daily:
            d_map[dt] = eq
        strategy_maps.append((init_cap, d_map))

    total_days = (global_end - global_start).days + 1
    if total_days < 1:
        return {'distribution': [], 'max_sync_depth': 0, 'worst_period': None}

    # 逐日扫描
    duration_by_count = {}  # {count: days}
    for i in range(strategy_count + 1):
        duration_by_count[i] = 0

    peaks = [cap for cap, _ in strategy_maps]  # 每策略的历史峰值
    max_sync_depth = 0.0
    worst_period = None
    worst_current = None  # 当前连续高同步回撤段

    current_date = global_start
    while current_date <= global_end:
        in_drawdown_count = 0
        weighted_dd_sum = 0.0
        total_weight = 0.0

        for i, (init_cap, d_map) in enumerate(strategy_maps):
            equity = d_map.get(current_date)
            if equity is None:
                # 该策略在此日期无数据，用 init_cap（视为未启动，不算回撤）
                continue

            # 更新 peak
            if equity > peaks[i]:
                peaks[i] = equity

            # 判定是否在回撤中
            if peaks[i] > 0:
                dd_pct = (peaks[i] - equity) / peaks[i]
                if dd_pct > threshold:
                    in_drawdown_count += 1
                    weighted_dd_sum += dd_pct * init_cap
                    total_weight += init_cap

        duration_by_count[in_drawdown_count] += 1

        # 跟踪最严峻的同步回撤（3+ 策略同时回撤）
        high_sync = in_drawdown_count >= min(3, strategy_count)
        if high_sync:
            depth = weighted_dd_sum / total_weight * 100 if total_weight > 0 else 0
            if depth > max_sync_depth:
                max_sync_depth = depth

            if worst_current is None:
                worst_current = {
                    'start': str(current_date),
                    'end': str(current_date),
                    'max_depth': depth,
                    'max_count': in_drawdown_count,
                }
            else:
                worst_current['end'] = str(current_date)
                if depth > worst_current['max_depth']:
                    worst_current['max_depth'] = depth
                if in_drawdown_count > worst_current['max_count']:
                    worst_current['max_count'] = in_drawdown_count
        else:
            if worst_current is not None:
                if worst_period is None or worst_current['max_depth'] > worst_period['max_depth']:
                    worst_period = worst_current
                worst_current = None

        current_date += timedelta(days=1)

    # 收尾
    if worst_current is not None:
        if worst_period is None or worst_current['max_depth'] > worst_period['max_depth']:
            worst_period = worst_current

    # 构建分布
    distribution = []
    for count in range(strategy_count + 1):
        days = duration_by_count[count]
        pct = round(days / total_days * 100, 1) if total_days > 0 else 0
        if count == 0:
            label = '均未回撤'
        elif count == strategy_count:
            label = '全部同时回撤'
        else:
            label = f'{count}个同时回撤'
        distribution.append({'count': count, 'label': label, 'pct': pct, 'days': days})

    return {
        'distribution': distribution,
        'max_sync_depth': round(max_sync_depth, 2),
        'worst_period': worst_period,
        'threshold_pct': threshold_pct,
    }


def _calc_contribution(strategies_info, per_strategy, start_year, decisions_map,
                        total_capital, end_year=None):
    """
    缺漏三：策略贡献度分析。

    1. 贡献占比：正/负分开归一化（不做 pnl/total_pnl 简单除法）
    2. 资金效率：各策略的 return_pct
    3. 边际贡献：排除策略 i 后组合 Sortino/回撤的变化（配资归入备用金）
    """
    result = []
    total_pnl = sum(ps.get('total_pnl', 0) for ps in per_strategy)

    # 贡献度 = 策略PnL / 组合总PnL × 100%
    # 正收益策略显示正贡献，负收益策略显示负贡献，加总恒等于 100%
    # 边界：组合总 PnL ≈ 0 时无法归因，标记为 indeterminate
    contribution_map = {}
    if abs(total_pnl) > 0.01:  # 组合有实质盈亏时才计算
        for i, ps in enumerate(per_strategy):
            pnl = ps.get('total_pnl', 0)
            share = round(pnl / total_pnl * 100, 1)
            contribution_map[i] = {
                'type': 'positive' if pnl >= 0 else 'negative',
                'share_pct': abs(share),
            }

    # 边际贡献：排除每个策略后重新计算
    marginal = {}
    for i, s in enumerate(strategies_info):
        if s['initial_capital'] <= 0:
            continue

        # 排除策略 i，其配资归入备用金
        remaining = [st for j, st in enumerate(strategies_info) if j != i]
        if not remaining:
            continue

        # 总资金不变，排除策略的配资变成备用金
        try:
            gm_excl, _ = calculate_group_metrics(
                remaining, start_year, decisions_map, total_capital,
                end_year=end_year, _skip_contribution=True
            )
            marginal[i] = {
                'sortino_without': gm_excl.get('sortino_ratio', 0),
                'max_dd_without': gm_excl.get('max_drawdown_pct', 0),
                'return_without': gm_excl.get('total_return_pct', 0),
            }
        except Exception:
            marginal[i] = None

    # 组装结果
    for i, ps in enumerate(per_strategy):
        entry = {
            'name': ps.get('name', ''),
            'total_pnl': ps.get('total_pnl', 0),
            'total_return_pct': ps.get('total_return_pct', 0),
        }
        # 贡献占比
        contrib = contribution_map.get(i)
        if contrib:
            entry['contribution_type'] = contrib['type']
            entry['contribution_pct'] = contrib['share_pct']
        else:
            entry['contribution_type'] = 'zero'
            entry['contribution_pct'] = 0

        # 边际贡献
        mg = marginal.get(i)
        if mg:
            entry['marginal'] = mg
        else:
            entry['marginal'] = None

        result.append(entry)

    return result


def _calc_idle_distribution(holding_intervals, strategy_count):
    """
    事件扫描法：计算同时持仓策略数量的时间分布。

    参数：
    - holding_intervals: [(entry_time, exit_time), ...] 所有策略的持仓区间
    - strategy_count: 总策略数

    返回：
    [
        {'active': 0, 'label': '全部空仓', 'pct': 35.8, 'days': 733},
        {'active': 1, 'label': '1个持仓',  'pct': 28.5, 'days': 583},
        ...
    ]
    """
    if not holding_intervals or strategy_count <= 0:
        return []

    # 构建事件列表：入场 +1，出场 -1
    events = []
    for entry, exit_t in holding_intervals:
        events.append((entry, 1))
        events.append((exit_t, -1))

    # 按时间排序（同一时刻先处理出场再处理入场，避免瞬时重叠高估）
    events.sort(key=lambda e: (e[0], e[1]))

    # 确定总时间跨度
    all_times = [t for t, _ in events]
    span_start = min(all_times)
    span_end = max(all_times)
    total_seconds = (span_end - span_start).total_seconds()
    if total_seconds <= 0:
        return []

    # 扫描事件，累计各活跃级别的持续时间
    buckets = [0.0] * (strategy_count + 1)  # buckets[i] = 活跃数为i的总秒数
    active = 0
    prev_time = span_start

    for t, delta in events:
        duration = (t - prev_time).total_seconds()
        if duration > 0:
            # 限制 active 在 [0, strategy_count] 范围内（防御性）
            idx = max(0, min(active, strategy_count))
            buckets[idx] += duration
        active += delta
        prev_time = t

    # 转换为百分比和天数
    result = []
    for i in range(strategy_count + 1):
        pct = buckets[i] / total_seconds * 100
        days = buckets[i] / 86400
        if i == 0:
            label = '全部空仓'
        elif i == strategy_count:
            label = '全部持仓'
        else:
            label = f'{i}个持仓'
        result.append({
            'active': i,
            'label': label,
            'pct': round(pct, 1),
            'days': round(days, 1),
        })

    return result
