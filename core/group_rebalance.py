"""组合调仓回测引擎 —— 聚合单策略已保存的调仓方案，计算组合表现

架构原则（2026-03-14 改造）：
- 不独立判断市场环境——组合引擎是纯资金聚合器
- 每策略独立完成 A/B/C/D 调仓分析 & 保存方案
- 组合回测只读取已保存方案的 adjustments，应用 PnL 缩放
- 无方案的策略 → position_pct = 100（不调仓）

用法:
    from core.group_rebalance import backtest_group_rebalance
"""

from core.regime_trade_analyzer import apply_rebalance_to_decisions


# ════════════════════════════════════════════════════════════════
# 组合调仓回测（纯读取已保存方案）
# ════════════════════════════════════════════════════════════════

def backtest_group_rebalance(strategies_info: list, decisions_map: dict,
                              total_capital: float, start_year: int,
                              end_year: int = None,
                              rb_plans: dict = None) -> dict:
    """
    组合调仓回测：聚合每策略已保存的调仓方案，计算组合表现。

    改造说明（2026-03-14）：
    - 移除 classify_market_history() 依赖
    - 移除 _match_decisions_to_daily_regimes() 依赖
    - 组合引擎不再独立判断市场环境
    - 纯资金聚合器：读取 rb_plans 中的 adjustments → PnL 缩放 → 组合对比

    流程：
    1. 每策略检查是否有已保存的调仓方案 (rb_plans)
    2. 有方案 → 使用方案中的 adjustments 进行 PnL 缩放
    3. 无方案 → 不调整（position_pct = 100）
    4. 合并为组合曲线，对比原始 vs 调仓后

    参数：
    - strategies_info: list of dict (含 name, id, initial_capital, leverage, strategy_type 等)
    - decisions_map: dict {strategy_id: [decisions]}
    - total_capital: 组合总资金
    - start_year: 回测起始年份
    - end_year: 截止年份（None = 到最后）
    - rb_plans: 可选，{strategy_id: rb_data_dict}，每策略已保存的调仓方案

    返回：回测对比结果 dict
    """
    from core.group_metrics import calculate_group_metrics

    per_strategy_results = []
    rebalanced_decisions_map = {}

    for s in strategies_info:
        sid = s['id']
        name = s.get('name', '')
        init_cap = s['initial_capital']
        strategy_type = s.get('strategy_type', 'mean_reversion')
        all_decisions = decisions_map.get(sid)

        if not all_decisions or init_cap <= 0:
            rebalanced_decisions_map[sid] = all_decisions or []
            per_strategy_results.append({
                'id': sid, 'name': name,
                'strategy_type': strategy_type,
                'matched_count': 0, 'total_count': 0,
                'original_pnl': 0, 'rebalanced_pnl': 0, 'diff': 0,
            })
            continue

        try:
            rb_data = rb_plans.get(sid) if rb_plans else None
            saved_adj = rb_data.get('adjustments', {}) if rb_data else {}

            if saved_adj:
                # 有已保存方案 → 使用 adjustments 进行 PnL 缩放
                rb_decisions = apply_rebalance_to_decisions(all_decisions, saved_adj)
                matched_count = sum(1 for a in saved_adj.values()
                                   if a.get('position_pct', 100) != 100)
            else:
                # 无方案 → 不调整
                rb_decisions = all_decisions
                matched_count = 0

            rebalanced_decisions_map[sid] = rb_decisions

            # 筛选时间范围计算 PnL
            def _pnl_in_range(decs):
                return sum(d.get('total_pnl_usdt', 0) for d in decs
                          if d.get('exit_time') and d['exit_time'].year >= start_year
                          and (not end_year or d['exit_time'].year <= end_year))

            orig_pnl = _pnl_in_range(all_decisions)
            rb_pnl = _pnl_in_range(rb_decisions)

            per_strategy_results.append({
                'id': sid, 'name': name,
                'strategy_type': strategy_type,
                'matched_count': matched_count,
                'total_count': len(all_decisions),
                'original_pnl': round(orig_pnl, 2),
                'rebalanced_pnl': round(rb_pnl, 2),
                'diff': round(rb_pnl - orig_pnl, 2),
                'rb_plan_id': rb_data.get('id', '') if rb_data else '',
                'rb_plan_name': (rb_data.get('custom_name') or rb_data.get('profile_label', '')) if rb_data else '',
                'rb_plan_mode': rb_data.get('mode', '') if rb_data else '',
            })

        except Exception:
            import traceback
            traceback.print_exc()
            rebalanced_decisions_map[sid] = all_decisions
            per_strategy_results.append({
                'id': sid, 'name': name,
                'strategy_type': strategy_type,
                'matched_count': 0, 'total_count': len(all_decisions),
                'original_pnl': 0, 'rebalanced_pnl': 0, 'diff': 0,
                'error': str(traceback.format_exc()),
            })

    # ============================== 组合级对比 ==============================
    orig_group, orig_per = calculate_group_metrics(
        strategies_info, start_year, decisions_map, total_capital, end_year=end_year
    )

    rb_group, rb_per = calculate_group_metrics(
        strategies_info, start_year, rebalanced_decisions_map, total_capital, end_year=end_year
    )

    comparison = _build_group_comparison(orig_group, rb_group)

    equity_curves = {
        'original': orig_group.get('combined_curve', []),
        'rebalanced': rb_group.get('combined_curve', []),
    }

    # BTC 日线价格（从 K 线缓存获取，用于权益曲线对照）
    btc_prices = []
    try:
        from core.kline_cache import query_candles
        import datetime
        bt_start = datetime.datetime(start_year, 1, 1)
        bt_end = datetime.datetime(end_year or 2099, 12, 31)
        bt_start_ts = int(bt_start.timestamp() * 1000)
        bt_end_ts = int(bt_end.timestamp() * 1000)
        candles = query_candles('BTC-USDT', '1D', bt_start_ts, bt_end_ts)
        if candles:
            for c in candles:
                ts = c.get('ts', 0)
                dt = datetime.datetime.fromtimestamp(ts / 1000)
                btc_prices.append({
                    'date': dt.strftime('%Y-%m-%d'),
                    'close': c.get('close', 0),
                })
    except Exception:
        pass  # BTC 数据非必需，缺失时前端不显示 BTC 折线

    return {
        'comparison': comparison,
        'equity_curves': equity_curves,
        'per_strategy': per_strategy_results,
        'original_metrics': {
            'total_pnl': orig_group.get('total_pnl', 0),
            'total_return_pct': orig_group.get('total_return_pct', 0),
            'max_drawdown_pct': orig_group.get('max_drawdown_pct', 0),
            'win_rate': orig_group.get('win_rate', 0),
            'profit_loss_ratio': orig_group.get('profit_loss_ratio', 0),
            'calmar_ratio': orig_group.get('calmar_ratio', 0),
        },
        'rebalanced_metrics': {
            'total_pnl': rb_group.get('total_pnl', 0),
            'total_return_pct': rb_group.get('total_return_pct', 0),
            'max_drawdown_pct': rb_group.get('max_drawdown_pct', 0),
            'win_rate': rb_group.get('win_rate', 0),
            'profit_loss_ratio': rb_group.get('profit_loss_ratio', 0),
            'calmar_ratio': rb_group.get('calmar_ratio', 0),
        },
        'btc_prices': btc_prices,
        'summary': {
            'strategy_count': len(strategies_info),
        },
    }


def _build_group_comparison(orig: dict, rebalanced: dict) -> dict:
    """构建组合级别的指标对比。"""
    keys = [
        'total_pnl', 'total_return_pct', 'max_drawdown_pct',
        'win_rate', 'profit_loss_ratio', 'calmar_ratio',
        'max_floating_loss_pct',
    ]
    result = {}
    for k in keys:
        o = orig.get(k, 0) or 0
        r = rebalanced.get(k, 0) or 0
        diff = r - o
        pct_change = (diff / abs(o) * 100) if o != 0 else 0
        result[k] = {
            'original': round(o, 2),
            'rebalanced': round(r, 2),
            'diff': round(diff, 2),
            'pct_change': round(pct_change, 2),
        }
    return result
