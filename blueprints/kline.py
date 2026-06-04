"""灰雾 — K线行情 + 指标引擎 Blueprint"""

import logging
import os
import json
from datetime import datetime as _dt

from flask import Blueprint, render_template, request, jsonify

log = logging.getLogger('greyfog.bp.kline')
from config import TRADE_LISTS_DIR
from core.data_io import load_strategies, load_groups, get_strategy, get_group
from core.cache import cached_decisions
from core.okx_kline import fetch_kline, fetch_kline_extended, TIMEFRAME_MAP, PAIR_DISPLAY, fetch_24h_ticker
from core.trend_detector import detect_trends, get_timeframe_defaults
from core.capture_calculator import calculate_capture
from core.kline_cache import (
    query_candles, query_candles_before, query_candles_after,
    save_candles, get_cache_stats, get_sync_status, start_sync, get_latest_prices,
    is_stale, quick_refresh, get_meta, CACHE_PAIRS, CACHE_TIMEFRAMES
)
from core.indicator_engine import compute_indicators, compute_snapshot, get_indicator_meta, BUILTIN_INDICATORS
from core.utils import dt_to_utc_ms, get_data_tz

bp = Blueprint('kline', __name__)


# ============================== K线行情 ==============================

@bp.route('/kline')
def kline_page():
    """K线行情页面"""
    # 支持从策略详情页跳转：带上 strategyId / decisionId / groupId
    strategy_id = request.args.get('strategyId', type=int)
    decision_id = request.args.get('decisionId', type=int)
    group_id = request.args.get('groupId', type=int)

    # 如果有 strategyId，查找该策略所属的组
    init_pair = None
    strategy_name = None
    init_timeframe = None
    tf_fallback = False  # 标记是否因缓存不足而降级了时间框架
    if strategy_id:
        strategy = get_strategy(strategy_id)
        if strategy:
            init_pair = strategy.get('pair', 'BTC-USDT')
            strategy_name = strategy.get('name', '')
            init_timeframe = strategy.get('timeframe')  # 策略自带的时间级别
            # 检查该币种+时间框架的缓存覆盖是否足够
            # 如果缓存数据不足（如5m只有碎片），降级到有完整历史的时间框架
            if init_pair and init_timeframe and decision_id:
                meta = get_meta(init_pair, init_timeframe)
                strategy_start = strategy.get('date_range_start', '')
                if meta and strategy_start:
                    try:
                        strat_start_ts = int(_dt.strptime(strategy_start, '%Y-%m-%d').timestamp() * 1000)
                        # 如果缓存最早时间 远晚于 策略开始时间，说明历史数据不足
                        if meta['earliest_ts'] and meta['earliest_ts'] > strat_start_ts + 30 * 24 * 3600 * 1000:
                            # 依次尝试 1H → 4H 降级
                            for fallback_tf in ['1H', '4H']:
                                fb_meta = get_meta(init_pair, fallback_tf)
                                if fb_meta and fb_meta['earliest_ts'] and fb_meta['earliest_ts'] <= strat_start_ts + 30 * 24 * 3600 * 1000:
                                    init_timeframe = fallback_tf
                                    tf_fallback = True
                                    break
                    except Exception:
                        log.debug('时间框架降级检查失败 pair=%s tf=%s', init_pair, init_timeframe)
            # 如果没有指定 groupId，自动查找该策略所属的第一个组
            if not group_id:
                groups = load_groups()
                for g in groups:
                    if strategy_id in g.get('strategy_ids', []):
                        group_id = g['id']
                        break
    elif group_id:
        # 只有 groupId、没有 strategyId —— 从策略组合页面跳转
        # 以组内第一个策略为主策略
        group = get_group(group_id)
        if group and group.get('strategy_ids'):
            first_sid = group['strategy_ids'][0]
            first_strategy = get_strategy(first_sid)
            if first_strategy:
                strategy_id = first_sid
                init_pair = first_strategy.get('pair', 'BTC-USDT')
                strategy_name = first_strategy.get('name', '')

    return render_template('kline.html',
                           pairs=CACHE_PAIRS,
                           pair_display=PAIR_DISPLAY,
                           timeframes=list(TIMEFRAME_MAP.keys()),
                           init_strategy_id=strategy_id,
                           init_decision_id=decision_id,
                           init_group_id=group_id,
                           init_pair=init_pair,
                           init_strategy_name=strategy_name,
                           init_timeframe=init_timeframe,
                           tf_fallback=tf_fallback)


@bp.route('/api/kline')
def api_kline():
    """K线数据API — 优先从本地缓存读取，支持日期范围 + 自动增量刷新"""
    inst_id = request.args.get('instId', 'BTC-USDT')
    bar = request.args.get('bar', '1H')
    count = int(request.args.get('count', '1000'))
    min_count = int(request.args.get('minCount', '0'))
    source = request.args.get('source', 'auto')  # auto / cache / live
    start_ts = request.args.get('startTs', type=int)
    end_ts = request.args.get('endTs', type=int)
    auto_refresh_flag = request.args.get('autoRefresh', type=int, default=0)

    # 自动增量刷新：进入页面时自动拉取最新K线
    if auto_refresh_flag and source != 'live':
        try:
            meta = get_meta(inst_id, bar)
            if not meta or not meta.get('latest_ts'):
                # 缓存完全为空 → 拉取最新一批数据种子
                result = fetch_kline(inst_id=inst_id, bar=bar, limit=300)
                if result.get('success') and result.get('data'):
                    save_candles(inst_id, bar, result['data'])
            elif is_stale(inst_id, bar):
                quick_refresh(inst_id, bar)
        except Exception:
            log.debug('自动刷新失败 %s/%s', inst_id, bar)

    # 尝试从缓存读取
    if source != 'live':
        if start_ts and end_ts:
            # 日期范围模式：获取范围内所有K线
            cached = query_candles(inst_id, bar, start_ts=start_ts, end_ts=end_ts)
            # 不足 minCount 根时，用更早的数据回填
            if min_count > 0 and len(cached) < min_count:
                needed = min_count - len(cached)
                backfill_ts = cached[0]['ts'] if cached else start_ts
                backfill = query_candles_before(inst_id, bar, backfill_ts, needed)
                cached = backfill + cached

            if cached:
                return jsonify({
                    "success": True,
                    "data": cached,
                    "inst_id": inst_id,
                    "bar": bar,
                    "error": "",
                    "source": "cache",
                    "count": len(cached),
                })

            # 缓存范围内无数据 — 判断缓存是否有任何数据
            meta = get_meta(inst_id, bar)
            if meta and meta.get('count', 0) > 0:
                # 缓存有数据但不在用户选择的范围内 → 返回空（用户选了未同步的范围）
                return jsonify({
                    "success": True,
                    "data": [],
                    "inst_id": inst_id,
                    "bar": bar,
                    "error": "",
                    "source": "cache",
                    "count": 0,
                })
            # 缓存完全无数据 → 继续尝试实时拉取
        else:
            # 无日期范围：取最新 count 根
            cached = query_candles(inst_id, bar, limit=count)

        if cached:
            return jsonify({
                "success": True,
                "data": cached,
                "inst_id": inst_id,
                "bar": bar,
                "error": "",
                "source": "cache",
                "count": len(cached),
            })

    # 缓存无数据或指定 live → 实时拉取（仅无日期范围时才到这里）
    if source == 'cache':
        return jsonify({
            "success": False, "data": [], "inst_id": inst_id, "bar": bar,
            "error": "缓存中无数据，请先同步", "source": "cache",
        })

    if count <= 300:
        result = fetch_kline(inst_id=inst_id, bar=bar, limit=count)
    else:
        result = fetch_kline_extended(inst_id=inst_id, bar=bar, count=count)
    result['source'] = 'live'

    # 实时拉取的数据顺便写入缓存
    if result.get('success') and result.get('data'):
        try:
            save_candles(inst_id, bar, result['data'])
        except Exception:
            log.debug('实时数据写缓存失败 %s/%s', inst_id, bar)

    return jsonify(result)


@bp.route('/api/kline/extend')
def api_kline_extend():
    """
    K线增量加载API — 向前/向后加载更多K线数据。
    参数:
        instId:    交易对
        bar:       时间框架
        beforeTs:  向前加载：获取此时间戳之前的K线
        afterTs:   向后加载：获取此时间戳之后的K线
        count:     加载数量（默认200）
    """
    inst_id = request.args.get('instId', 'BTC-USDT')
    bar = request.args.get('bar', '1H')
    count = int(request.args.get('count', '200'))
    before_ts = request.args.get('beforeTs', type=int)
    after_ts = request.args.get('afterTs', type=int)

    if before_ts:
        data = query_candles_before(inst_id, bar, before_ts, count)
    elif after_ts:
        data = query_candles_after(inst_id, bar, after_ts, count)
    else:
        return jsonify({"success": False, "data": [], "error": "需要 beforeTs 或 afterTs 参数"})

    return jsonify({
        "success": True,
        "data": data,
        "count": len(data),
        "inst_id": inst_id,
        "bar": bar,
    })


@bp.route('/api/kline/trades')
def api_kline_trades():
    """获取策略交易标记数据，用于在K线图上显示交易决策。
    支持三种调用方式：
    1. strategyId + groupId → 主策略 + 组内其他策略
    2. strategyId (不带 groupId) → 自动查找所属组
    3. strategyIds=1,2,3 → 指定多个策略（从K线页面选择器）
    """
    strategy_id = request.args.get('strategyId', type=int)
    group_id = request.args.get('groupId', type=int)
    strategy_ids_str = request.args.get('strategyIds', '')  # 逗号分隔的多策略ID

    strategies = load_strategies()
    groups = load_groups()

    strategy_list = []
    group_name = None
    main_strategy_id = strategy_id  # 用于标记哪个是"主策略"

    if strategy_ids_str:
        # 模式3: 指定多个策略ID
        try:
            ids = [int(x.strip()) for x in strategy_ids_str.split(',') if x.strip()]
        except ValueError:
            return jsonify({"success": False, "error": "strategyIds 格式无效"})
        for sid in ids:
            for s in strategies:
                if s['id'] == sid:
                    strategy_list.append(s)
                    break
        if not main_strategy_id and strategy_list:
            main_strategy_id = strategy_list[0]['id']
    elif strategy_id:
        # 模式1/2: 主策略 + 组
        main_strategy = None
        for s in strategies:
            if s['id'] == strategy_id:
                main_strategy = s
                break
        if not main_strategy:
            return jsonify({"success": False, "error": f"策略 {strategy_id} 不存在"})
        strategy_list = [main_strategy]

        # 如果没有指定 groupId，自动查找所属组
        if not group_id:
            for g in groups:
                if strategy_id in g.get('strategy_ids', []):
                    group_id = g['id']
                    break

        if group_id:
            for g in groups:
                if g['id'] == group_id:
                    group_name = g['name']
                    for s in strategies:
                        if s['id'] in g.get('strategy_ids', []) and s['id'] != strategy_id:
                            strategy_list.append(s)
                    break
    else:
        return jsonify({"success": False, "error": "缺少 strategyId 或 strategyIds 参数"})

    # 颜色分配
    trade_colors = ['#f59e0b', '#3b82f6', '#a855f7', '#ec4899', '#14b8a6', '#f97316', '#6366f1', '#10b981']
    result_strategies = []

    for idx, s in enumerate(strategy_list):
        filepath = os.path.join(TRADE_LISTS_DIR, s.get('trade_list_file', ''))
        if not os.path.exists(filepath):
            continue

        try:
            decisions = cached_decisions(filepath)
        except Exception:
            log.debug('加载决策失败 strategy=%s', s.get('name', s['id']))
            continue

        pair = s.get('pair', 'BTC-USDT')
        source_tz = get_data_tz(s.get('data_timezone', 'UTC+8'))

        trades = []
        for d in decisions:
            entry_group = d.get('entries')
            exit_group = d.get('exits')
            is_win = bool(d.get('is_win', False))
            decision_id = int(d.get('decision_id', 0))
            sub_strategy = str(d.get('sub_strategy', ''))
            exit_reason = str(d.get('exit_reason', ''))

            if entry_group is not None and not entry_group.empty:
                for _, row in entry_group.iterrows():
                    ts = dt_to_utc_ms(row['datetime'], source_tz=source_tz)
                    qty = row.get('quantity', 0)
                    trades.append({
                        'ts': ts,
                        'price': float(row.get('price', 0)),
                        'type': 'entry',
                        'decisionId': decision_id,
                        'isWin': is_win,
                        'value': float(row.get('value', 0)),
                        'quantity': float(qty) if qty is not None and str(qty) != 'nan' else 0.0,
                        'subStrategy': sub_strategy,
                    })

            if exit_group is not None and not exit_group.empty:
                for _, row in exit_group.iterrows():
                    ts = dt_to_utc_ms(row['datetime'], source_tz=source_tz)
                    pnl_val = row.get('pnl_usdt', 0)
                    qty = row.get('quantity', 0)
                    trades.append({
                        'ts': ts,
                        'price': float(row.get('price', 0)),
                        'type': 'exit',
                        'decisionId': decision_id,
                        'isWin': is_win,
                        'pnl': float(pnl_val) if pnl_val is not None and str(pnl_val) != 'nan' else 0.0,
                        'pnlPct': float(d.get('pnl_pct', 0)),
                        'quantity': float(qty) if qty is not None and str(qty) != 'nan' else 0.0,
                        'exitReason': exit_reason,
                    })

        result_strategies.append({
            'strategyId': int(s['id']),
            'strategyName': str(s['name']),
            'pair': str(pair),
            'color': str(trade_colors[idx % len(trade_colors)]),
            'isMain': bool(s['id'] == main_strategy_id),
            'trades': trades,
        })

    return jsonify({
        "success": True,
        "strategies": result_strategies,
        "groupName": group_name,
    })


@bp.route('/api/kline/prices')
def api_kline_prices():
    """获取所有币种最新价格和涨跌幅（从缓存读取，极快）"""
    prices = get_latest_prices(CACHE_PAIRS)
    return jsonify({"success": True, "prices": prices})


@bp.route('/api/kline/ticker')
def api_kline_ticker():
    """获取指定币种的 24h Ticker 数据（实时价格、24h涨跌、高低、成交额）"""
    pair = request.args.get('pair', 'BTC-USDT')
    inst_id = pair  # OKX instId 格式与我们一致
    data = fetch_24h_ticker(inst_id)
    return jsonify(data)


@bp.route('/api/kline/strategies')
def api_kline_strategies():
    """获取所有策略和策略组列表，用于K线页面的策略选择器"""
    strategies = load_strategies()
    groups = load_groups()

    result_groups = []
    for g in groups:
        group_strategies = []
        for s in strategies:
            if s['id'] in g.get('strategy_ids', []):
                group_strategies.append({
                    'id': int(s['id']),
                    'name': str(s['name']),
                    'pair': str(s.get('pair', 'BTC-USDT') or ''),
                })
        result_groups.append({
            'id': int(g['id']),
            'name': str(g['name']),
            'strategies': group_strategies,
        })

    # 未分组的策略
    grouped_ids = set()
    for g in groups:
        grouped_ids.update(g.get('strategy_ids', []))
    ungrouped = []
    for s in strategies:
        if s['id'] not in grouped_ids:
            ungrouped.append({
                'id': int(s['id']),
                'name': str(s['name']),
                'pair': str(s.get('pair', 'BTC-USDT') or ''),
            })

    return jsonify({
        "success": True,
        "groups": result_groups,
        "ungrouped": ungrouped,
    })


# ---- 趋势段检测 API（机会宇宙） ----

@bp.route('/api/kline/trends')
def api_kline_trends():
    """趋势段检测 API — 基于 zigzag 算法识别历史趋势机会"""
    asset = request.args.get('asset', 'BTC-USDT')
    timeframe = request.args.get('timeframe', '4H')
    direction = request.args.get('direction', 'both')
    start_ts = request.args.get('startTs', type=int)
    end_ts = request.args.get('endTs', type=int)

    defaults = get_timeframe_defaults(timeframe)
    min_amp = request.args.get('min_amplitude', type=float) or defaults['min_amplitude']
    min_dur = request.args.get('min_duration', type=int) or defaults['min_duration']
    zz_win = request.args.get('zigzag_window', type=int) or defaults['zigzag_window']
    merge_th = request.args.get('merge_threshold', type=float) or defaults.get('merge_threshold', 60.0)

    candles = query_candles(asset, timeframe, start_ts=start_ts, end_ts=end_ts)
    if not candles:
        return jsonify({"success": True, "trends": [], "count": 0,
                        "params": {"min_amplitude": min_amp, "min_duration": min_dur,
                                   "zigzag_window": zz_win, "direction": direction,
                                   "merge_threshold": merge_th}})

    segments = detect_trends(candles, min_amplitude=min_amp, min_duration=min_dur,
                             direction=direction, zigzag_window=zz_win,
                             merge_threshold=merge_th)

    return jsonify({
        "success": True,
        "trends": segments,
        "count": len(segments),
        "params": {
            "asset": asset, "timeframe": timeframe,
            "min_amplitude": min_amp, "min_duration": min_dur,
            "zigzag_window": zz_win, "direction": direction,
            "merge_threshold": merge_th,
        },
    })


@bp.route('/api/kline/capture')
def api_kline_capture():
    """策略趋势捕捉率 API — 衡量策略对趋势机会的捕捉能力"""
    asset = request.args.get('asset', 'BTC-USDT')
    timeframe = request.args.get('timeframe', '4H')
    direction = request.args.get('direction', 'both')
    strategy_id = request.args.get('strategy_id', type=int)
    capturable_dir = request.args.get('capturable_direction', 'both')

    if not strategy_id:
        return jsonify({"success": False, "error": "缺少 strategy_id 参数"})

    strategy = get_strategy(strategy_id)
    if not strategy:
        return jsonify({"success": False, "error": f"策略 {strategy_id} 不存在"})

    # 趋势段检测参数
    defaults = get_timeframe_defaults(timeframe)
    min_amp = request.args.get('min_amplitude', type=float) or defaults['min_amplitude']
    min_dur = request.args.get('min_duration', type=int) or defaults['min_duration']
    zz_win = request.args.get('zigzag_window', type=int) or defaults['zigzag_window']
    merge_th = request.args.get('merge_threshold', type=float) or defaults.get('merge_threshold', 60.0)

    # 获取 K 线数据并检测趋势段
    candles = query_candles(asset, timeframe)
    if not candles:
        return jsonify({"success": True, "capture": _empty_capture(), "trends_count": 0})

    segments = detect_trends(candles, min_amplitude=min_amp, min_duration=min_dur,
                             direction=direction, zigzag_window=zz_win,
                             merge_threshold=merge_th)

    # 加载策略交易记录
    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    if not os.path.exists(filepath):
        return jsonify({"success": False, "error": "策略交易文件不存在"})

    decisions = cached_decisions(filepath)
    source_tz = get_data_tz(strategy.get('data_timezone', 'UTC+8'))

    result = calculate_capture(segments, decisions,
                               capturable_direction=capturable_dir,
                               source_tz=source_tz)

    # missed_segments 不返回给前端（太大），只返回 ts 列表
    missed_ts = [{'start_ts': s['start_ts'], 'end_ts': s['end_ts'],
                  'direction': s['direction'], 'amplitude': s['amplitude']}
                 for s in result.pop('missed_segments', [])]

    return jsonify({
        "success": True,
        "capture": result,
        "missed_segments": missed_ts,
        "strategy_name": strategy.get('name', ''),
        "trends_count": len(segments),
    })


def _empty_capture():
    return {"capture_rate": 0, "capture_depth": 0, "false_signal_ratio": 0,
            "total_segments": 0, "captured_segments": 0,
            "total_decisions": 0, "matched_decisions": 0, "unmatched_decisions": 0}


@bp.route('/api/kline/opportunity-stats')
def api_kline_opportunity_stats():
    """机会频率统计 API — 按年/季统计趋势段数量与特征"""
    asset = request.args.get('asset', 'BTC-USDT')
    timeframe = request.args.get('timeframe', '4H')
    direction = request.args.get('direction', 'both')

    defaults = get_timeframe_defaults(timeframe)
    min_amp = request.args.get('min_amplitude', type=float) or defaults['min_amplitude']
    min_dur = request.args.get('min_duration', type=int) or defaults['min_duration']
    zz_win = request.args.get('zigzag_window', type=int) or defaults['zigzag_window']
    merge_th = request.args.get('merge_threshold', type=float) or defaults.get('merge_threshold', 60.0)

    candles = query_candles(asset, timeframe)
    if not candles:
        return jsonify({"success": True, "by_year": {}, "summary": {}})

    segments = detect_trends(candles, min_amplitude=min_amp, min_duration=min_dur,
                             direction=direction, zigzag_window=zz_win,
                             merge_threshold=merge_th)

    # 按年分组
    by_year = {}
    total_amp = 0
    total_dur = 0
    for seg in segments:
        year = str(_dt.utcfromtimestamp(seg['start_ts'] / 1000).year)
        if year not in by_year:
            by_year[year] = {'up': 0, 'down': 0, 'total': 0, 'avg_amplitude': 0, 'avg_duration_days': 0, '_amp_sum': 0, '_dur_sum': 0}
        by_year[year][seg['direction']] += 1
        by_year[year]['total'] += 1
        by_year[year]['_amp_sum'] += seg['amplitude']
        by_year[year]['_dur_sum'] += seg['duration_days']
        total_amp += seg['amplitude']
        total_dur += seg['duration_days']

    # 计算年均值
    for y in by_year.values():
        if y['total'] > 0:
            y['avg_amplitude'] = round(y['_amp_sum'] / y['total'], 1)
            y['avg_duration_days'] = round(y['_dur_sum'] / y['total'], 1)
        del y['_amp_sum']
        del y['_dur_sum']

    n = len(segments)
    summary = {
        'total': n,
        'up': sum(1 for s in segments if s['direction'] == 'up'),
        'down': sum(1 for s in segments if s['direction'] == 'down'),
        'avg_amplitude': round(total_amp / n, 1) if n else 0,
        'avg_duration_days': round(total_dur / n, 1) if n else 0,
    }

    return jsonify({"success": True, "by_year": by_year, "summary": summary})


# ---- K线缓存管理 API ----

@bp.route('/api/kline/cache-stats')
def api_kline_cache_stats():
    """获取K线缓存统计信息"""
    stats = get_cache_stats()
    return jsonify({
        "success": True,
        "stats": stats,
        "configured_pairs": CACHE_PAIRS,
        "configured_timeframes": CACHE_TIMEFRAMES,
    })


@bp.route('/api/kline/sync', methods=['POST'])
def api_kline_sync():
    """启动K线数据同步（后台线程）"""
    ok, msg = start_sync()
    return jsonify({"success": ok, "message": msg})


@bp.route('/api/kline/sync-status')
def api_kline_sync_status():
    """查询同步进度"""
    return jsonify(get_sync_status())


# ---- 指标引擎 API ----

@bp.route('/api/indicators')
def api_indicators():
    """
    计算K线指标 API。
    参数:
      instId  — 交易对 (默认 BTC-USDT)
      bar     — 时间级别 (默认 1H)
      startTs — 起始时间戳 ms（可选）
      endTs   — 结束时间戳 ms（可选）
      count   — 无日期范围时取最新N根 (默认 1000)
      indicators — 要计算的指标 JSON, 如 {"ema":{"periods":[15,50,200]},"rsi":{}}
                   不传则计算所有内置指标（默认参数）
      mode    — backtest / live (默认 backtest)
    """
    inst_id = request.args.get('instId', 'BTC-USDT')
    bar = request.args.get('bar', '1H')
    count = int(request.args.get('count', '1000'))
    start_ts = request.args.get('startTs', type=int)
    end_ts = request.args.get('endTs', type=int)
    mode = request.args.get('mode', 'backtest')

    # 解析要计算的指标
    indicators_raw = request.args.get('indicators')
    indicators = None
    if indicators_raw:
        try:
            indicators = json.loads(indicators_raw)
        except (json.JSONDecodeError, TypeError):
            indicators = None  # 使用全部默认

    # 从缓存读取K线数据
    # 为确保指标有足够的前导数据（如 EMA200 需要200根），额外多取一些
    warmup_bars = 250  # 预热条数

    if start_ts and end_ts:
        candles = query_candles(inst_id, bar, start_ts=start_ts, end_ts=end_ts)
        # 再往前取 warmup_bars 根用于指标预热
        if candles:
            earliest_ts = candles[0]['ts']
        else:
            earliest_ts = start_ts
        warmup_candles = query_candles_before(inst_id, bar, earliest_ts, warmup_bars)
        all_candles = warmup_candles + candles
    else:
        # 无日期范围，取最新 count + warmup_bars 根
        all_candles = query_candles(inst_id, bar, limit=count + warmup_bars)

    if not all_candles:
        return jsonify({
            "success": False,
            "data": [],
            "error": "无K线数据，请先同步缓存",
        })

    # 计算指标
    enriched = compute_indicators(all_candles, indicators, mode=mode)

    # 裁剪掉预热部分，只返回请求范围的数据
    if start_ts and end_ts:
        enriched = [r for r in enriched if start_ts <= r['ts'] <= end_ts]
    elif len(enriched) > count:
        enriched = enriched[-count:]

    return jsonify({
        "success": True,
        "data": enriched,
        "inst_id": inst_id,
        "bar": bar,
        "count": len(enriched),
        "indicators": list((indicators or {k: v['default_params'] for k, v in BUILTIN_INDICATORS.items()}).keys()),
    })


@bp.route('/api/indicators/snapshot')
def api_indicators_snapshot():
    """
    指标快照 API（Phase 2 信号匹配用）。
    返回某一时刻的K线 + 指标值。

    参数:
      instId — 交易对
      bar    — 时间级别
      ts     — 目标时间戳 ms
      indicators — 同上
    """
    inst_id = request.args.get('instId', 'BTC-USDT')
    bar = request.args.get('bar', '1H')
    target_ts = request.args.get('ts', type=int)

    if not target_ts:
        return jsonify({"success": False, "error": "需要提供 ts 参数"})

    indicators_raw = request.args.get('indicators')
    indicators = None
    if indicators_raw:
        try:
            indicators = json.loads(indicators_raw)
        except (json.JSONDecodeError, TypeError):
            indicators = None

    # 取目标时刻之前 300 根 + 之后少量（确保目标在范围内）
    candles_before = query_candles_before(inst_id, bar, target_ts + 1, 300)
    # 再取目标时刻的那根
    candles_at = query_candles(inst_id, bar, start_ts=target_ts, end_ts=target_ts + 1)
    all_candles = candles_before + candles_at

    if not all_candles:
        return jsonify({"success": False, "error": "无K线数据"})

    snapshot = compute_snapshot(all_candles, target_ts, indicators)
    if not snapshot:
        return jsonify({"success": False, "error": f"未找到时间戳 {target_ts} 对应的K线"})

    return jsonify({
        "success": True,
        "data": snapshot,
        "inst_id": inst_id,
        "bar": bar,
        "ts": target_ts,
    })


@bp.route('/api/indicators/meta')
def api_indicators_meta():
    """返回所有内置指标的元信息，供前端渲染指标配置面板"""
    return jsonify({
        "success": True,
        "indicators": get_indicator_meta(),
    })
