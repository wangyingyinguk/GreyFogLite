"""灰雾 — Rebalance Blueprint（动态调仓模块）"""

import logging
import os
import json
import math
import copy
import time as _time
from datetime import datetime

from flask import Blueprint, render_template, request, jsonify
from config import TRADE_LISTS_DIR, REBALANCED_DIR
from core.data_io import (load_strategies, get_strategy, load_groups, get_group, update_group)
from core.parser import parse_trade_list
from core.metrics import identify_decisions, calculate_metrics
from core.cache import cached_parse, cached_decisions
from core.regime_trade_analyzer import (
    list_rebalanced, load_rebalanced, delete_rebalanced,
    apply_rebalance_to_decisions, compute_comparison,
)
from core.group_rebalance import backtest_group_rebalance
from core.regression_engine import (
    match_decisions_multi_tf, REGRESSION_FEATURES,
    get_cached_regression_result,
)

log = logging.getLogger('greyfog.bp.rebalance')

bp = Blueprint('rebalance', __name__)


# ============================== 共享辅助函数 ==============================

def _clean_curve(curve, max_pts=300):
    """裁剪资金曲线到最多 max_pts 个点，返回精简字典列表。"""
    pts = curve[-max_pts:] if len(curve) > max_pts else curve
    return [{'date': str(p.get('date', '')), 'equity': p.get('equity', 0)} for p in pts]


# ============================== 组合调仓 ==============================

def _build_group_context(group_id):
    """构建组合调仓所需的上下文（group, strategies_info, decisions_map, start_year）。"""
    group = get_group(group_id)
    if not group:
        return None, None, None, None, '策略组不存在'

    strategies = load_strategies()
    group_strategies = [s for s in strategies if s['id'] in group.get('strategy_ids', [])]

    saved_alloc = group.get('saved_allocations', {})
    total_capital = group.get('saved_total_capital', None) or group['total_capital']

    adjusted_strategies = []
    for s in group_strategies:
        s_adj = dict(s)
        s_adj['original_capital'] = s['initial_capital']
        if str(s['id']) in saved_alloc:
            s_adj['initial_capital'] = saved_alloc[str(s['id'])]
        adjusted_strategies.append(s_adj)

    decisions_map = {}
    all_years = set()
    for s in adjusted_strategies:
        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(filepath):
            try:
                decisions = cached_decisions(filepath)
                decisions_map[s['id']] = decisions
                years = set(d['exit_time'].year for d in decisions if d.get('exit_time'))
                all_years.update(years)
            except Exception:
                log.debug('加载决策失败 strategy=%s', s.get('name', s['id']))

    start_year = min(all_years) if all_years else 2024

    return group, adjusted_strategies, decisions_map, start_year, None


@bp.route('/api/group/<int:group_id>/rebalance-backtest', methods=['POST'])
def api_group_rebalance_backtest(group_id):
    """组合级回测：原始配比 vs 前置市场环境动态调仓后。"""
    group, strategies, decisions_map, start_year, err = _build_group_context(group_id)
    if err:
        return jsonify({'success': False, 'error': err}), 404

    data = request.get_json(silent=True) or {}
    req_start = data.get('start_year', start_year)
    req_end = data.get('end_year', None)

    total_capital = group.get('saved_total_capital', None) or group['total_capital']

    try:
        result = backtest_group_rebalance(
            strategies, decisions_map, total_capital,
            start_year=req_start, end_year=req_end
        )
        return jsonify({'success': True, **result})
    except Exception as e:
        log.exception('组合调仓回测失败 group_id=%s', group_id)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/group/<int:group_id>/rebalance-apply', methods=['POST'])
def api_group_rebalance_apply(group_id):
    """应用调仓建议到 saved_allocations。"""
    group = get_group(group_id)
    if not group:
        return jsonify({'success': False, 'error': '策略组不存在'}), 404

    data = request.get_json(silent=True) or {}
    new_allocations = data.get('allocations', {})
    if not new_allocations:
        return jsonify({'success': False, 'error': '缺少 allocations 参数'}), 400

    group['saved_allocations'] = {str(k): float(v) for k, v in new_allocations.items()}
    update_group(group_id, group)

    return jsonify({'success': True, 'message': '调仓配比已保存'})


@bp.route('/api/groups-list')
def api_groups_list():
    """轻量组合列表，供动态调仓页面下拉框使用。"""
    groups = load_groups()
    strategies = load_strategies()
    sid_name = {s['id']: s['name'] for s in strategies}

    sid_type = {s['id']: s.get('strategy_type', 'mean_reversion') for s in strategies}

    result = []
    for g in groups:
        sids = g.get('strategy_ids', [])
        plans = g.get('plans', [])
        result.append({
            'id': g['id'],
            'name': g['name'],
            'total_capital': g.get('total_capital', 0),
            'strategy_ids': sids,
            'strategy_names': {sid: sid_name.get(sid, f'#{sid}') for sid in sids},
            'strategy_types': {sid: sid_type.get(sid, 'mean_reversion') for sid in sids},
            'plans': [{'id': p['id'], 'name': p['name'],
                        'allocations': p.get('allocations', {}),
                        'total_capital': p.get('total_capital', 0)} for p in plans],
            'saved_allocations': g.get('saved_allocations', {}),
            'saved_total_capital': g.get('saved_total_capital', None),
            'final_plan_id': g.get('final_plan_id', None),
        })
    return jsonify({'success': True, 'groups': result})


@bp.route('/api/rebalance/group-backtest', methods=['POST'])
def api_rebalance_group_backtest():
    """组合调仓回测（独立工作台版），支持指定方案和策略子集。"""
    data = request.get_json(silent=True) or {}
    group_id = data.get('group_id')
    if not group_id:
        return jsonify({'success': False, 'error': '缺少 group_id'}), 400

    group, strategies, decisions_map, start_year, err = _build_group_context(group_id)
    if err:
        return jsonify({'success': False, 'error': err}), 404

    # —— 方案覆盖 ——
    plan_id = data.get('plan_id')
    if plan_id is not None:
        plans = group.get('plans', [])
        plan = next((p for p in plans if p['id'] == plan_id), None)
        if plan:
            plan_alloc = plan.get('allocations', {})
            plan_total = plan.get('total_capital', None)
            # 用方案配比覆盖策略资金
            for s in strategies:
                if str(s['id']) in plan_alloc:
                    s['initial_capital'] = plan_alloc[str(s['id'])]
            if plan_total:
                group['total_capital'] = plan_total

    # —— 调仓方案加载 ——
    rb_plan_ids = data.get('rb_plan_ids', {})  # {"strategy_id": "rb_id"}
    rb_plans = {}
    if rb_plan_ids:
        for sid_str, rb_id in rb_plan_ids.items():
            rd = load_rebalanced(rb_id)
            if rd:
                rb_plans[int(sid_str)] = rd

    # —— 策略子集过滤 ——
    filter_sids = data.get('strategy_ids')
    if filter_sids:
        filter_set = set(filter_sids)
        strategies = [s for s in strategies if s['id'] in filter_set]
        decisions_map = {k: v for k, v in decisions_map.items() if k in filter_set}

    if not strategies:
        return jsonify({'success': False, 'error': '无有效策略参与回测'}), 400

    total_capital = group.get('saved_total_capital', None) or group['total_capital']
    req_start = data.get('start_year', start_year)
    req_end = data.get('end_year', None)

    try:
        result = backtest_group_rebalance(
            strategies, decisions_map, total_capital,
            start_year=req_start, end_year=req_end,
            rb_plans=rb_plans if rb_plans else None
        )
        return jsonify({'success': True, **result})
    except Exception as e:
        log.exception('独立工作台回测失败 group_id=%s', data.get('group_id'))
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/rebalance')
def rebalance_page():
    """动态调仓模块（回归驱动的仓位优化 + 回测对比）"""
    all_strategies = load_strategies()

    # 构建有交易记录的策略列表
    strategies = []
    for s in all_strategies:
        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(filepath):
            strategies.append({
                'id': s['id'],
                'name': s['name'],
                'pair': s.get('pair', 'BTC-USDT'),
                'timeframe': s.get('timeframe', ''),
                'strategy_type': s.get('strategy_type', ''),
                'decision_count': s.get('decision_count', 0),
            })
    # 组合列表（组合调仓模式使用）
    groups = load_groups()
    groups_for_tpl = []
    sid_name = {s['id']: s['name'] for s in all_strategies}
    for g in groups:
        sids = g.get('strategy_ids', [])
        groups_for_tpl.append({
            'id': g['id'],
            'name': g['name'],
            'total_capital': g.get('total_capital', 0),
            'strategy_ids': sids,
            'strategy_names': {str(sid): sid_name.get(sid, f'#{sid}') for sid in sids},
            'plans': g.get('plans', []),
            'saved_allocations': g.get('saved_allocations', {}),
            'saved_total_capital': g.get('saved_total_capital', None),
            'final_plan_id': g.get('final_plan_id', None),
        })

    return render_template('rebalance.html', strategies=strategies,
                           groups=groups_for_tpl)


@bp.route('/api/rebalance/regression-preview', methods=['POST'])
def api_rebalance_regression_preview():
    """
    回归驱动的调仓回测预览。

    输入:
      strategy_id: int
      rules: list[{feature, timeframe, sub_strategy, buckets: [{lo, hi, position_pct}]}]
      merge_mode: 'conservative' | 'multiply'
    输出:
      comparison + equity_curves + yearly + worst10
    """
    data = request.get_json() or {}
    strategy_id = data.get('strategy_id')
    rules = data.get('rules', [])
    merge_mode = data.get('merge_mode', 'conservative')
    pos_floor = max(1, min(100, int(data.get('pos_floor', 20))))
    pos_ceil = max(100, min(500, int(data.get('pos_ceil', 200))))
    min_signals = max(1, min(20, int(data.get('min_signals', 5))))

    if not strategy_id or not rules:
        return jsonify({'success': False, 'error': '缺少策略ID或规则'}), 400

    strategy = get_strategy(int(strategy_id))
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    if not os.path.exists(filepath):
        return jsonify({'success': False, 'error': '交易清单文件不存在'}), 404

    try:
        df = cached_parse(filepath)
        all_decisions = identify_decisions(df)
        if not all_decisions:
            return jsonify({'success': False, 'error': '无交易决策'}), 400

        # 收集所需的 timeframes
        pair = strategy.get('pair', 'BTC-USDT')
        tfs = list(set(r['timeframe'] for r in rules if r.get('timeframe')))

        # T-1 指标匹配
        matched = match_decisions_multi_tf(all_decisions, pair=pair, timeframes=tfs)

        # 为每笔交易应用规则 → 计算仓位
        adjustments = {}
        for d in matched:
            did = d['decision_id']
            tf_features = d.get('_tf_features', {})
            sub_strat = d.get('sub_strategy', '')
            positions = []

            for rule in rules:
                if not rule.get('enabled', True):
                    continue
                # 子策略过滤（如果规则指定了子策略且不是"全部"）
                rule_sub = rule.get('sub_strategy', '全部')
                if rule_sub != '全部' and rule_sub != sub_strat:
                    continue

                feat_meta = REGRESSION_FEATURES.get(rule['feature'])
                if not feat_meta:
                    continue
                col = feat_meta['col']
                val = tf_features.get(rule['timeframe'], {}).get(col)
                if val is None:
                    continue

                # 查找落入哪个桶
                for bucket in rule.get('buckets', []):
                    lo = bucket.get('lo')
                    hi = bucket.get('hi')
                    in_bucket = True
                    if lo is not None and val <= lo:
                        in_bucket = False
                    if hi is not None and val > hi:
                        in_bucket = False
                    # 最低桶特殊处理：lo=None 代表 -inf
                    if lo is None and hi is not None and val > hi:
                        in_bucket = False
                    # 最高桶特殊处理：hi=None 代表 +inf
                    if hi is None and lo is not None and val <= lo:
                        in_bucket = False

                    if in_bucket:
                        positions.append(bucket.get('position_pct', 100))
                        break

            # 合并多指标仓位
            non_neutral = [p for p in positions if p != 100]
            if positions and len(non_neutral) >= min_signals:
                if merge_mode == 'smart':
                    # ── 智能合并 v2 ──
                    # 减仓：乘法（复合危险信号）
                    # 加仓：加法 + tanh 软压缩（防止多信号爆炸）
                    reduces = [p for p in positions if p < 100]
                    adds = sorted([p for p in positions if p > 100],
                                  key=lambda x: x - 100, reverse=True)

                    # Step 1: 减仓乘法（安全优先，不限数量）
                    base = 100.0
                    for p in reduces:
                        base *= (p / 100.0)

                    # Step 2: 加仓加法 + 衰减（top-3）
                    add_delta = 0
                    for i, p in enumerate(adds[:3]):
                        decay = 1.0 / (i + 1)  # 1.0, 0.5, 0.33
                        add_delta += (p - 100) * decay

                    # Step 3: tanh 软压缩（渐近线 = pos_ceil）
                    # 弱信号几乎不变，强信号平滑压缩，无硬切
                    ceil_range = pos_ceil - 100  # 上限空间，如 200→100pp
                    if add_delta > 0 and ceil_range > 0:
                        soft_add = ceil_range * math.tanh(add_delta / ceil_range)
                        final_pct = base + soft_add
                    else:
                        final_pct = base

                    final_pct = round(max(pos_floor, min(pos_ceil, final_pct)), 1)

                    # 信号类型标记（用于诊断）
                    sig = 'neutral'
                    if reduces and adds:
                        sig = 'mixed'
                    elif reduces:
                        sig = 'reduce_only'
                    elif adds:
                        sig = 'add_only'

                elif merge_mode == 'multiply':
                    # 旧版乘法叠加（保留对比，已修复 *100 bug）
                    active = [p for p in positions if p != 100]
                    if active:
                        final_pct = 100.0
                        for p in active:
                            final_pct *= (p / 100.0)
                        final_pct = round(final_pct, 1)
                        final_pct = max(pos_floor, min(pos_ceil, final_pct))
                    else:
                        final_pct = 100
                    sig = 'legacy'

                else:  # conservative
                    final_pct = min(positions)
                    sig = 'legacy'
            else:
                # 无信号 或 信号数不足共识门槛
                final_pct = 100
                sig = 'neutral'

            adjustments[str(did)] = {
                'position_pct': final_pct,
                'scenario': 'regression',
                'signal_type': sig,
            }

        # 计算对比
        init_cap = strategy['initial_capital']
        lev = strategy['leverage']
        orig_metrics = calculate_metrics(all_decisions, init_cap, lev)
        rb_decisions = apply_rebalance_to_decisions(matched, adjustments)
        rb_metrics = calculate_metrics(rb_decisions, init_cap, lev)
        comparison = compute_comparison(orig_metrics, rb_metrics)

        def _worst10(details):
            sorted_d = sorted(details, key=lambda x: x.get('pnl_pct', 0))[:10]
            return [{'id': d['decision_id'], 'entry': d.get('entry_time', ''),
                     'exit': d.get('exit_time', ''),
                     'pnl': d.get('total_pnl_usdt', 0),
                     'pnl_pct': round(d.get('pnl_pct', 0), 4),
                     'pos_pct': d.get('_position_pct', 100)} for d in sorted_d]

        def _yearly(details, initial_capital):
            by_year = {}
            for d in details:
                y = str(d.get('exit_time', ''))[:4]
                if y and y.isdigit():
                    by_year.setdefault(y, []).append(d)
            result = []
            for y in sorted(by_year.keys()):
                trades = by_year[y]
                wins = [t for t in trades if t.get('is_win')]
                pnl = sum(t.get('total_pnl_usdt', 0) for t in trades)
                # 用该年度第一笔交易的 capital_before（杠杆资金线）做分母
                year_start_cap = trades[0].get('capital_before', 0) if trades else 0
                base = year_start_cap if year_start_cap > 0 else initial_capital
                ret_pct = round(pnl / base * 100, 2) if base else 0
                wr = round(len(wins) / len(trades) * 100, 2) if trades else 0
                result.append({
                    'year': y, 'trades': len(trades),
                    'pnl': round(pnl, 2), 'return_pct': ret_pct,
                    'win_rate': wr,
                    'year_start_capital': round(base, 2),
                })
            return result

        orig_details = orig_metrics.get('decision_details', [])
        rb_details = rb_metrics.get('decision_details', [])

        # 统计仓位分布 + 信号类型分布
        pos_dist = {}
        signal_dist = {}
        for adj in adjustments.values():
            pct = adj['position_pct']
            key = str(int(pct))
            pos_dist[key] = pos_dist.get(key, 0) + 1
            sig = adj.get('signal_type', 'neutral')
            signal_dist[sig] = signal_dist.get(sig, 0) + 1

        return jsonify({
            'success': True,
            'comparison': comparison,
            'matched_count': len([a for a in adjustments.values() if a['position_pct'] != 100]),
            'total_count': len(all_decisions),
            'position_distribution': pos_dist,
            'signal_distribution': signal_dist,
            'merge_mode': merge_mode,
            'equity_curves': {
                'original': _clean_curve(orig_metrics.get('equity_curve', [])),
                'rebalanced': _clean_curve(rb_metrics.get('equity_curve', [])),
            },
            'worst10': {
                'original': _worst10(orig_details),
                'rebalanced': _worst10(rb_details),
            },
            'yearly': {
                'original': _yearly(orig_details, init_cap),
                'rebalanced': _yearly(rb_details, init_cap),
            },
        })
    except Exception as e:
        log.exception('回归调仓预览失败 strategy_id=%s', data.get('strategy_id'))
        return jsonify({'success': False, 'error': str(e)}), 500


# ── 市场状态模式（非对称双树） ──

@bp.route('/api/rebalance/market-state-analyze', methods=['POST'])
def api_market_state_analyze():
    """
    市场状态分析 — 读取回归分析缓存的双树 ABCD 结果。

    链路翻转后，双树训练在回归分析中完成。
    本端点改为读取缓存结果，不再独立训练。

    输入:
      strategy_id: int
    输出:
      states, danger_tree, opportunity_tree, feature_ranking, trade_states
    """
    data = request.get_json() or {}
    strategy_id = data.get('strategy_id')

    if not strategy_id:
        return jsonify({'success': False, 'error': '缺少策略ID'}), 400

    strategy = get_strategy(int(strategy_id))
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    # 从回归分析结果缓存中读取
    cached = get_cached_regression_result(int(strategy_id))
    if not cached:
        return jsonify({
            'success': False,
            'no_cache': True,
            'error': '请先在回归分析页面运行分析',
        }), 400

    ms = cached.get('market_state', {})
    if not ms:
        return jsonify({
            'success': False,
            'no_cache': True,
            'error': '回归分析缓存中无市场状态数据',
        }), 400

    # 包装成 build_market_state_analysis() 原格式（确保前端兼容）
    group_data = {
        'danger_tree': ms.get('danger_tree', {}),
        'opportunity_tree': ms.get('opportunity_tree', {}),
        'states': ms.get('states', []),
        'trade_states': ms.get('trade_states', {}),
        'feature_ranking': ms.get('feature_ranking', []),
        'insights': ms.get('insights', []),
        'total_trades': ms.get('total_trades', 0),
        'outcome_stats': ms.get('outcome_stats', {}),
        'sub_strategies': [],
    }

    result = {
        'groups': {'全部': group_data},
        'danger_mode': ms.get('danger_mode', 'big_loss'),
        'danger_mode_label': ms.get('danger_mode_label', ''),
        'timeframes': ms.get('timeframes', []),
        # 向后兼容：单组时顶层字段展开
        'danger_tree': group_data['danger_tree'],
        'opportunity_tree': group_data['opportunity_tree'],
        'states': group_data['states'],
        'trade_states': group_data['trade_states'],
        'feature_ranking': group_data['feature_ranking'],
        'insights': group_data['insights'],
        'total_trades': group_data['total_trades'],
        'outcome_stats': group_data['outcome_stats'],
    }

    return jsonify({'success': True, 'data': result})


@bp.route('/api/rebalance/market-state-preview', methods=['POST'])
def api_market_state_preview():
    """
    市场状态模式回测预览。

    输入:
      strategy_id: int
      state_positions: {A: 130, B: 100, C: 80, D: 50}  — 单组（向后兼容）
                    或 {group_name: {A: 130, ...}}       — 多组（per-group）
      trade_states: {decision_id: state_id, ...}  (来自 analyze 结果，已合并)
      trade_groups: {decision_id: group_name, ...}  (多组时必填)
    输出:
      comparison + equity_curves + yearly + worst10 (复用现有格式)
    """
    data = request.get_json() or {}
    strategy_id = data.get('strategy_id')
    state_positions = data.get('state_positions', {})
    trade_states = data.get('trade_states', {})
    trade_groups = data.get('trade_groups', {})  # 多分析组时: {did: group_name}

    if not strategy_id or not trade_states:
        return jsonify({'success': False, 'error': '缺少参数'}), 400

    strategy = get_strategy(int(strategy_id))
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    if not os.path.exists(filepath):
        return jsonify({'success': False, 'error': '交易清单文件不存在'}), 404

    try:
        df = cached_parse(filepath)
        all_decisions = identify_decisions(df)
        if not all_decisions:
            return jsonify({'success': False, 'error': '无交易决策'}), 400

        # 判断 state_positions 格式：flat {A:130,...} 或 per-group {group: {A:130,...}}
        is_per_group = (trade_groups and state_positions
                        and isinstance(next(iter(state_positions.values()), None), dict))

        # 根据 trade_states + state_positions 构建 adjustments
        adjustments = {}
        state_dist = {'A': 0, 'B': 0, 'C': 0, 'D': 0}
        for d in all_decisions:
            did = str(d['decision_id'])
            state = trade_states.get(did, 'B')
            if is_per_group:
                grp = trade_groups.get(did, '')
                grp_positions = state_positions.get(grp, {})
                pos_pct = grp_positions.get(state, 100)
            else:
                pos_pct = state_positions.get(state, 100)
            adjustments[did] = {
                'position_pct': pos_pct,
                'scenario': 'market_state',
                'signal_type': state,
            }
            if state in state_dist:
                state_dist[state] += 1

        # 复用现有对比逻辑
        init_cap = strategy['initial_capital']
        lev = strategy['leverage']
        orig_metrics = calculate_metrics(all_decisions, init_cap, lev)
        rb_decisions = apply_rebalance_to_decisions(all_decisions, adjustments)
        rb_metrics = calculate_metrics(rb_decisions, init_cap, lev)
        comparison = compute_comparison(orig_metrics, rb_metrics)

        def _worst10(details):
            sorted_d = sorted(details, key=lambda x: x.get('pnl_pct', 0))[:10]
            return [{'id': d['decision_id'], 'entry': d.get('entry_time', ''),
                     'exit': d.get('exit_time', ''),
                     'pnl': d.get('total_pnl_usdt', 0),
                     'pnl_pct': round(d.get('pnl_pct', 0), 4),
                     'pos_pct': d.get('_position_pct', 100),
                     'state': trade_states.get(str(d['decision_id']), 'B'),
                     } for d in sorted_d]

        def _yearly(details, initial_capital):
            by_year = {}
            for d in details:
                y = str(d.get('exit_time', ''))[:4]
                if y and y.isdigit():
                    by_year.setdefault(y, []).append(d)
            result = []
            for y in sorted(by_year.keys()):
                trades = by_year[y]
                wins = [t for t in trades if t.get('is_win')]
                pnl = sum(t.get('total_pnl_usdt', 0) for t in trades)
                year_start_cap = trades[0].get('capital_before', 0) if trades else 0
                base = year_start_cap if year_start_cap > 0 else initial_capital
                ret_pct = round(pnl / base * 100, 2) if base else 0
                wr = round(len(wins) / len(trades) * 100, 2) if trades else 0
                result.append({
                    'year': y, 'trades': len(trades),
                    'pnl': round(pnl, 2), 'return_pct': ret_pct,
                    'win_rate': wr,
                    'year_start_capital': round(base, 2),
                })
            return result

        orig_details = orig_metrics.get('decision_details', [])
        rb_details = rb_metrics.get('decision_details', [])

        # 仓位分布
        pos_dist = {}
        for adj in adjustments.values():
            pct = adj['position_pct']
            key = str(int(pct))
            pos_dist[key] = pos_dist.get(key, 0) + 1

        return jsonify({
            'success': True,
            'comparison': comparison,
            'matched_count': len([a for a in adjustments.values() if a['position_pct'] != 100]),
            'total_count': len(all_decisions),
            'position_distribution': pos_dist,
            'state_distribution': state_dist,
            'mode': 'market_state',
            'equity_curves': {
                'original': _clean_curve(orig_metrics.get('equity_curve', [])),
                'rebalanced': _clean_curve(rb_metrics.get('equity_curve', [])),
            },
            'worst10': {
                'original': _worst10(orig_details),
                'rebalanced': _worst10(rb_details),
            },
            'yearly': {
                'original': _yearly(orig_details, init_cap),
                'rebalanced': _yearly(rb_details, init_cap),
            },
        })
    except Exception as e:
        log.exception('市场状态预览失败 strategy_id=%s', data.get('strategy_id'))
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/rebalance/market-state-save', methods=['POST'])
def api_market_state_save():
    """
    保存 A/B/C/D 市场状态调仓方案。

    输入:
      strategy_id: int
      trade_states: {decision_id: state_id, ...}
      state_positions: {A: 130, ...} 或 {group_name: {A: 130, ...}}
      trade_groups: {decision_id: group_name, ...}  (多组时)
      custom_name: str (可选)
    输出:
      保存到 data/rebalanced/ms_{strategy_id}_{timestamp}.json
    """
    data = request.get_json() or {}
    strategy_id = data.get('strategy_id')
    trade_states = data.get('trade_states', {})
    state_positions = data.get('state_positions', {})
    trade_groups = data.get('trade_groups', {})
    custom_name = data.get('custom_name', '')

    if not strategy_id or not trade_states:
        return jsonify({'success': False, 'error': '缺少 strategy_id 或 trade_states'}), 400

    strategy = get_strategy(int(strategy_id))
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    try:
        # 构建 adjustments（兼容 apply_rebalance_to_decisions 格式）
        is_per_group = (trade_groups and state_positions
                        and isinstance(next(iter(state_positions.values()), None), dict))

        adjustments = {}
        state_dist = {'A': 0, 'B': 0, 'C': 0, 'D': 0}
        for did, state in trade_states.items():
            if is_per_group:
                grp = trade_groups.get(did, '')
                grp_positions = state_positions.get(grp, {})
                pos_pct = grp_positions.get(state, 100)
            else:
                pos_pct = state_positions.get(state, 100)
            adjustments[str(did)] = {
                'position_pct': pos_pct,
                'signal_type': state,
            }
            if state in state_dist:
                state_dist[state] += 1

        matched_count = sum(1 for a in adjustments.values() if a['position_pct'] != 100)

        ms_id = f"ms_{strategy_id}_{int(_time.time())}"
        result = {
            'id': ms_id,
            'strategy_id': int(strategy_id),
            'strategy_name': strategy.get('name', ''),
            'mode': 'market_state',
            'custom_name': custom_name,
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'total_decisions': len(trade_states),
            'matched_count': matched_count,
            'state_distribution': state_dist,
            'trade_states': trade_states,
            'trade_groups': trade_groups,
            'state_positions': state_positions,
            'adjustments': adjustments,
        }

        fpath = os.path.join(REBALANCED_DIR, f'{ms_id}.json')
        with open(fpath, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        return jsonify({
            'success': True,
            'data': {
                'id': ms_id,
                'custom_name': custom_name,
                'total_decisions': len(trade_states),
                'matched_count': matched_count,
                'state_distribution': state_dist,
            },
        })
    except Exception as e:
        log.exception('市场状态保存失败 strategy_id=%s', data.get('strategy_id'))
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================== 调仓交易清单 API ==============================

@bp.route('/api/rebalanced/list/<int:strategy_id>')
def api_rebalanced_list(strategy_id):
    """列出某策略的所有调仓清单"""
    return jsonify({'success': True, 'data': list_rebalanced(strategy_id)})


@bp.route('/api/rebalanced/list-batch', methods=['POST'])
def api_rebalanced_list_batch():
    """批量列出多个策略的调仓清单（组合模式选择方案用）"""
    data = request.get_json(silent=True) or {}
    strategy_ids = data.get('strategy_ids', [])
    result = {}
    for sid in strategy_ids:
        result[str(sid)] = list_rebalanced(int(sid))
    return jsonify({'success': True, 'data': result})


@bp.route('/api/rebalanced/delete', methods=['POST'])
def api_rebalanced_delete():
    """删除一份调仓清单"""
    data = request.get_json() or {}
    rb_id = data.get('rb_id')
    if not rb_id:
        return jsonify({'success': False, 'error': '缺少参数'}), 400
    ok = delete_rebalanced(rb_id)
    return jsonify({'success': ok})


@bp.route('/api/rebalanced/rename', methods=['POST'])
def api_rebalanced_rename():
    """修改调仓方案的自定义名称"""
    data = request.get_json() or {}
    rb_id = data.get('rb_id')
    new_name = (data.get('name') or '').strip()
    if not rb_id or not new_name:
        return jsonify({'success': False, 'error': '缺少参数'}), 400
    filepath = os.path.join(REBALANCED_DIR, f'{rb_id}.json')
    if not os.path.exists(filepath):
        return jsonify({'success': False, 'error': '方案不存在'}), 404
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            rb_data = json.load(f)
        rb_data['custom_name'] = new_name
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(rb_data, f, ensure_ascii=False, indent=2)
        return jsonify({'success': True})
    except Exception as e:
        log.error(f'rename rebalanced {rb_id}: {e}')
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/rebalanced/compare/<rb_id>')
def api_rebalanced_compare(rb_id):
    """获取原始 vs 调仓清单的对比数据"""
    rb_data = load_rebalanced(rb_id)
    if not rb_data:
        return jsonify({'success': False, 'error': '调仓清单不存在'}), 404

    sid = rb_data['strategy_id']
    strategy = get_strategy(sid)
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    if not os.path.exists(filepath):
        return jsonify({'success': False, 'error': '交易清单文件不存在'}), 404

    df = cached_parse(filepath)
    all_decisions = identify_decisions(df)
    if not all_decisions:
        return jsonify({'success': False, 'error': '无交易决策'}), 400

    init_cap = strategy['initial_capital']
    lev = strategy['leverage']
    orig_metrics = calculate_metrics(all_decisions, init_cap, lev)

    rb_decisions = apply_rebalance_to_decisions(all_decisions, rb_data.get('adjustments', {}))
    rb_metrics = calculate_metrics(rb_decisions, init_cap, lev)

    comparison = compute_comparison(orig_metrics, rb_metrics)

    def _worst10(details):
        sorted_d = sorted(details, key=lambda x: x.get('pnl_pct', 0))[:10]
        return [{'id': d['decision_id'], 'entry': d.get('entry_time',''), 'exit': d.get('exit_time',''),
                 'pnl': d.get('total_pnl_usdt', 0), 'pnl_pct': round(d.get('pnl_pct', 0), 4),
                 'adv_pct': round(d.get('max_adv_pct', 0), 4)} for d in sorted_d]

    def _yearly(details):
        by_year = {}
        for d in details:
            y = str(d.get('exit_time', ''))[:4]
            if y and y.isdigit():
                by_year.setdefault(y, []).append(d)
        result_list = []
        for y in sorted(by_year.keys()):
            trades = by_year[y]
            wins = [t for t in trades if t.get('is_win')]
            pnl = sum(t.get('total_pnl_usdt', 0) for t in trades)
            # 用当年第一笔交易的 capital_before（杠杆资金线）做分母，与 market_state_preview 一致
            year_start_cap = trades[0].get('capital_before', 0) if trades else 0
            base = year_start_cap if year_start_cap > 0 else init_cap
            ret_pct = round(pnl / base * 100, 2) if base else 0
            wr = round(len(wins) / len(trades) * 100, 2) if trades else 0
            result_list.append({'year': y, 'trades': len(trades), 'pnl': round(pnl, 2),
                                'return_pct': ret_pct, 'win_rate': wr,
                                'year_start_capital': round(base, 2)})
        return result_list

    orig_details = orig_metrics.get('decision_details', [])
    rb_details = rb_metrics.get('decision_details', [])

    return jsonify({
        'success': True,
        'rb_meta': {
            'id': rb_data['id'],
            'custom_name': rb_data.get('custom_name', ''),
            'profile_label': rb_data.get('profile_label', ''),
            'created_at': rb_data.get('created_at', ''),
        },
        'comparison': comparison,
        'equity_curves': {
            'original': _clean_curve(orig_metrics.get('equity_curve', []), max_pts=200),
            'rebalanced': _clean_curve(rb_metrics.get('equity_curve', []), max_pts=200),
        },
        'worst10': {
            'original': _worst10(orig_details),
            'rebalanced': _worst10(rb_details),
        },
        'yearly': {
            'original': _yearly(orig_details),
            'rebalanced': _yearly(rb_details),
        },
        # 兼容 renderMsPreviewResult 的额外字段（从已保存方案文件读取）
        'state_distribution': rb_data.get('state_distribution', {}),
        'matched_count': rb_data.get('matched_count', 0),
        'total_count': rb_data.get('total_decisions', 0),
        'state_positions': rb_data.get('state_positions', {}),
    })
