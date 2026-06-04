"""灰雾Lite — 本地策略分析工具（Flask 入口）

7 个模块：交易策略 / 市场回归 / 组合分析 / 动态调仓 / K线行情 / 宏观周期 / 设置
纯本地自用：无执行域、无云部署、无登录。
"""

import os
import logging
from dotenv import load_dotenv
from flask import Flask, render_template, jsonify, redirect, request

load_dotenv(override=True)

from core.log import setup as setup_logging, get_logger
from core.telegram_bot import init_scheduler as tg_init_scheduler

setup_logging(level=logging.INFO)
log = get_logger('app')

# ═══════════════════════════════════════ Flask App ═══════════════════════════════════════

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'greyfog-lite-local')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB
app.json.sort_keys = False  # 保留 dict 插入顺序


@app.context_processor
def inject_system_context():
    """灰雾Lite 单系统，导航固定上下文。"""
    return {'current_system': 'backtesting', 'greyfog_mode': 'full', 'cloud_modules': []}


@app.template_filter('fmth')
def format_hours(value):
    """小时数 → 可读字符串：<24 显示 'n小时'，≥24 显示 'n天n小时'"""
    try:
        h = float(value)
    except (TypeError, ValueError):
        return str(value)
    if h < 24:
        return f'{round(h, 1)}小时'
    days = int(h // 24)
    remain = round(h % 24, 1)
    if remain == 0:
        return f'{days}天'
    return f'{days}天{remain}小时'


# ═══════════════════════════════════════ Blueprint 注册 ═══════════════════════════════════════

from blueprints.strategy import bp as strategy_bp
from blueprints.group import bp as group_bp
from blueprints.portfolio import bp as portfolio_bp
from blueprints.rebalance import bp as rebalance_bp
from blueprints.market import bp as market_bp
from blueprints.kline import bp as kline_bp
from blueprints.settings import bp as settings_bp

for _bp in (strategy_bp, group_bp, portfolio_bp, rebalance_bp, market_bp, kline_bp, settings_bp):
    app.register_blueprint(_bp)


# ═══════════════════════════════════════ 错误处理 ═══════════════════════════════════════

@app.errorhandler(404)
def page_not_found(e):
    return redirect('/backtesting')


@app.errorhandler(500)
def internal_error(e):
    log.exception('服务器内部错误')
    return jsonify({'error': '服务器内部错误，请查看控制台日志'}), 500


# ═══════════════════════════════════════ 首页 ═══════════════════════════════════════

from config import TRADE_LISTS_DIR
from core.data_io import load_strategies, load_groups
from core.group_metrics import calculate_group_metrics
from core.cache import cached_decisions, get_cached_group_summaries, warmup
from core.kline_cache import init_db as kline_init_db


def _compute_group_summaries(strategies, groups):
    """计算首页所需的组合摘要指标（仅在缓存 miss 时调用）。"""
    group_summaries = {}
    for g in groups:
        try:
            gs = [s for s in strategies if s['id'] in g.get('strategy_ids', [])]
            if not gs:
                continue

            final_plan = None
            if g.get('final_plan_id'):
                final_plan = next((p for p in g.get('plans', []) if p['id'] == g['final_plan_id']), None)

            if final_plan:
                tc = final_plan['total_capital']
                use_alloc = final_plan['allocations']
            else:
                saved_alloc = g.get('saved_allocations', {})
                saved_total = g.get('saved_total_capital', None)
                tc = saved_total if saved_total is not None else g['total_capital']
                use_alloc = saved_alloc

            adj = []
            for s in gs:
                sa = dict(s)
                sa['original_capital'] = s['initial_capital']
                if str(s['id']) in use_alloc:
                    sa['initial_capital'] = use_alloc[str(s['id'])]
                adj.append(sa)

            dm = {}
            all_years = set()
            for s in adj:
                fp = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
                if os.path.exists(fp):
                    decs = cached_decisions(fp)
                    dm[s['id']] = decs
                    yrs = [d['exit_time'].year for d in decs if d.get('exit_time')]
                    all_years.update(yrs)

            if not all_years:
                continue

            common = None
            for s in adj:
                decs = dm.get(s['id'], [])
                yr_set = set(d['exit_time'].year for d in decs if d.get('exit_time'))
                common = yr_set if common is None else common & yr_set
            start_yr = min(common) if common else min(all_years)

            gm, _ = calculate_group_metrics(adj, start_yr, dm, tc)
            group_summaries[g['id']] = {
                'total_return_pct': gm['total_return_pct'],
                'max_drawdown_pct': gm['max_drawdown_pct'],
                'win_rate': gm['win_rate'],
                'profit_loss_ratio': gm['profit_loss_ratio'],
                'expected_value': gm['expected_value'],
                'decision_count': gm['decision_count'],
                'total_pnl': gm['total_pnl'],
                'start_year': start_yr,
            }
        except Exception:
            log.debug('组合 %s 摘要计算跳过', g.get('name', g.get('id')), exc_info=True)
    return group_summaries


@app.route('/')
def index():
    return redirect('/backtesting')


@app.route('/backtesting')
def backtesting():
    """首页 — 策略列表 + 组合概览"""
    strategies = load_strategies()
    groups = load_groups()
    group_summaries = get_cached_group_summaries(
        strategies, groups, TRADE_LISTS_DIR,
        compute_fn=lambda: _compute_group_summaries(strategies, groups)
    )
    return render_template('index.html', strategies=strategies, groups=groups,
                           group_summaries=group_summaries)


# ═══════════════════════════════════════ 启动 ═══════════════════════════════════════

def _startup():
    """启动预热缓存。"""
    import time
    log.info('★ 灰雾Lite 启动中，正在预热缓存...')
    t0 = time.time()
    strategies = load_strategies()
    warmup(TRADE_LISTS_DIR, strategies)
    groups = load_groups()
    get_cached_group_summaries(
        strategies, groups, TRADE_LISTS_DIR,
        compute_fn=lambda: _compute_group_summaries(strategies, groups)
    )
    kline_init_db()
    log.info('★ 预热完成，总耗时 %.1fs', time.time() - t0)


if __name__ == '__main__':
    import sys
    if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or '--no-reload' in sys.argv:
        _startup()
        tg_init_scheduler()
    _debug = os.environ.get('FLASK_DEBUG', 'true').lower() == 'true'
    _port = int(os.environ.get('FLASK_PORT', '5001'))
    app.run(debug=_debug, host='0.0.0.0', port=_port)
