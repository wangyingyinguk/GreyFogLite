"""组合分析 — 独立页面，基于日K线的真实日频收益还原 + 双维度相关性"""

import os

from flask import Blueprint, render_template, jsonify, request

from config import TRADE_LISTS_DIR
from core.data_io import load_strategies, load_groups
from core.cache import cached_decisions
from core.portfolio_analysis import analyze_portfolio
from core.log import get_logger

bp = Blueprint('portfolio', __name__)
log = get_logger('portfolio')


def _build_analysis_context(group, strategies):
    """构建分析所需的 strategies_info + decisions_map。

    复用 group.py:group_detail() 的模式。
    """
    group_strategies = [s for s in strategies
                        if s['id'] in group.get('strategy_ids', [])]
    if not group_strategies:
        return [], {}

    # 使用 saved_allocations（如有）
    saved_alloc = group.get('saved_allocations', {})

    strategies_info = []
    decisions_map = {}
    for s in group_strategies:
        s_info = dict(s)
        if str(s['id']) in saved_alloc:
            s_info['initial_capital'] = saved_alloc[str(s['id'])]
        strategies_info.append(s_info)

        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(filepath):
            try:
                decisions = cached_decisions(filepath)
                decisions_map[s['id']] = decisions
            except Exception:
                log.exception('解析交易记录失败: %s', s.get('name'))

    return strategies_info, decisions_map


# ════════════════════════════════════════
# 页面路由
# ════════════════════════════════════════

@bp.route('/portfolio-analysis')
@bp.route('/portfolio-analysis/<int:group_id>')
def portfolio_analysis_page(group_id=None):
    """组合分析独立页面。"""
    groups = load_groups()
    strategies = load_strategies()

    if not groups:
        return render_template('portfolio_analysis.html',
                               analysis=None, all_groups=[],
                               current_group=None)

    # 选组
    if group_id is None:
        group = groups[0]
        group_id = group['id']
    else:
        group = next((g for g in groups if g['id'] == group_id), None)
        if not group:
            group = groups[0]
            group_id = group['id']

    # 构建分析上下文
    strategies_info, decisions_map = _build_analysis_context(group, strategies)

    # 执行分析
    analysis = None
    if len(strategies_info) >= 2:
        try:
            analysis = analyze_portfolio(strategies_info, decisions_map)
        except Exception:
            log.exception('组合分析计算失败 group_id=%s', group_id)

    return render_template('portfolio_analysis.html',
                           analysis=analysis,
                           all_groups=groups,
                           current_group=group)


# ════════════════════════════════════════
# API 端点（懒加载）
# ════════════════════════════════════════

@bp.route('/api/portfolio/scatter/<int:group_id>')
def scatter_data(group_id):
    """P2：散点图数据（指定配对）。"""
    sid_a = request.args.get('sid_a', type=int)
    sid_b = request.args.get('sid_b', type=int)
    if not sid_a or not sid_b:
        return jsonify({'error': '缺少 sid_a 或 sid_b'}), 400

    groups = load_groups()
    strategies = load_strategies()
    group = next((g for g in groups if g['id'] == group_id), None)
    if not group:
        return jsonify({'error': '组不存在'}), 404

    strategies_info, decisions_map = _build_analysis_context(group, strategies)
    result = analyze_portfolio(strategies_info, decisions_map)
    if not result:
        return jsonify({'error': '分析失败'}), 500

    dr = result['daily_returns']
    if sid_a not in dr or sid_b not in dr:
        return jsonify({'error': '策略数据不存在'}), 404

    returns_a = dr[sid_a]
    returns_b = dr[sid_b]

    # 找到 active_dates
    from core.portfolio_analysis import _active_dates, _build_intervals
    s_a = next((s for s in strategies_info if s['id'] == sid_a), None)
    s_b = next((s for s in strategies_info if s['id'] == sid_b), None)
    if not s_a or not s_b:
        return jsonify({'error': '策略不在组中'}), 404

    decs_a = decisions_map.get(sid_a, [])
    decs_b = decisions_map.get(sid_b, [])
    active_a = _active_dates(_build_intervals(decs_a)) if decs_a else set()
    active_b = _active_dates(_build_intervals(decs_b)) if decs_b else set()

    all_dates = sorted(set(returns_a.keys()) | set(returns_b.keys()))
    points = []
    for d in all_dates:
        ra = returns_a.get(d, 0.0)
        rb = returns_b.get(d, 0.0)
        if ra == 0 and rb == 0:
            continue
        co = d in active_a and d in active_b
        points.append({
            'x': round(ra, 6),
            'y': round(rb, 6),
            'co': co,
            'date': d,
        })

    return jsonify({
        'name_a': s_a['name'],
        'name_b': s_b['name'],
        'points': points,
    })
