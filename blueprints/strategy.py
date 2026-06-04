"""灰雾 · 策略蓝图 — 策略 CRUD、详情、排序、源代码、深度解读"""

import glob
import logging
import os
import json
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify

log = logging.getLogger('greyfog.bp.strategy')

from config import TRADE_LISTS_DIR, REPORTS_DIR, DATA_DIR

SOURCE_CODES_DIR = os.path.join(DATA_DIR, 'source_codes')
from core.data_io import (load_strategies, add_strategy, get_strategy, delete_strategy,
                           save_strategies, update_strategy, load_settings)
from core.parser import parse_trade_list, get_trade_summary
from core.metrics import identify_decisions, calculate_metrics, build_sub_strategy_comparison
from core.cache import cached_parse, cached_decisions, cached_profile
from core.market_analysis import get_btc_price_series

from core.alpha_attribution import compute_exit_attribution
from core.utils import get_data_tz

bp = Blueprint('strategy', __name__)

DNA_DIR = os.path.join(os.path.dirname(__file__), '..', 'data', 'dna')
ARCHIVE_DIR = os.path.join(os.path.dirname(__file__), '..', 'data', 'strategy_archives')


def load_dna(strategy_id):
    """读取策略 Alpha DNA 卡片数据，文件不存在返回 None"""
    path = os.path.join(DNA_DIR, f'{strategy_id}.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        log.exception('DNA 数据加载失败 strategy_id=%s', strategy_id)
        return None


# ============================== 创建策略 ==============================

@bp.route('/strategy/create', methods=['GET', 'POST'])
def strategy_create():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        version = request.form.get('version', '').strip()
        pair = request.form.get('pair', '').strip()
        market_type = request.form.get('market_type', 'swap').strip()
        data_timezone = request.form.get('data_timezone', 'UTC+8').strip()
        timeframe = request.form.get('timeframe', '1H').strip()
        strategy_type = request.form.get('strategy_type', 'mean_reversion').strip()
        description = request.form.get('description', '').strip()

        try:
            initial_capital = float(request.form.get('initial_capital', 0))
            leverage = float(request.form.get('leverage', 1))
        except (ValueError, TypeError):
            flash('本金或杠杆格式不正确', 'error')
            return render_template('strategy_create.html')

        if not name or not version:
            flash('策略名称和版本为必填项', 'error')
            return render_template('strategy_create.html')

        # 处理文件上传
        file = request.files.get('trade_list')
        if not file or file.filename == '':
            flash('请上传交易清单文件', 'error')
            return render_template('strategy_create.html')

        if not file.filename.endswith('.xlsx'):
            flash('请上传 .xlsx 格式的交易清单文件', 'error')
            return render_template('strategy_create.html')

        # 保存文件
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        safe_name = name.replace(' ', '_')
        filename = f"{safe_name}_{version}_{timestamp}.xlsx"
        filepath = os.path.join(TRADE_LISTS_DIR, filename)
        file.save(filepath)

        # 解析交易清单
        try:
            df = parse_trade_list(filepath)
            summary = get_trade_summary(df)
        except Exception as e:
            flash(f'交易清单解析失败: {str(e)}', 'error')
            if os.path.exists(filepath):
                os.remove(filepath)
            return render_template('strategy_create.html')

        # 运行指标计算
        report_filename = ''
        decisions = []
        try:
            decisions = identify_decisions(df)
            metrics = calculate_metrics(decisions, initial_capital, leverage)

            report_filename = f"report_{safe_name}_{version}_{timestamp}.json"
            report_path = os.path.join(REPORTS_DIR, report_filename)
            with open(report_path, 'w', encoding='utf-8') as f:
                json.dump(metrics, f, ensure_ascii=False, indent=2, default=str)
        except Exception:
            log.exception('策略创建时指标计算失败')

        # 提取年化收益率区间（排除当前未完成的年份）
        yearly_min, yearly_max, yearly_ytd = 0.0, 0.0, None
        if report_filename and 'metrics' in dir():
            yr = metrics.get('yearly_returns', [])
            if yr:
                current_year_str = str(datetime.now().year)
                completed = [r for r in yr if r['period'] != current_year_str]
                current = [r for r in yr if r['period'] == current_year_str]
                if current:
                    yearly_ytd = current[0]['return_pct']
                if completed:
                    pcts = [r['return_pct'] for r in completed]
                    yearly_min, yearly_max = min(pcts), max(pcts)
                elif current:
                    # 全部数据都在当前年，无已完成年份
                    yearly_min, yearly_max = 0.0, 0.0

        # 保存策略
        strategy_data = {
            'name': name,
            'version': version,
            'pair': pair,
            'market_type': market_type,
            'data_timezone': data_timezone,
            'initial_capital': initial_capital,
            'leverage': leverage,
            'timeframe': timeframe,
            'strategy_type': strategy_type,
            'description': description,
            'trade_list_file': filename,
            'report_file': report_filename,
            'trade_count': summary.get('entry_count', 0),
            'decision_count': len(decisions),
            'date_range_start': summary.get('date_range_start', ''),
            'date_range_end': summary.get('date_range_end', ''),
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'win_rate': metrics.get('win_rate', 0) if report_filename else 0,
            'profit_loss_ratio': metrics.get('profit_loss_ratio', 0) if report_filename else 0,
            'yearly_return_min': yearly_min,
            'yearly_return_max': yearly_max,
            'yearly_return_ytd': yearly_ytd,
            'design_goal': request.form.get('design_goal', '').strip(),
            'loss_mode': request.form.get('loss_mode', 'streak').strip(),
        }
        new_strategy = add_strategy(strategy_data)
        strategy_id = new_strategy['id']

        # 检测子策略：>1 个时跳转分析组配置页
        sub_names = sorted(set(
            d.get('sub_strategy', '') for d in decisions if d.get('sub_strategy')
        ))
        if len(sub_names) > 1:
            flash(f'策略「{name} {version}」创建成功，请配置子策略分析组', 'info')
            return redirect(url_for('strategy.strategy_configure_subs',
                                    strategy_id=strategy_id))

        flash(f'策略「{name} {version}」创建成功，已生成评估报告', 'success')
        return redirect(url_for('strategy.strategy_detail',
                                strategy_id=strategy_id))

    return render_template('strategy_create.html')


# ============================== 子策略分析组配置（创建后第二步） ==============================

@bp.route('/strategy/<int:strategy_id>/configure-subs', methods=['GET', 'POST'])
def strategy_configure_subs(strategy_id):
    """创建策略后的子策略分析组配置页。"""
    strategy = get_strategy(strategy_id)
    if not strategy:
        flash('策略不存在', 'error')
        return redirect(url_for('index'))

    # 检测子策略列表
    trade_file = strategy.get('trade_list_file', '')
    sub_names = []
    if trade_file:
        try:
            fp = os.path.join(TRADE_LISTS_DIR, trade_file)
            decs = identify_decisions(parse_trade_list(fp))
            sub_names = sorted(set(
                d.get('sub_strategy', '') for d in decs if d.get('sub_strategy')
            ))
        except Exception:
            pass

    if not sub_names:
        return redirect(url_for('strategy.strategy_detail',
                                strategy_id=strategy_id))

    if request.method == 'POST':
        sub_cfg = {}
        for sn in sub_names:
            ag = request.form.get(f'ag_{sn}', '').strip()
            if ag:
                sub_cfg[sn] = {'analysis_group': ag}
        if sub_cfg:
            update_strategy(strategy_id, {'sub_strategy_config': sub_cfg})
        flash(f'策略「{strategy["name"]} {strategy["version"]}」分析组配置完成', 'success')
        return redirect(url_for('strategy.strategy_detail',
                                strategy_id=strategy_id))

    return render_template('strategy_configure_subs.html',
                           strategy=strategy, sub_names=sub_names)


# ============================== 策略详情 / 评估报告 ==============================

@bp.route('/strategy/<int:strategy_id>')
def strategy_detail(strategy_id):
    strategy = get_strategy(strategy_id)
    if not strategy:
        flash('策略不存在', 'error')
        return redirect(url_for('index'))

    metrics = None
    full_periodic = None
    available_years = []
    available_subs = []   # 可用子策略列表
    sub_comparison = None  # 子策略对比数据
    filter_year = request.args.get('year', '')
    date_from = request.args.get('from', '')
    date_to = request.args.get('to', '')
    filter_sub = request.args.get('sub', '')  # 子策略筛选
    reset_capital = request.args.get('reset_capital', '')  # 是否从初始本金开始计算
    is_filtered = bool(filter_year or (date_from and date_to) or filter_sub)
    capital_at_start = strategy['initial_capital']     # 杠杆化资金线起始
    capital_at_start_1x = strategy['initial_capital']  # 1x 资金线起始

    all_decisions = []

    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    data_available = False

    df = None
    summary = None

    if os.path.exists(filepath):
        try:
            df = cached_parse(filepath)  # ★ 使用缓存，避免重复解析 Excel
            summary = get_trade_summary(df)
            data_available = True
        except Exception:
            log.exception('Excel 解析失败 strategy_id=%s', strategy_id)

    if data_available and df is not None:
        try:
            all_decisions = identify_decisions(df)

            # 可用年份
            available_years = sorted(set(
                d['exit_time'].year for d in all_decisions if d.get('exit_time')
            ))

            # 可用子策略
            available_subs = sorted(set(
                d['sub_strategy'] for d in all_decisions if d.get('sub_strategy')
            ))

            # 始终计算全量指标（用于周期收益率 + 保存报告）
            full_metrics = calculate_metrics(all_decisions, strategy['initial_capital'], strategy['leverage'])
            full_periodic = {
                'monthly_returns': full_metrics.get('monthly_returns', []),
                'quarterly_returns': full_metrics.get('quarterly_returns', []),
                'yearly_returns': full_metrics.get('yearly_returns', []),
            }

            # ---- 子策略对比分析（必须在筛选之前计算，此时 all_decisions 的 leveraged_pnl 基于全量）----
            if len(available_subs) > 1:
                sub_comparison = build_sub_strategy_comparison(all_decisions, strategy['initial_capital'], strategy['leverage'])

            # ---- 筛选逻辑 ----
            # 注意：full_metrics 的 calculate_metrics 已经在每个 decision 上
            # 设置了 leveraged_pnl（含杠杆的实际盈亏），直接累加即可。
            filtered_decisions = all_decisions
            if filter_year:
                try:
                    yr = int(filter_year)
                    filtered_decisions = [
                        d for d in all_decisions
                        if d.get('exit_time') and d['exit_time'].year == yr
                    ]
                    # 始终计算该年初的两条资金线起始值（累积资金）
                    capital_at_start = strategy['initial_capital']       # 杠杆化
                    capital_at_start_1x = strategy['initial_capital']    # 1x
                    for d in all_decisions:
                        if d.get('exit_time') and d['exit_time'].year >= yr:
                            break
                        capital_at_start += d.get('leveraged_pnl', d['total_pnl_usdt'])
                        capital_at_start_1x += d['total_pnl_usdt']
                except ValueError:
                    pass
            elif date_from and date_to:
                try:
                    dt_from = datetime.strptime(date_from, '%Y-%m-%d')
                    dt_to = datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)
                    filtered_decisions = [
                        d for d in all_decisions
                        if d.get('exit_time') and dt_from <= d['exit_time'] < dt_to
                    ]
                    # 始终计算筛选起始日的两条资金线起始值（累积资金）
                    capital_at_start = strategy['initial_capital']       # 杠杆化
                    capital_at_start_1x = strategy['initial_capital']    # 1x
                    for d in all_decisions:
                        if d.get('exit_time') and d['exit_time'] >= dt_from:
                            break
                        capital_at_start += d.get('leveraged_pnl', d['total_pnl_usdt'])
                        capital_at_start_1x += d['total_pnl_usdt']
                except ValueError:
                    pass

            # ---- 子策略筛选（可与年度/日期筛选叠加） ----
            if filter_sub:
                filtered_decisions = [
                    d for d in filtered_decisions
                    if d.get('sub_strategy') == filter_sub
                ]
                # 子策略筛选时，周期收益也按子策略计算
                sub_all_decisions = [
                    d for d in all_decisions
                    if d.get('sub_strategy') == filter_sub
                ]
                if sub_all_decisions:
                    sub_full_metrics = calculate_metrics(sub_all_decisions, strategy['initial_capital'], strategy['leverage'])
                    full_periodic = {
                        'monthly_returns': sub_full_metrics.get('monthly_returns', []),
                        'quarterly_returns': sub_full_metrics.get('quarterly_returns', []),
                        'yearly_returns': sub_full_metrics.get('yearly_returns', []),
                    }

            # 使用累积资金作为基数计算指标（保证所有百分比正确）
            if is_filtered and filtered_decisions:
                metrics = calculate_metrics(filtered_decisions, capital_at_start, strategy['leverage'], capital_at_start_1x)
            else:
                metrics = full_metrics

            # ---- 从初始本金计算：仅等比缩放资金曲线和绝对金额，百分比不变 ----
            if reset_capital and is_filtered and metrics and capital_at_start > 0:
                orig_capital = strategy['initial_capital']
                if abs(capital_at_start - orig_capital) > 0.01:
                    ratio = orig_capital / capital_at_start
                    # 缩放资金曲线
                    for point in metrics.get('equity_curve', []):
                        if point.get('equity') is not None:
                            point['equity'] = round(point['equity'] * ratio, 2)
                    # 缩放绝对金额指标
                    metrics['total_pnl'] = round(metrics['total_pnl'] * ratio, 2)
                    metrics['max_drawdown'] = round(metrics['max_drawdown'] * ratio, 2)
                    metrics['initial_capital'] = orig_capital
                capital_at_start = orig_capital


            # 只在全量视图下保存报告和更新策略元数据
            if not is_filtered:
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                report_filename = f"report_{strategy['name']}_{strategy['version']}_{timestamp}.json"
                report_path = os.path.join(REPORTS_DIR, report_filename)
                with open(report_path, 'w', encoding='utf-8') as f:
                    json.dump(metrics, f, ensure_ascii=False, indent=2, default=str)

                old_report = strategy.get('report_file', '')
                if old_report and old_report != report_filename:
                    old_path = os.path.join(REPORTS_DIR, old_report)
                    if os.path.exists(old_path):
                        os.remove(old_path)

                # 更新策略元数据
                strategy['report_file'] = report_filename
                strategy['trade_count'] = summary.get('entry_count', 0)
                strategy['decision_count'] = len(all_decisions)
                strategy['date_range_start'] = summary.get('date_range_start', '')
                strategy['date_range_end'] = summary.get('date_range_end', '')
                strategy['win_rate'] = metrics.get('win_rate', 0)
                strategy['profit_loss_ratio'] = metrics.get('profit_loss_ratio', 0)

                yr = full_periodic.get('yearly_returns', [])
                if yr:
                    current_year_str = str(datetime.now().year)
                    completed = [r for r in yr if r['period'] != current_year_str]
                    current = [r for r in yr if r['period'] == current_year_str]
                    strategy['yearly_return_ytd'] = current[0]['return_pct'] if current else None
                    if completed:
                        pcts = [r['return_pct'] for r in completed]
                        strategy['yearly_return_min'] = min(pcts)
                        strategy['yearly_return_max'] = max(pcts)
                    else:
                        strategy['yearly_return_min'] = 0.0
                        strategy['yearly_return_max'] = 0.0
                else:
                    strategy['yearly_return_min'] = 0.0
                    strategy['yearly_return_max'] = 0.0
                    strategy['yearly_return_ytd'] = None

                strategies = load_strategies()
                for s in strategies:
                    if s['id'] == strategy_id:
                        for key in ['report_file', 'trade_count', 'decision_count',
                                    'date_range_start', 'date_range_end',
                                    'win_rate', 'profit_loss_ratio',
                                    'yearly_return_min', 'yearly_return_max',
                                    'yearly_return_ytd']:
                            s[key] = strategy[key]
                        break
                save_strategies(strategies)
            else:
                strategy['trade_count'] = summary.get('entry_count', 0)
                strategy['decision_count'] = len(all_decisions)
                strategy['date_range_start'] = summary.get('date_range_start', '')
                strategy['date_range_end'] = summary.get('date_range_end', '')

        except Exception:
            log.exception('策略详情指标计算失败 strategy_id=%s', strategy_id)
            metrics = None

    # 获取所有策略列表（用于策略切换下拉）
    all_strategies = load_strategies()

    # ---- 策略画像（通过缓存层，与组合画像 Tab 共用同一份数据源） ----
    profile = None
    if metrics:
        try:
            settings = load_settings()
            filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
            profile = cached_profile(filepath, strategy, settings)
        except Exception:
            log.exception('策略画像计算失败 strategy_id=%s', strategy_id)

    # ---- Alpha 归因（Phase 1：出场端） ----
    alpha_attribution = None
    if all_decisions and not is_filtered:
        try:
            source_tz = get_data_tz(strategy.get('data_timezone', 'UTC+8'))
            alpha_attribution = compute_exit_attribution(
                all_decisions,
                pair=strategy.get('pair', ''),
                timeframe=strategy.get('timeframe', ''),
                source_tz=source_tz,
                leverage=strategy.get('leverage', 1.0),
            )
        except Exception:
            log.exception('Alpha 归因计算失败 strategy_id=%s', strategy_id)

    # 子策略类型映射（手动配置优先，WR 推断兜底）
    sub_type_map = {}
    if all_decisions:
        sub_wins = defaultdict(int)
        sub_totals = defaultdict(int)
        for d in all_decisions:
            sn = d.get('sub_strategy', '')
            if sn:
                sub_totals[sn] += 1
                if d.get('pnl_pct_capital', 0) > 0:
                    sub_wins[sn] += 1
        for sn, total in sub_totals.items():
            wr = sub_wins[sn] / total * 100 if total > 0 else 0
            sub_type_map[sn] = '均值回归' if wr >= 55 else '趋势捕捉'
    sub_config = strategy.get('sub_strategy_config', {})
    if sub_config:
        for sname, cfg in sub_config.items():
            if cfg.get('type'):
                sub_type_map[sname] = cfg['type']

    return render_template('strategy_detail.html',
                           strategy=strategy, metrics=metrics,
                           full_periodic=full_periodic,
                           available_years=available_years,
                           available_subs=available_subs,
                           filter_year=filter_year,
                           filter_sub=filter_sub,
                           date_from=date_from,
                           date_to=date_to,
                           reset_capital=reset_capital,
                           capital_at_start=round(capital_at_start, 2),
                           is_filtered=is_filtered,
                           all_strategies=all_strategies,
                           profile=profile,
                           sub_type_map=sub_type_map,
                           btc_price_series=get_btc_price_series(),
                           sub_comparison=sub_comparison,
                           alpha_attribution=alpha_attribution,
                           dna=load_dna(strategy_id))


# ============================== 深度解读 ==============================

@bp.route('/strategy/<int:strategy_id>/docs')
def strategy_docs(strategy_id):
    """深度解读页面：策略档案（JSON）+ 策略解读（MD）+ 策略源代码"""
    strategy = get_strategy(strategy_id)
    if not strategy:
        flash('策略不存在', 'error')
        return redirect(url_for('index'))

    # 策略档案 JSON（格尔曼产出的结构化档案）
    archive = None
    archive_path = os.path.join(ARCHIVE_DIR, f'{strategy_id}.json')
    if os.path.exists(archive_path):
        try:
            with open(archive_path, 'r', encoding='utf-8') as f:
                archive = json.load(f)
        except Exception:
            log.exception('策略档案加载失败 strategy_id=%s', strategy_id)

    # 策略解读 MD（原有文档，保留为归档参考）
    docs_dir = os.path.join(os.path.dirname(__file__), '..', 'docs')
    name = strategy['name']
    ver = strategy.get('version', '')
    base_name = name.split('-')[0] if '-' in name else name
    candidates = [
        f"策略解读_{name}{ver}.md",
        f"策略解读_{name}V{ver.lstrip('V')}.md",
        f"策略解读_{base_name}{ver}.md",
        f"策略解读_{base_name}V{ver.lstrip('V')}.md",
    ]
    md_content = None
    for fname in candidates:
        fpath = os.path.join(docs_dir, fname)
        if os.path.exists(fpath):
            with open(fpath, 'r', encoding='utf-8') as f:
                md_content = f.read()
            break
    source_code_path = os.path.join(SOURCE_CODES_DIR, f"{strategy_id}.pine")
    source_code = ''
    if os.path.exists(source_code_path):
        with open(source_code_path, 'r', encoding='utf-8') as f:
            source_code = f.read()
    # 云端（shadow 模式）源码文件不存在时标记为"仅本地查看"，本地始终可编辑
    greyfog_mode = os.environ.get('GREYFOG_MODE', 'full')
    source_code_local_only = (greyfog_mode == 'shadow' and not source_code)
    return render_template('strategy_docs.html', strategy=strategy,
                           archive=archive, md_content=md_content,
                           source_code=source_code,
                           source_code_local_only=source_code_local_only)


@bp.route('/api/strategy/<int:strategy_id>/source-code', methods=['POST'])
def save_source_code(strategy_id):
    """保存策略源代码到 data/source_codes/{id}.pine（不入 git）"""
    if not get_strategy(strategy_id):
        return jsonify({'error': '策略不存在'}), 404
    data = request.get_json()
    code = data.get('source_code', '')
    os.makedirs(SOURCE_CODES_DIR, exist_ok=True)
    path = os.path.join(SOURCE_CODES_DIR, f'{strategy_id}.pine')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(code)
    return jsonify({'status': 'ok'})


# ============================== 打开交易清单文件 ==============================

@bp.route('/open-file/<path:filename>')
def open_file(filename):
    filepath = os.path.join(TRADE_LISTS_DIR, filename)
    if os.path.exists(filepath):
        try:
            subprocess.Popen(['open', filepath])
        except Exception:
            flash('无法打开文件', 'error')
    else:
        flash('文件不存在', 'error')
    return redirect(request.referrer or url_for('index'))


# ============================== 编辑策略 ==============================

@bp.route('/strategy/<int:strategy_id>/edit', methods=['GET', 'POST'])
def strategy_edit(strategy_id):
    strategy = get_strategy(strategy_id)
    if not strategy:
        flash('策略不存在', 'error')
        return redirect(url_for('index'))

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        version = request.form.get('version', '').strip()
        pair = request.form.get('pair', '').strip()
        market_type = request.form.get('market_type', 'swap').strip()
        data_timezone = request.form.get('data_timezone', 'UTC+8').strip()
        timeframe = request.form.get('timeframe', '1H').strip()
        strategy_type = request.form.get('strategy_type', 'mean_reversion').strip()
        description = request.form.get('description', '').strip()

        try:
            initial_capital = float(request.form.get('initial_capital', 0))
            leverage = float(request.form.get('leverage', 1))
        except (ValueError, TypeError):
            flash('本金或杠杆格式不正确', 'error')
            return render_template('strategy_create.html', strategy=strategy, is_edit=True)

        if not name or not version:
            flash('策略名称和版本为必填项', 'error')
            return render_template('strategy_create.html', strategy=strategy, is_edit=True)

        updates = {
            'name': name,
            'version': version,
            'pair': pair,
            'market_type': market_type,
            'data_timezone': data_timezone,
            'initial_capital': initial_capital,
            'leverage': leverage,
            'timeframe': timeframe,
            'strategy_type': strategy_type,
            'description': description,
            'design_goal': request.form.get('design_goal', '').strip(),
            'loss_mode': request.form.get('loss_mode', 'streak').strip(),
        }

        # 子策略配置（类型 + 目标 + 分析组）
        sub_cfg = {}
        for key in request.form:
            if key.startswith('sub_') and key.endswith('_type'):
                sn = key[4:-5]  # 去掉 "sub_" 和 "_type"
                st = request.form.get(key, '').strip()
                sg = request.form.get(f'sub_{sn}_goal', '').strip()
                ag = request.form.get(f'sub_{sn}_analysis_group', '').strip()
                if st or sg or ag:
                    sub_cfg[sn] = {}
                    if st:
                        sub_cfg[sn]['type'] = st
                    if sg:
                        sub_cfg[sn]['goal'] = sg
                    if ag:
                        sub_cfg[sn]['analysis_group'] = ag
        if sub_cfg:
            updates['sub_strategy_config'] = sub_cfg
        elif strategy.get('sub_strategy_config'):
            # 用户清空了所有配置，移除
            updates['sub_strategy_config'] = {}

        # 处理可选的文件上传（重新上传交易清单）
        file = request.files.get('trade_list')
        if file and file.filename != '' and file.filename.endswith('.xlsx'):
            # 保存新文件
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            safe_name = name.replace(' ', '_')
            filename = f"{safe_name}_{version}_{timestamp}.xlsx"
            filepath = os.path.join(TRADE_LISTS_DIR, filename)
            file.save(filepath)

            # 验证新文件
            try:
                df = parse_trade_list(filepath)
                get_trade_summary(df)
            except Exception as e:
                flash(f'新交易清单解析失败: {str(e)}', 'error')
                if os.path.exists(filepath):
                    os.remove(filepath)
                return render_template('strategy_create.html', strategy=strategy, is_edit=True)

            # 删除旧文件
            old_file = strategy.get('trade_list_file', '')
            if old_file:
                old_path = os.path.join(TRADE_LISTS_DIR, old_file)
                if os.path.exists(old_path):
                    os.remove(old_path)
            updates['trade_list_file'] = filename

        update_strategy(strategy_id, updates)
        flash(f'策略「{name} {version}」已更新', 'success')
        return redirect(url_for('strategy.strategy_detail', strategy_id=strategy_id))

    # 获取子策略列表
    sub_names = []
    trade_file = strategy.get('trade_list_file', '')
    if trade_file:
        try:
            fp = os.path.join(TRADE_LISTS_DIR, trade_file)
            decs = cached_decisions(fp)
            sub_names = sorted(set(d.get('sub_strategy', '') for d in decs if d.get('sub_strategy')))
        except Exception:
            pass

    return render_template('strategy_create.html', strategy=strategy, is_edit=True, sub_names=sub_names)


# ============================== 删除策略 ==============================

@bp.route('/strategy/<int:strategy_id>/delete', methods=['POST'])
def strategy_delete(strategy_id):
    strategy = get_strategy(strategy_id)
    if strategy:
        trade_file = strategy.get('trade_list_file', '')
        if trade_file:
            filepath = os.path.join(TRADE_LISTS_DIR, trade_file)
            if os.path.isfile(filepath):
                os.remove(filepath)
        report_file = strategy.get('report_file', '')
        if report_file:
            report_path = os.path.join(REPORTS_DIR, report_file)
            if os.path.isfile(report_path):
                os.remove(report_path)
        # 清理关联的衍生文件（archive / dna / gehrman_analysis / source_code）
        for derived in [
            os.path.join(ARCHIVE_DIR, f'{strategy_id}.json'),
            os.path.join(DATA_DIR, 'dna', f'{strategy_id}.json'),
            os.path.join(SOURCE_CODES_DIR, f'{strategy_id}.pine'),
        ]:
            if os.path.isfile(derived):
                os.remove(derived)
        for gf in glob.glob(os.path.join(DATA_DIR, 'gehrman_analyses', f'gehrman_{strategy_id}_*.json')):
            os.remove(gf)
        delete_strategy(strategy_id)
        flash(f'策略「{strategy.get("name", "?")} {strategy.get("version", "")}」已删除', 'success')
    return redirect(url_for('index'))


# ============================== 策略排序 ==============================

@bp.route('/strategy/<int:strategy_id>/move/<direction>', methods=['POST'])
def strategy_move(strategy_id, direction):
    """上移/下移策略在列表中的位置"""
    strategies = load_strategies()
    idx = next((i for i, s in enumerate(strategies) if s['id'] == strategy_id), None)
    if idx is None:
        return redirect(url_for('index'))

    if direction == 'up' and idx > 0:
        strategies[idx], strategies[idx - 1] = strategies[idx - 1], strategies[idx]
    elif direction == 'down' and idx < len(strategies) - 1:
        strategies[idx], strategies[idx + 1] = strategies[idx + 1], strategies[idx]

    save_strategies(strategies)
    return redirect(url_for('index'))


@bp.route('/api/strategies/reorder', methods=['POST'])
def strategies_reorder():
    """拖拽排序后批量更新策略顺序（接收 id 列表）"""
    data = request.get_json(silent=True)
    if not data or 'order' not in data:
        return jsonify({'ok': False, 'msg': '缺少 order 参数'}), 400

    new_order = data['order']  # [int, int, ...]
    strategies = load_strategies()
    id_map = {s['id']: s for s in strategies}

    reordered = []
    for sid in new_order:
        sid = int(sid)
        if sid in id_map:
            reordered.append(id_map.pop(sid))
    # 把不在 new_order 中的（理论上不会发生）追加到末尾
    for s in strategies:
        if s['id'] in id_map:
            reordered.append(s)

    save_strategies(reordered)
    return jsonify({'ok': True})


# ============================== Phase B：导出单策略配置 ==============================

@bp.route('/api/strategy/<int:strategy_id>/export-config')
def strategy_export_config(strategy_id):
    """导出单策略配置 JSON，供影子系统粘贴导入。

    Phase B：单策略配置使用独立 type 'strategy_config'，与策略组的
    'strategy_group_config' 区分。前端导入弹窗按 type 分流到不同后端 endpoint。
    """
    s = get_strategy(strategy_id)
    if not s:
        return jsonify({'error': f'策略 {strategy_id} 不存在'}), 404

    config = {
        'version': '1.0',
        'type': 'strategy_config',
        'exported_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'strategy': {
            'id': s['id'],
            'name': s['name'],
            'pair': s['pair'],
            'market_type': s.get('market_type', 'swap'),
            'timeframe': s['timeframe'],
            'leverage': s['leverage'],
            'sub_strategy_config': s.get('sub_strategy_config', {}),
        },
    }
    return jsonify(config)
