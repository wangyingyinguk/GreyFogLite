"""灰雾 — 策略组 Blueprint（创建 / 编辑 / 详情 / 配比保存 / 方案管理 / 删除）"""

import logging
import os
from datetime import datetime

from flask import Blueprint, request, redirect, url_for, flash, render_template, jsonify

from config import TRADE_LISTS_DIR
from core.data_io import (
    load_strategies, load_groups, get_group, add_group, update_group, delete_group,
    load_settings,
)
from core.cache import cached_decisions, cached_profile
from core.group_metrics import calculate_group_metrics, calculate_yearly_breakdown
from core.portfolio_correlation import compute_portfolio_correlation

log = logging.getLogger('greyfog.bp.group')

bp = Blueprint('group', __name__)


# ============================== 策略组 - 创建 ==============================

@bp.route('/group/create', methods=['GET', 'POST'])
def group_create():
    strategies = load_strategies()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()

        try:
            total_capital = float(request.form.get('total_capital', 0))
        except (ValueError, TypeError):
            flash('总资金格式不正确', 'error')
            return render_template('group_create.html', strategies=strategies)

        if not name:
            flash('策略组名称为必填项', 'error')
            return render_template('group_create.html', strategies=strategies)

        if total_capital <= 0:
            flash('总资金必须大于 0', 'error')
            return render_template('group_create.html', strategies=strategies)

        # 获取选中的策略 ID
        selected_ids = request.form.getlist('strategy_ids')
        strategy_ids = []
        for sid in selected_ids:
            try:
                strategy_ids.append(int(sid))
            except ValueError:
                pass

        if not strategy_ids:
            flash('请至少选择一个策略', 'error')
            return render_template('group_create.html', strategies=strategies)

        # 检查策略资金总和是否超过总资金
        selected_strategies = [s for s in strategies if s['id'] in strategy_ids]
        trading_capital = sum(s['initial_capital'] for s in selected_strategies)
        if trading_capital > total_capital:
            flash(f'策略资金总和 ({trading_capital:.2f}) 超过总资金 ({total_capital:.2f})', 'error')
            return render_template('group_create.html', strategies=strategies)

        group_data = {
            'name': name,
            'total_capital': total_capital,
            'description': description,
            'strategy_ids': strategy_ids,
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        add_group(group_data)
        flash(f'策略组「{name}」创建成功', 'success')
        return redirect(url_for('index'))

    return render_template('group_create.html', strategies=strategies)


# ============================== 策略组 - 编辑 ==============================

@bp.route('/group/<int:group_id>/edit', methods=['GET', 'POST'])
def group_edit(group_id):
    group = get_group(group_id)
    if not group:
        flash('策略组不存在', 'error')
        return redirect(url_for('index'))

    strategies = load_strategies()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()

        try:
            total_capital = float(request.form.get('total_capital', 0))
        except (ValueError, TypeError):
            flash('总资金格式不正确', 'error')
            return render_template('group_create.html', strategies=strategies, group=group, is_edit=True)

        if not name or total_capital <= 0:
            flash('策略组名称和总资金为必填项', 'error')
            return render_template('group_create.html', strategies=strategies, group=group, is_edit=True)

        selected_ids = request.form.getlist('strategy_ids')
        strategy_ids = [int(sid) for sid in selected_ids if sid.isdigit()]

        if not strategy_ids:
            flash('请至少选择一个策略', 'error')
            return render_template('group_create.html', strategies=strategies, group=group, is_edit=True)

        selected_strategies = [s for s in strategies if s['id'] in strategy_ids]
        trading_capital = sum(s['initial_capital'] for s in selected_strategies)
        if trading_capital > total_capital:
            flash(f'策略资金总和 ({trading_capital:.2f}) 超过总资金 ({total_capital:.2f})', 'error')
            return render_template('group_create.html', strategies=strategies, group=group, is_edit=True)

        update_group(group_id, {
            'name': name,
            'total_capital': total_capital,
            'description': description,
            'strategy_ids': strategy_ids,
        })
        flash(f'策略组「{name}」已更新', 'success')
        return redirect(url_for('group.group_detail', group_id=group_id))

    return render_template('group_create.html', strategies=strategies, group=group, is_edit=True)


# ============================== 策略组 - 详情 ==============================

@bp.route('/group/<int:group_id>')
def group_detail(group_id):
    group = get_group(group_id)
    if not group:
        flash('策略组不存在', 'error')
        return redirect(url_for('index'))

    strategies = load_strategies()
    group_strategies = [s for s in strategies if s['id'] in group.get('strategy_ids', [])]

    # ★ 资金配比：优先 URL 参数 > 已保存配比 > 策略默认值
    saved_alloc = group.get('saved_allocations', {})  # {str(sid): capital}
    saved_total = group.get('saved_total_capital', None)

    total_capital_override = request.args.get('total', '')
    if total_capital_override:
        try:
            total_capital = float(total_capital_override)
        except ValueError:
            total_capital = saved_total if saved_total is not None else group['total_capital']
    else:
        total_capital = saved_total if saved_total is not None else group['total_capital']

    adjusted_strategies = []
    for s in group_strategies:
        s_adj = dict(s)
        s_adj['original_capital'] = s['initial_capital']  # TV 原始值
        url_val = request.args.get(f'alloc_{s["id"]}', '')
        if url_val:
            try:
                s_adj['initial_capital'] = float(url_val)
            except ValueError:
                pass
        elif str(s['id']) in saved_alloc:
            s_adj['initial_capital'] = saved_alloc[str(s['id'])]
        adjusted_strategies.append(s_adj)

    # 计算基础信息（基于调整后的配比）
    trading_capital = sum(s['initial_capital'] for s in adjusted_strategies)
    reserve_capital = total_capital - trading_capital

    # ★★★ 缓存：解析 Excel + 决策识别，只计算一次 ★★★
    all_available_years = set()
    strategy_year_ranges = {}
    decisions_map = {}
    for s in adjusted_strategies:
        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(filepath):
            try:
                decisions = cached_decisions(filepath)
                decisions_map[s['id']] = decisions
                years = sorted(set(d['exit_time'].year for d in decisions if d.get('exit_time')))
                if years:
                    strategy_year_ranges[s['id']] = years
                    all_available_years.update(years)
            except Exception:
                pass

    available_years = sorted(all_available_years)

    # 获取用户选择的起始年份和模式
    start_year = request.args.get('start_year', '')
    mode = request.args.get('mode', 'yearly')  # cumulative | yearly
    if start_year:
        try:
            start_year = int(start_year)
        except ValueError:
            start_year = ''

    if not start_year and available_years:
        common_years = None
        for sid, years in strategy_year_ranges.items():
            yr_set = set(years)
            if common_years is None:
                common_years = yr_set
            else:
                common_years = common_years & yr_set
        if common_years:
            start_year = min(common_years)
        else:
            start_year = available_years[0]

    # 计算组合指标（使用调整后的配比）
    group_metrics = None
    per_strategy = []
    if start_year and adjusted_strategies:
        try:
            end_year = start_year if mode == 'yearly' else None
            group_metrics, per_strategy = calculate_group_metrics(
                adjusted_strategies, start_year, decisions_map, total_capital,
                end_year=end_year
            )
        except Exception:
            log.exception('组合指标计算失败 group_id=%s', group_id)

    # ★ 年度收益明细：仅在切换到「年度收益」Tab 时才计算（懒加载）
    active_tab = request.args.get('tab', 'performance')
    yearly_returns_full = []
    if active_tab == 'yearly' and adjusted_strategies and available_years:
        try:
            earliest = available_years[0]
            yearly_returns_full = calculate_yearly_breakdown(
                adjusted_strategies, decisions_map, total_capital, earliest
            )
        except Exception:
            log.exception('年度收益明细计算失败 group_id=%s', group_id)

    # ★ 组合画像：仅在切换到「组合画像」Tab 时才计算（懒加载）
    group_profiles = []
    group_composite_scores = None
    portfolio_correlation = None
    if active_tab == 'profile' and adjusted_strategies:
        try:
            settings = load_settings()
            total_alloc = sum(s['initial_capital'] for s in adjusted_strategies) or 1
            all_score_lists = []
            for s in adjusted_strategies:
                filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
                if not os.path.exists(filepath):
                    continue
                # ★ 复用缓存画像，不再重复 calculate_metrics + generate_strategy_profile
                p = cached_profile(filepath, s, settings)
                if p:
                    weight = s['initial_capital'] / total_alloc
                    group_profiles.append({
                        'strategy_id': s['id'],
                        'name': s['name'],
                        'version': s.get('version', ''),
                        'weight': round(weight * 100, 1),
                        'profile': p,
                    })
                    all_score_lists.append({
                        'weight': weight,
                        'scores': {item['name']: item['value'] for item in p['dimension_scores']['dimensions']},
                        'overall': p['dimension_scores']['average'],
                    })

            # 加权计算组合综合评分
            if all_score_lists:
                dim_keys = list(all_score_lists[0]['scores'].keys())
                composite = {}
                for k in dim_keys:
                    composite[k] = round(sum(d['weight'] * d['scores'].get(k, 0) for d in all_score_lists), 1)
                overall = round(sum(d['weight'] * d['overall'] for d in all_score_lists), 1)
                # 构建 score_list 以便模板复用
                group_composite_scores = {
                    'overall': overall,
                    'score_list': [{'key': k, 'label': k, 'score': composite[k]} for k in dim_keys],
                }

            # ★ 组合相关性与互补深度分析
            if len(adjusted_strategies) >= 2:
                portfolio_correlation = compute_portfolio_correlation(
                    adjusted_strategies, decisions_map
                )
        except Exception:
            log.exception('组合画像计算失败 group_id=%s', group_id)

    # 判断是否有自定义配比（与原始值不同）
    has_saved_diff = bool(saved_alloc)  # 有保存的策略配比
    if saved_total is not None and abs(saved_total - group['total_capital']) > 0.01:
        has_saved_diff = True
    is_custom_alloc = bool(has_saved_diff or total_capital_override or any(
        request.args.get(f'alloc_{s["id"]}', '') for s in group_strategies
    ))

    all_groups = load_groups()

    plans = group.get('plans', [])
    final_plan_id = group.get('final_plan_id')

    return render_template('group_detail.html',
                           group=group,
                           group_strategies=adjusted_strategies,
                           trading_capital=round(trading_capital, 2),
                           reserve_capital=round(reserve_capital, 2),
                           total_capital=round(total_capital, 2),
                           available_years=available_years,
                           start_year=start_year,
                           mode=mode,
                           active_tab=active_tab,
                           group_metrics=group_metrics,
                           per_strategy=per_strategy,
                           yearly_returns_full=yearly_returns_full,
                           all_groups=all_groups,
                           is_custom_alloc=is_custom_alloc,
                           plans=plans,
                           final_plan_id=final_plan_id,
                           group_profiles=group_profiles,
                           group_composite_scores=group_composite_scores,
                           portfolio_correlation=portfolio_correlation)


# ============================== 策略组 - 保存配比 ==============================

@bp.route('/group/<int:group_id>/save_alloc', methods=['POST'])
def group_save_alloc(group_id):
    """保存用户调整的资金配比到 groups.json"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    data = request.get_json(silent=True) or {}
    alloc = data.get('allocations', {})   # {str(strategy_id): capital}
    total = data.get('total_capital', None)

    updates = {}
    # 允许传空 dict 来清除
    updates['saved_allocations'] = {str(k): float(v) for k, v in alloc.items()} if alloc else {}
    if total is not None:
        updates['saved_total_capital'] = float(total)
    else:
        updates['saved_total_capital'] = None

    update_group(group_id, updates)

    return jsonify({'ok': True})


# ============================== 策略组 - 方案管理 ==============================

@bp.route('/group/<int:group_id>/plan/save', methods=['POST'])
def plan_save(group_id):
    """保存当前配比为一个命名方案"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    data = request.get_json(silent=True) or {}
    name = data.get('name', '').strip()
    if not name:
        return jsonify({'ok': False, 'msg': '方案名称不能为空'}), 400

    alloc = data.get('allocations', {})
    total = data.get('total_capital', group['total_capital'])

    plans = group.get('plans', [])
    max_pid = max([p.get('id', 0) for p in plans], default=0)
    new_plan = {
        'id': max_pid + 1,
        'name': name,
        'total_capital': float(total),
        'allocations': {str(k): float(v) for k, v in alloc.items()},
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
    }
    plans.append(new_plan)
    update_group(group_id, {'plans': plans})
    return jsonify({'ok': True, 'plan': new_plan})


@bp.route('/group/<int:group_id>/plan/<int:plan_id>/delete', methods=['POST'])
def plan_delete(group_id, plan_id):
    """删除一个方案"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    plans = [p for p in group.get('plans', []) if p['id'] != plan_id]
    updates = {'plans': plans}
    # 如果删除的是最终方案，清除 final_plan_id
    if group.get('final_plan_id') == plan_id:
        updates['final_plan_id'] = None
    update_group(group_id, updates)
    return jsonify({'ok': True})


@bp.route('/group/<int:group_id>/plan/<int:plan_id>/set_final', methods=['POST'])
def plan_set_final(group_id, plan_id):
    """设置/取消最终方案"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    # 如果已经是最终方案，取消设置
    if group.get('final_plan_id') == plan_id:
        update_group(group_id, {'final_plan_id': None})
        return jsonify({'ok': True, 'is_final': False})

    # 检查方案是否存在
    plans = group.get('plans', [])
    if not any(p['id'] == plan_id for p in plans):
        return jsonify({'ok': False, 'msg': '方案不存在'}), 404

    update_group(group_id, {'final_plan_id': plan_id})
    return jsonify({'ok': True, 'is_final': True})


@bp.route('/group/<int:group_id>/plan/<int:plan_id>/rename', methods=['POST'])
def plan_rename(group_id, plan_id):
    """修改方案名称"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    data = request.get_json(silent=True) or {}
    new_name = data.get('name', '').strip()
    if not new_name:
        return jsonify({'ok': False, 'msg': '名称不能为空'}), 400

    plans = group.get('plans', [])
    for p in plans:
        if p['id'] == plan_id:
            p['name'] = new_name
            break
    else:
        return jsonify({'ok': False, 'msg': '方案不存在'}), 404

    update_group(group_id, {'plans': plans})
    return jsonify({'ok': True})


@bp.route('/group/<int:group_id>/plan/<int:plan_id>/load', methods=['POST'])
def plan_load(group_id, plan_id):
    """加载方案配比（返回配比数据，前端填入表单）"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    plans = group.get('plans', [])
    plan = next((p for p in plans if p['id'] == plan_id), None)
    if not plan:
        return jsonify({'ok': False}), 404

    return jsonify({'ok': True, 'plan': plan})


@bp.route('/group/<int:group_id>/plan/compare', methods=['POST'])
def plan_compare(group_id):
    """对比多个方案的指标"""
    group = get_group(group_id)
    if not group:
        return jsonify({'ok': False}), 404

    data = request.get_json(silent=True) or {}
    plan_ids = data.get('plan_ids', [])
    if len(plan_ids) < 2:
        return jsonify({'ok': False, 'msg': '至少选择两个方案'}), 400

    plans = group.get('plans', [])
    selected = [p for p in plans if p['id'] in plan_ids]
    if len(selected) < 2:
        return jsonify({'ok': False, 'msg': '选中方案不足'}), 400

    strategies = load_strategies()
    gs = [s for s in strategies if s['id'] in group.get('strategy_ids', [])]

    # 预加载决策
    dm = {}
    all_years = set()
    for s in gs:
        fp = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if os.path.exists(fp):
            try:
                decs = cached_decisions(fp)
                dm[s['id']] = decs
                yrs = [d['exit_time'].year for d in decs if d.get('exit_time')]
                all_years.update(yrs)
            except Exception:
                pass

    if not all_years:
        return jsonify({'ok': False, 'msg': '无交易数据'})

    # 使用前端传入的分析周期，否则自动检测
    req_start_year = data.get('start_year')
    req_mode = data.get('mode', 'yearly')

    if req_start_year:
        start_yr = int(req_start_year)
    else:
        common = None
        for s in gs:
            decs = dm.get(s['id'], [])
            yr_set = set(d['exit_time'].year for d in decs if d.get('exit_time'))
            common = yr_set if common is None else common & yr_set
        start_yr = min(common) if common else min(all_years)

    end_yr = start_yr if req_mode == 'yearly' else None

    results = []
    for plan in selected:
        tc = plan['total_capital']
        alloc = plan['allocations']

        adj = []
        for s in gs:
            sa = dict(s)
            sa['original_capital'] = s['initial_capital']
            if str(s['id']) in alloc:
                sa['initial_capital'] = alloc[str(s['id'])]
            adj.append(sa)

        try:
            gm, ps = calculate_group_metrics(adj, start_yr, dm, tc, end_year=end_yr)
            results.append({
                'plan_id': plan['id'],
                'plan_name': plan['name'],
                'total_capital': tc,
                'total_pnl': gm['total_pnl'],
                'total_return_pct': gm['total_return_pct'],
                'max_drawdown_pct': gm['max_drawdown_pct'],
                'win_rate': gm['win_rate'],
                'profit_loss_ratio': gm['profit_loss_ratio'],
                'expected_value': gm['expected_value'],
                'decision_count': gm['decision_count'],
                'flat_ratio': gm['flat_ratio'],
                'capital_utilization': gm['capital_utilization'],
                'sortino_ratio': gm['sortino_ratio'],
                'sharpe_ratio': gm['sharpe_ratio'],
                'final_equity': gm['final_equity'],
                'per_strategy': [{
                    'name': p['name'],
                    'initial_capital': p['initial_capital'],
                    'total_pnl': p.get('total_pnl', 0),
                    'total_return_pct': p.get('total_return_pct', 0),
                } for p in ps],
            })
        except Exception:
            results.append({
                'plan_id': plan['id'],
                'plan_name': plan['name'],
                'error': '计算失败',
            })

    mode_label = f'仅 {start_yr} 年' if req_mode == 'yearly' else f'从 {start_yr} 年起'
    return jsonify({'ok': True, 'results': results, 'start_year': start_yr, 'mode': req_mode, 'mode_label': mode_label})


# ============================== 策略组 - 删除 ==============================

@bp.route('/group/<int:group_id>/delete', methods=['POST'])
def group_delete(group_id):
    group = get_group(group_id)
    if group:
        delete_group(group_id)
        flash(f'策略组「{group["name"]}」已删除', 'success')
    return redirect(url_for('index'))


# ============================== 策略组 - 导出配置（供影子系统导入） ==============================

@bp.route('/api/group/<int:group_id>/export-config')
def group_export_config(group_id):
    """导出策略组配置 JSON，供影子系统粘贴导入"""
    group = get_group(group_id)
    if not group:
        return jsonify({'error': f'策略组 {group_id} 不存在'}), 404

    strategies = load_strategies()
    strategy_map = {s['id']: s for s in strategies}
    strategy_ids = group.get('strategy_ids', [])

    # 构建策略配置列表
    strategies_config = []
    for sid in strategy_ids:
        s = strategy_map.get(sid)
        if not s:
            continue
        strategies_config.append({
            'id': s['id'],
            'name': s['name'],
            'pair': s['pair'],
            'market_type': s.get('market_type', 'swap'),
            'timeframe': s['timeframe'],
            'leverage': s['leverage'],
            'sub_strategy_config': s.get('sub_strategy_config', {}),
        })

    # 计算权重
    saved_alloc = group.get('saved_allocations', {})
    saved_total = group.get('saved_total_capital') or 0
    weights = {}
    if saved_total > 0 and saved_alloc:
        for sid in strategy_ids:
            alloc = saved_alloc.get(str(sid), 0)
            weights[str(sid)] = round(alloc / saved_total, 4)
    elif strategy_ids:
        equal_w = round(1.0 / len(strategy_ids), 4)
        for sid in strategy_ids:
            weights[str(sid)] = equal_w

    config = {
        'version': '1.0',
        'type': 'strategy_group_config',
        'exported_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'group': {
            'id': group['id'],
            'name': group['name'],
            'strategy_ids': strategy_ids,
        },
        'strategies': strategies_config,
        'weights': weights,
    }
    return jsonify(config)
