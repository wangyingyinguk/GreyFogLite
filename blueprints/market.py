"""灰雾 — Market Blueprint（市场分析 + 回归分析 + 策略监控）"""

import logging
import os
import json
import copy
import re
from datetime import datetime

import pandas as pd
from flask import Blueprint, render_template, request, jsonify

log = logging.getLogger('greyfog.bp.market')
from config import TRADE_LISTS_DIR
from core.data_io import load_strategies, get_strategy, update_strategy
from core.metrics import identify_decisions, calculate_metrics
from core.cache import cached_parse
from core.regression_engine import (
    run_regression_analysis, build_reliability_diagnosis,
    get_cached_regression_result, load_regression_abcd,
    save_composite_config, clear_composite_config,
    load_abcd_for_rebalance,
)
# 离线模式：格尔曼分析不再通过 API 触发，改为 session 中离线完成后读取缓存
# from core.gehrman_analyzer import run_gehrman_analysis
from core.kline_cache import query_candles, init_db as kline_init_db
from core.market_analysis import get_market_history, get_market_summary, get_yearly_summary, PHASE_META
from core.formula_engine import (
    get_all_formulas, create_formula, update_formula, delete_formula,
)

bp = Blueprint('market', __name__)


# ============================== 市场分析 ==============================

@bp.route('/market')
def market_analysis():
    history = get_market_history()
    summary = get_market_summary()
    yearly = get_yearly_summary()
    filter_year = request.args.get('year', '')
    if filter_year:
        history = [d for d in history if d['month'].startswith(filter_year)]
    return render_template('market_analysis.html',
                           history=history,
                           summary=summary,
                           yearly=yearly,
                           phase_meta=PHASE_META,
                           filter_year=filter_year)


# ============================== 回归分析 ==============================

@bp.route('/regression-analysis')
def regression_analysis_page():
    """回归分析页面"""
    all_strategies = load_strategies()
    strategies = []
    for s in all_strategies:
        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(filepath):
            strategies.append({
                'id': s['id'], 'name': s['name'],
                'pair': s.get('pair', 'BTC-USDT'),
                'timeframe': s.get('timeframe', ''),
                'leverage': s.get('leverage', 1),
                'strategy_type': s.get('strategy_type', ''),
                'decision_count': s.get('decision_count', 0),
            })
    return render_template('regression_analysis.html', strategies=strategies)


@bp.route('/api/regression/run/<int:strategy_id>', methods=['POST'])
def api_regression_run(strategy_id):
    """运行回归分析"""
    strategy = get_strategy(strategy_id)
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

        metrics = calculate_metrics(
            all_decisions, strategy['initial_capital'], strategy['leverage']
        )

        # 接受前端参数
        body = request.get_json(silent=True) or {}
        custom_overrides = body.get('outcome_overrides')
        analysis_group = body.get('analysis_group')  # 分析组（可选）

        # 运行回归分析（双危险模式，两棵都训练）
        result = run_regression_analysis(
            decisions=all_decisions,
            metrics=metrics,
            strategy_config=strategy,
            outcome_overrides=custom_overrides,
            analysis_group=analysis_group,
        )

        return jsonify({
            'success': True,
            'data': {
                'analysis_groups': result.get('analysis_groups', []),
                'group_decision_counts': result.get('group_decision_counts', {}),
                'selected_group': result.get('selected_group'),
                'stats': result['stats'],
                'correlation': {
                    'significant_cells': result['correlation']['significant_cells'],
                    'matrix': result['correlation']['matrix'],
                    'total_tests': result['correlation'].get('total_tests', 0),
                    'fdr_pass_count': result['correlation'].get('fdr_pass_count', 0),
                    'raw_significant_count': result['correlation'].get('raw_significant_count', 0),
                },
                'bucket_analyses': result['bucket_analyses'],
                'insights': result['insights'],
                'reliability_diagnosis': result.get('reliability_diagnosis', []),
                'market_state': {
                    **result.get('market_state', {}),
                    # 用策略保存的模式覆盖分析引擎的默认值
                    'active_danger_mode': strategy.get('group_danger_modes', {}).get(
                        analysis_group or '全部',
                        result.get('market_state', {}).get('active_danger_mode', 'big_loss')),
                },
                'cross_validation': result.get('cross_validation', {}),
                'feature_meta': {k: {'label': v['label'], 'category': v['category']}
                                 for k, v in result['feature_meta'].items()},
                'config': {
                    'outcome_types': {k: {'label': v['label'], 'priority': v['priority'],
                                          'threshold': v.get('threshold', 0)}
                                      for k, v in result['config']['outcome_types'].items()},
                    'timeframes': result['config']['timeframes'],
                    'sub_strategies': result['config']['sub_strategies'],
                    'core_type': result['config']['core_type'],
                },
            },
        })
    except Exception as e:
        log.exception('回归分析运行失败 strategy_id=%s', strategy_id)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/regression/cached/<int:strategy_id>', methods=['GET'])
def api_regression_cached(strategy_id):
    """
    读取回归分析结果缓存（供调仓页面使用）。

    返回格式与 run_regression_analysis().market_state 兼容，
    确保 rebalance.html 前端代码无需改动。
    """
    # 优先从持久化文件加载（支持综合模式 + 多组）
    rebalance_data = load_abcd_for_rebalance(strategy_id)
    if rebalance_data:
        return jsonify({'success': True, 'data': rebalance_data})

    # 兜底：从内存缓存加载（无持久化数据时）
    cached = get_cached_regression_result(strategy_id)
    if not cached:
        return jsonify({
            'success': False,
            'no_cache': True,
            'error': '请先在回归分析页面运行分析',
        }), 404

    strategy = get_strategy(strategy_id)
    group_name = request.args.get('group', '全部')
    ms = cached.get('market_state', {})
    if not ms:
        return jsonify({
            'success': False,
            'no_cache': True,
            'error': '回归分析缓存中无市场状态数据',
        }), 404

    # 包装成 run_regression_analysis().market_state 的返回格式
    # 单组：groups={'全部': {...}} + 顶层字段展开（向后兼容）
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
        # 双模式数据（供前端切换）
        'danger_trees': ms.get('danger_trees', {}),
        'mode_results': ms.get('mode_results', {}),
        # 优先使用策略保存的模式选择，其次用分析缓存的默认值
        'active_danger_mode': strategy.get('group_danger_modes', {}).get(
            group_name, ms.get('active_danger_mode', 'big_loss')),
    }

    return jsonify({'success': True, 'data': result})


@bp.route('/api/regression/save-danger-mode/<int:strategy_id>', methods=['POST'])
def api_save_danger_mode(strategy_id):
    """保存分析组的危险模式选择到 strategies.json"""
    strategy = get_strategy(strategy_id)
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    body = request.get_json(silent=True) or {}
    group_name = body.get('group', '全部')
    mode = body.get('mode', 'big_loss')
    if mode not in ('big_loss', 'streak'):
        return jsonify({'success': False, 'error': f'无效模式: {mode}'}), 400

    gdm = dict(strategy.get('group_danger_modes', {}))
    gdm[group_name] = mode
    update_strategy(strategy_id, {'group_danger_modes': gdm})
    log.info('保存危险模式: strategy=%s group=%s mode=%s', strategy_id, group_name, mode)
    return jsonify({'success': True, 'message': f'{group_name} → {mode}'})


@bp.route('/api/regression/abcd-overview/<int:strategy_id>', methods=['GET'])
def api_abcd_overview(strategy_id):
    """返回持久化的所有分析组 ABCD 总览数据。"""
    data = load_regression_abcd(strategy_id)
    if not data or not data.get('groups'):
        return jsonify({'success': False, 'error': '暂无 ABCD 分析数据，请先运行回归分析'}), 404

    # 提取每组的摘要信息（states 计数 + 分析时间）
    overview = {}
    for group_name, gd in data['groups'].items():
        mode_summaries = {}
        for mode in ('big_loss', 'streak'):
            mr = gd.get('mode_results', {}).get(mode, {})
            states = mr.get('states', [])
            dist = {}
            for s in states:
                sid = s.get('id', '')
                cnt = s.get('stats', {}).get('count', 0)
                dist[sid] = cnt
            mode_summaries[mode] = {
                'distribution': dist,
                'states': states,
            }
        # 附带综合模式配置（如有）
        cc = gd.get('composite_config')
        overview[group_name] = {
            'mode_summaries': mode_summaries,
            'total_trades': gd.get('total_trades', 0),
            'active_danger_mode': gd.get('active_danger_mode', 'big_loss'),
            'analyzed_at': gd.get('analyzed_at', ''),
            'composite_config': {
                'slots': cc['slots'],
                'state_stats': cc.get('state_stats', {}),
                'source_analyzed_at': cc.get('source_analyzed_at', ''),
                'updated_at': cc.get('updated_at', ''),
            } if cc else None,
        }

    return jsonify({
        'success': True,
        'data': {
            'strategy_id': strategy_id,
            'groups': overview,
            'updated_at': data.get('updated_at', ''),
        },
    })


@bp.route('/api/regression/abcd-validate/<int:strategy_id>', methods=['POST'])
def api_abcd_validate(strategy_id):
    """运行 ABCD 配置验证（穷举 slot 组合 + 仓位比例）。"""
    from core.abcd_validator import run_validation

    body = request.get_json(silent=True) or {}
    group_name = body.get('group_name')
    if not group_name:
        return jsonify({'success': False, 'error': '缺少 group_name'}), 400

    try:
        result = run_validation(strategy_id, group_name, top_n=10)
        return jsonify({'success': True, 'data': result})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        log.exception('ABCD 验证失败 strategy_id=%s group=%s', strategy_id, group_name)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/regression/composite/<int:strategy_id>/<group_name>', methods=['POST'])
def api_composite_save(strategy_id, group_name):
    """保存综合模式 ABCD 配置。"""
    strategy = get_strategy(strategy_id)
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    body = request.get_json(silent=True) or {}
    slots = body.get('slots')
    if not slots:
        return jsonify({'success': False, 'error': '缺少 slots 配置'}), 400

    # 加载决策数据用于计算统计
    decisions = None
    try:
        filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
        if os.path.exists(filepath):
            from core.cache import cached_parse
            from core.metrics import identify_decisions
            df = cached_parse(filepath)
            decisions = identify_decisions(df)
    except Exception as e:
        log.warning('加载决策数据失败（统计将缺失）: %s', e)

    try:
        composite = save_composite_config(
            strategy_id, group_name, slots, decisions=decisions)
        return jsonify({
            'success': True,
            'data': {
                'state_stats': composite.get('state_stats', {}),
                'updated_at': composite.get('updated_at', ''),
            },
        })
    except Exception as e:
        log.exception('保存综合模式失败: strategy=%s group=%s', strategy_id, group_name)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/regression/composite/<int:strategy_id>/<group_name>', methods=['DELETE'])
def api_composite_delete(strategy_id, group_name):
    """删除综合模式配置。"""
    try:
        clear_composite_config(strategy_id, group_name)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/regression/bucket-on-demand/<int:strategy_id>', methods=['POST'])
def api_bucket_on_demand(strategy_id):
    """按需计算单个指标的分桶分析（供矩阵格子点击调用）。"""
    from core.regression_engine import compute_bucket_analysis

    cached = get_cached_regression_result(strategy_id)
    if not cached:
        return jsonify({'success': False, 'error': '请先运行回归分析'}), 404

    body = request.get_json(silent=True) or {}
    feature = body.get('feature')
    tf = body.get('timeframe')
    sub = body.get('sub_strategy', '全部')
    if not feature or not tf:
        return jsonify({'success': False, 'error': '缺少 feature 或 timeframe'}), 400

    decisions = cached.get('matched_decisions', [])
    outcome_types = cached.get('config', {}).get('outcome_types', {})

    ba = compute_bucket_analysis(decisions, feature, tf, sub, outcome_types)
    if not ba:
        return jsonify({'success': False, 'error': f'{feature}({tf}) 样本不足，无法分桶'}), 200

    return jsonify({'success': True, 'data': ba})


@bp.route('/api/regression/gehrman/<int:strategy_id>', methods=['GET'])
def api_gehrman_analysis(strategy_id):
    """读取格尔曼离线分析结果（Block 4 已切换为离线模式）

    格尔曼分析现在由格尔曼在 session 中完成后存储为 JSON 文件，
    本接口仅做缓存读取，不再调用 Claude API。
    """
    strategy = get_strategy(strategy_id)
    if not strategy:
        return jsonify({'success': False, 'error': '策略不存在'}), 404

    try:
        analysis_group = request.args.get('analysis_group')
        danger_mode = request.args.get('danger_mode')

        # 读取当前阈值配置用于比对
        outcome_overrides = strategy.get('outcome_overrides', {})

        # 从缓存目录加载已有分析
        from core.gehrman_analyzer import load_cached_analysis_by_strategy
        cached = load_cached_analysis_by_strategy(
            strategy_id, analysis_group, outcome_overrides, danger_mode,
        )
        if cached:
            return jsonify({'success': True, 'data': cached})

        return jsonify({'success': False, 'data': None, 'error': '暂无离线分析结果'})

    except Exception as e:
        log.exception('格尔曼分析读取失败 strategy_id=%s', strategy_id)
        return jsonify({'success': False, 'error': str(e)}), 500

    # ── 原 API 调用模式（已废弃，保留代码供参考） ──
    # 格尔曼分析已切换为离线模式：格尔曼在 session 中完成分析 → 存储 JSON → 前端读取
    # 以下代码为原 POST 模式的 Claude API 调用逻辑，不再执行
    # ---
    # body = request.get_json(silent=True) or {}
    # force_refresh = body.get('force_refresh', False)
    # custom_overrides = body.get('outcome_overrides')
    # analysis_group = body.get('analysis_group')
    # danger_mode = body.get('danger_mode')
    # df = cached_parse(filepath)
    # all_decisions = identify_decisions(df)
    # metrics = calculate_metrics(all_decisions, strategy['initial_capital'], strategy['leverage'])
    # analysis_data = run_regression_analysis(
    #     decisions=all_decisions, metrics=metrics, strategy_config=strategy,
    #     outcome_overrides=custom_overrides, analysis_group=analysis_group,
    # )
    # result = run_gehrman_analysis(
    #     strategy_config=strategy, analysis_data=analysis_data,
    #     force_refresh=force_refresh, analysis_group=analysis_group,
    #     outcome_overrides=custom_overrides, danger_mode=danger_mode,
    # )
    # return jsonify({'success': True, 'data': result})


# ============================== 自定义公式 ==============================

@bp.route('/api/formulas', methods=['GET'])
def api_formulas_list():
    """返回所有自定义公式（含指标 label 元信息）"""
    try:
        return jsonify({'success': True, 'data': get_all_formulas()})
    except Exception as e:
        log.exception('读取公式列表失败')
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/formulas', methods=['POST'])
def api_formulas_create():
    """创建新条件公式"""
    body = request.get_json(silent=True) or {}
    name = body.get('name', '').strip()
    logic = body.get('logic', 'and')
    conditions = body.get('conditions', [])
    color = body.get('color', '#6366f1')

    if not name:
        return jsonify({'success': False, 'error': '公式名称不能为空'}), 400
    if not conditions:
        return jsonify({'success': False, 'error': '至少需要一个条件'}), 400

    try:
        formula = create_formula(name, logic, conditions, color)
        return jsonify({'success': True, 'data': formula})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        log.exception('创建公式失败')
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/formulas/<formula_id>', methods=['PUT'])
def api_formulas_update(formula_id):
    """更新已有条件公式"""
    body = request.get_json(silent=True) or {}
    name = body.get('name', '').strip()
    logic = body.get('logic', 'and')
    conditions = body.get('conditions', [])
    color = body.get('color', '#6366f1')

    if not name:
        return jsonify({'success': False, 'error': '公式名称不能为空'}), 400
    if not conditions:
        return jsonify({'success': False, 'error': '至少需要一个条件'}), 400

    try:
        formula = update_formula(formula_id, name, logic, conditions, color)
        return jsonify({'success': True, 'data': formula})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        log.exception('更新公式失败 id=%s', formula_id)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/formulas/<formula_id>', methods=['DELETE'])
def api_formulas_delete(formula_id):
    """删除公式（有引用时拒绝）"""
    try:
        delete_formula(formula_id)
        return jsonify({'success': True})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        log.exception('删除公式失败 id=%s', formula_id)
        return jsonify({'success': False, 'error': str(e)}), 500
