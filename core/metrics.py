"""核心指标计算引擎 —— 交易决策识别 + 全量指标计算"""

import re
import pandas as pd
import numpy as np
from datetime import datetime, timedelta


# ============================== 共享杠杆化计算核心 ==============================
#
# 以下两个函数是杠杆化收益率计算的 **唯一数据源**。
# metrics.py / group_metrics.py 的所有杠杆计算都必须通过它们，
# 确保"信号资金优先 → 累计计算退化"的口径在全系统一致。
#

def resolve_1x_capital(d, running_capital_1x):
    """
    确定每笔决策的 1x 资金基数。

    优先使用 TradingView 信号中携带的真实资金池（准确反映策略
    每笔交易时的实际资金），退化使用累计跟踪的 1x 资金线。

    返回：用于计算 r_1x 的资金基数（float）
    """
    signal_cap = d.get('capital_before')
    if signal_cap and signal_cap > 0:
        return signal_cap
    return running_capital_1x if running_capital_1x > 0 else 0


def advance_1x_capital(d, running_capital_1x):
    """
    更新 1x 资金线到下一笔决策。

    如果决策携带了信号的 capital_after，同步到该值；
    否则在当前值上累加 1x 盈亏。

    返回：下一笔决策的 running_capital_1x（float）
    """
    next_sig_cap = d.get('capital_after')
    if next_sig_cap is not None:
        return next_sig_cap
    return running_capital_1x + d['total_pnl_usdt']


# ============================== 交易决策识别 ==============================

def identify_decisions(df):
    """
    将交易清单按"交易决策"维度分组。
    规则：所有出场时间一致的交易，归为同一个交易决策。
    """
    if df.empty:
        return []

    entries = df[df['type'].isin(['多头进场', '空头进场'])].copy()
    exits = df[df['type'].isin(['多头出场', '空头出场'])].copy()

    if entries.empty or exits.empty:
        return []

    # 按出场时间分组
    exit_groups = exits.groupby('datetime')

    decisions = []
    decision_id = 0

    for exit_time, exit_group in sorted(exit_groups, key=lambda x: x[0]):
        decision_id += 1

        # 找到对应的入场行（通过 trade_id 关联）
        trade_ids = exit_group['trade_id'].tolist()
        entry_group = entries[entries['trade_id'].isin(trade_ids)]

        if entry_group.empty:
            continue

        # 基本时间信息
        entry_time = entry_group['datetime'].min()
        holding_duration = exit_time - entry_time

        # 金额计算
        total_entry_value = entry_group['value'].sum()
        total_pnl_usdt = exit_group['pnl_usdt'].sum()

        # 决策收益率 = 总盈亏 / 总入场价值
        pnl_pct = (total_pnl_usdt / total_entry_value * 100) if total_entry_value > 0 else 0.0

        # 最大浮盈（单笔最大即可）
        max_fav_pct = exit_group['fav_excursion_pct'].max() if 'fav_excursion_pct' in exit_group.columns else 0.0

        # 最大浮亏：保留 USDT 合计金额（负数），百分比在 calculate_metrics 中基于本金计算
        total_adv_usdt = exit_group['adv_excursion_usdt'].sum() if 'adv_excursion_usdt' in exit_group.columns else 0.0

        # 从信号中提取子策略名称（取首仓的策略名）
        first_entry_signal = entry_group.iloc[0].get('signal', '')
        sub_strategy = _extract_sub_strategy(first_entry_signal)

        # 出场原因（从出场信号提取）
        first_exit_signal = exit_group.iloc[0].get('signal', '')
        exit_reason = _extract_exit_reason(first_exit_signal)
        # 出场信号中的子策略名（用于联动筛选校验）
        exit_sub = _extract_sub_strategy_from_exit(first_exit_signal)
        # 如果入场信号无法提取子策略名，使用出场信号的
        if not sub_strategy and exit_sub:
            sub_strategy = exit_sub

        # 从首仓进场类型推断方向
        first_entry_type = entry_group.iloc[0]['type']
        direction = 'short' if '空头' in first_entry_type else 'long'

        # 资金池信息（从首仓进场信号提取）
        capital_before = _extract_capital(first_entry_signal)

        # 决策后资金池
        capital_after = capital_before + total_pnl_usdt if capital_before else None

        decision = {
            'decision_id': decision_id,
            'trade_ids': trade_ids,
            'direction': direction,
            'entry_time': entry_time,
            'exit_time': exit_time,
            'holding_duration': holding_duration,
            'num_trades': len(trade_ids),
            'entries': entry_group,
            'exits': exit_group,
            'total_entry_value': round(total_entry_value, 2),
            'total_pnl_usdt': round(total_pnl_usdt, 2),
            'pnl_pct': round(pnl_pct, 4),
            'max_fav_pct': round(max_fav_pct, 2) if pd.notna(max_fav_pct) else 0.0,
            'total_adv_usdt': round(float(total_adv_usdt), 2) if pd.notna(total_adv_usdt) else 0.0,
            'sub_strategy': sub_strategy,
            'exit_reason': exit_reason,
            'capital_before': round(capital_before, 2) if capital_before else None,
            'capital_after': round(capital_after, 2) if capital_after else None,
            'is_win': total_pnl_usdt > 0,
        }
        decisions.append(decision)

    # 修正资金池序列
    for i in range(len(decisions) - 1):
        next_capital = decisions[i + 1].get('capital_before')
        if next_capital is not None:
            decisions[i]['capital_after'] = round(next_capital, 2)

    return decisions


# ============================== 核心指标计算 ==============================

def calculate_metrics(decisions, initial_capital, leverage, initial_capital_1x=None):
    """
    根据交易决策列表计算全量指标。

    杠杆处理逻辑（核心）：
    交易清单为 1x 杠杆数据。本函数通过如下方式正确计算加杠杆后的复利收益：

    1. 维护两条资金线：
       - capital_1x  ：1x 下的资金演变（初始本金 + 累计 1x 盈亏）
       - capital_lev  ：杠杆化后的真实资金演变
    2. 对每笔决策：
       r_1x  = total_pnl_usdt / capital_1x      （1x 下本金收益率）
       r_lev = r_1x × leverage                   （杠杆化本金收益率）
       leveraged_pnl = capital_lev × r_lev        （杠杆化盈亏金额）

    参数：
    - initial_capital：杠杆化资金线的起始资金（用于计算最终指标）
    - initial_capital_1x：1x 资金线的起始资金（筛选场景下可能与 initial_capital 不同）
                          如果为 None，则默认等于 initial_capital

    这样保证：
    - 部分仓位的策略（如只用10%本金）也能正确处理
    - 复利效应在杠杆化资金线上正确累积
    - 分年/分区间筛选时，两条资金线各自有正确的起始值

    Returns: dict — 返回结构见函数末尾 return 语句（已分组注释）。
        关键字段：equity_curve, decision_details, total_return_pct, max_drawdown_pct,
        win_rate, profit_loss_ratio, sharpe_ratio, sortino_ratio, holding_analysis 等。

    副作用：会修改 decisions 列表中每个 dict，追加以下字段：
        leveraged_pnl, pnl_pct_capital, _cap_lev_before, max_adv_pct

    消费者（核心函数，几乎所有模块都直接或间接依赖）：
    - blueprints/strategy.py       → 策略详情页全量指标
    - blueprints/group.py          → 组合指标计算入口
    - blueprints/rebalance.py      → 调仓回测对比
    - blueprints/market.py         → 回归分析数据准备
    - core/group_metrics.py        → 组合级聚合
    - core/regime_trade_analyzer.py → 场景分析预处理
    - core/regression_engine.py    → Block 0 数据准备
    - core/strategy_profile.py     → 策略画像生成
    """
    if not decisions:
        return _empty_metrics()

    if initial_capital_1x is None:
        initial_capital_1x = initial_capital

    n = len(decisions)

    # ---- 决策维度指标 ----
    avg_holding = np.mean([d['holding_duration'].total_seconds() for d in decisions])
    avg_holding_hours = avg_holding / 3600

    # ---- 遍历决策，计算杠杆化的收益和浮亏 ----
    # 维护两条资金线
    capital_1x = initial_capital_1x    # 1x 下的资金线（跟踪 TV 原始资金变化）
    capital_lev = initial_capital       # 杠杆化后的真实资金线
    capital_pnl_pct_list = []       # 每笔决策的本金收益率（已含杠杆）
    floating_loss_details = []
    max_floating_loss_pct = 0.0
    leveraged_pnl_total = 0.0

    for d in decisions:
        cap_lev_before = capital_lev
        d['_cap_lev_before'] = cap_lev_before

        # ① 确定 1x 资金基数（通过共享核心，信号资金优先）
        cap_1x_base = resolve_1x_capital(d, capital_1x)

        # ② 1x 本金收益率
        r_1x = d['total_pnl_usdt'] / cap_1x_base if cap_1x_base > 0 else 0.0

        # ③ 杠杆化本金收益率 & 盈亏
        r_lev = r_1x * leverage
        leveraged_pnl = cap_lev_before * r_lev
        leveraged_pnl_pct = r_lev * 100

        d['leveraged_pnl'] = round(leveraged_pnl, 2)
        d['pnl_pct_capital'] = round(float(leveraged_pnl_pct), 4)
        capital_pnl_pct_list.append(leveraged_pnl_pct)
        leveraged_pnl_total += leveraged_pnl

        # ④ 浮亏（杠杆化）
        adv_usdt_1x = d['total_adv_usdt']                   # 1x 浮亏 USDT（≤0）
        if cap_1x_base > 0:
            adv_r_1x = adv_usdt_1x / cap_1x_base            # 1x 浮亏率
        else:
            adv_r_1x = 0.0
        adv_r_lev = adv_r_1x * leverage                      # 杠杆化浮亏率
        leveraged_adv_pct = adv_r_lev * 100                   # 百分比
        leveraged_adv_usdt = cap_lev_before * adv_r_lev       # 杠杆化浮亏金额

        d['max_adv_pct'] = round(float(leveraged_adv_pct), 2)

        if leveraged_adv_pct < max_floating_loss_pct:
            max_floating_loss_pct = leveraged_adv_pct

        floating_loss_details.append({
            'decision_id': d['decision_id'],
            'sub_strategy': d['sub_strategy'],
            'entry_time': d['entry_time'].strftime('%Y-%m-%d %H:%M') if hasattr(d['entry_time'], 'strftime') else str(d['entry_time']),
            'exit_time': d['exit_time'].strftime('%Y-%m-%d %H:%M') if hasattr(d['exit_time'], 'strftime') else str(d['exit_time']),
            'max_adv_pct': float(round(leveraged_adv_pct, 2)),
            'total_adv_usdt': float(round(leveraged_adv_usdt, 2)),
            'capital_before': float(round(cap_lev_before, 2)),
            'pnl_pct': float(round(leveraged_pnl_pct, 4)),
            'is_win': bool(leveraged_pnl > 0),
        })

        # ⑤ 更新两条资金线（通过共享核心）
        capital_1x = advance_1x_capital(d, capital_1x)
        capital_lev += leveraged_pnl
        # 安全下限：杠杆资金线不低于 0（已爆仓则不再复利）
        if capital_lev < 0:
            capital_lev = 0

    total_pnl = leveraged_pnl_total

    # ---- 胜率（基于杠杆化结果，方向与1x一致）----
    wins = sum(1 for p in capital_pnl_pct_list if p > 0)
    losses = n - wins
    win_rate = wins / n if n > 0 else 0.0

    # ---- 盈亏比（基于本金收益率）----
    win_pcts = [p for p in capital_pnl_pct_list if p > 0]
    loss_pcts = [p for p in capital_pnl_pct_list if p <= 0]
    avg_win_pct = np.mean(win_pcts) if win_pcts else 0.0
    avg_loss_pct = abs(np.mean(loss_pcts)) if loss_pcts else 0.0
    profit_loss_ratio = avg_win_pct / avg_loss_pct if avg_loss_pct > 0 else float('inf')

    # ---- 期望值（每笔交易的期望收益率）----
    expected_value = win_rate * avg_win_pct - (1 - win_rate) * avg_loss_pct

    # ---- 最大单笔盈亏（基于本金收益率）+ 对应决策编号 ----
    max_single_profit_pct = max(capital_pnl_pct_list) if capital_pnl_pct_list else 0.0
    max_single_loss_pct = min(capital_pnl_pct_list) if capital_pnl_pct_list else 0.0
    max_profit_idx = capital_pnl_pct_list.index(max_single_profit_pct) if capital_pnl_pct_list else -1
    max_loss_idx = capital_pnl_pct_list.index(max_single_loss_pct) if capital_pnl_pct_list else -1
    max_single_profit_decision_id = int(decisions[max_profit_idx]['decision_id']) if max_profit_idx >= 0 else 0
    max_single_loss_decision_id = int(decisions[max_loss_idx]['decision_id']) if max_loss_idx >= 0 else 0

    # ---- 资金曲线（使用杠杆化盈亏）----
    equity_curve = _build_equity_curve(decisions, initial_capital)

    # ---- 最大回撤 ----
    max_drawdown, max_drawdown_pct, drawdown_start, drawdown_end, drawdown_duration = \
        _calculate_max_drawdown(equity_curve)

    # ---- 最长回撤修复时间（恢复到资金高点） ----
    max_recovery_days, recovery_start, recovery_end = _calculate_max_recovery_time(equity_curve)

    # ---- 最长回撤修复时间（恢复到初始本金） ----
    recovery_initial_days, recovery_initial_start, recovery_initial_end = \
        _calculate_recovery_to_initial(equity_curve, initial_capital)

    # ---- Calmar Ratio（年化收益 / 最大浮亏） ----
    if len(decisions) >= 2:
        total_days = (decisions[-1]['exit_time'] - decisions[0]['entry_time']).days
        abs_max_fl = abs(max_floating_loss_pct)  # max_floating_loss_pct 是负值
        if total_days > 0 and abs_max_fl > 0:
            total_return_pct = (equity_curve[-1]['equity'] - initial_capital) / initial_capital
            annualized_return = total_return_pct * (365 / total_days)
            calmar_ratio = annualized_return / (abs_max_fl / 100)
        else:
            calmar_ratio = 0.0
    else:
        calmar_ratio = 0.0
        total_days = 0

    # ---- Sharpe / Sortino ----
    sharpe_ratio, sortino_ratio = _calculate_sharpe_sortino(equity_curve)

    # ---- 连续盈亏 ----
    win_list = [p > 0 for p in capital_pnl_pct_list]
    max_consecutive_wins, max_consecutive_losses = _calculate_streaks(win_list)

    # ---- 空仓时间占比 ----
    flat_ratio, flat_periods = _calculate_flat_ratio(decisions)

    # ---- 周期收益率（使用杠杆化盈亏）----
    monthly_returns = _calculate_periodic_returns(decisions, initial_capital, 'M')
    quarterly_returns = _calculate_periodic_returns(decisions, initial_capital, 'Q')
    yearly_returns = _calculate_periodic_returns(decisions, initial_capital, 'Y')

    return {
        # 概览
        'total_decisions': int(n),
        'total_wins': int(wins),
        'total_losses': int(losses),
        'win_rate': float(round(win_rate * 100, 2)),
        'profit_loss_ratio': float(round(profit_loss_ratio, 2)),
        'expected_value': float(round(expected_value, 4)),
        'total_pnl': float(round(total_pnl, 2)),
        'total_return_pct': float(round((equity_curve[-1]['equity'] - initial_capital) / initial_capital * 100, 2)) if equity_curve else 0.0,
        'leverage': float(leverage),

        # 决策维度（按收益率）
        'avg_win_pct': float(round(avg_win_pct, 4)),
        'avg_loss_pct': float(round(avg_loss_pct, 4)),
        'avg_holding_hours': float(round(avg_holding_hours, 1)),
        'max_single_profit_pct': float(round(max_single_profit_pct, 4)),
        'max_single_loss_pct': float(round(max_single_loss_pct, 4)),
        'max_single_profit_decision_id': max_single_profit_decision_id,
        'max_single_loss_decision_id': max_single_loss_decision_id,

        # 浮亏分析
        'max_floating_loss_pct': float(round(max_floating_loss_pct, 2)),
        'floating_loss_details': floating_loss_details,

        # 资金曲线
        'equity_curve': equity_curve,
        'initial_capital': float(initial_capital),

        # 回撤
        'max_drawdown': float(round(max_drawdown, 2)),
        'max_drawdown_pct': float(round(max_drawdown_pct, 2)),
        'drawdown_start': drawdown_start,
        'drawdown_end': drawdown_end,
        'drawdown_duration_days': int(drawdown_duration),
        'calmar_ratio': float(round(calmar_ratio, 2)),
        'sharpe_ratio': float(sharpe_ratio),
        'sortino_ratio': float(sortino_ratio),

        # 最长回撤修复（恢复到资金高点）
        'max_recovery_days': int(max_recovery_days),
        'recovery_start': recovery_start,
        'recovery_end': recovery_end,

        # 最长回撤修复（恢复到初始本金）
        'recovery_initial_days': int(recovery_initial_days),
        'recovery_initial_start': recovery_initial_start,
        'recovery_initial_end': recovery_initial_end,

        # 连续性
        'max_consecutive_wins': int(max_consecutive_wins),
        'max_consecutive_losses': int(max_consecutive_losses),

        # 效率
        'flat_ratio': float(round(flat_ratio * 100, 2)),
        'total_days': int(total_days),

        # 周期收益
        'monthly_returns': monthly_returns,
        'quarterly_returns': quarterly_returns,
        'yearly_returns': yearly_returns,

        # 决策明细
        'decision_details': _build_decision_details(decisions),

        # 子策略 → 出场原因映射（用于联动筛选）
        'sub_exit_map': _build_sub_exit_map(decisions),

        # 持仓分析
        'holding_analysis': _build_holding_analysis(decisions),
    }


# ============================== 内部工具函数 ==============================

def _extract_sub_strategy(signal_str):
    """
    从进场信号提取子策略名。

    新版信号格式：
      入场: "子策略名#资金"  → # 前为子策略名 (可能含后缀如 _0.9, _补仓1)
      补仓: "子策略名_补仓N" 或 "【子策略名】补仓N"

    提取规则：
      1. 有 # 时，取 # 前的部分
      2. 从中提取基础子策略名（去掉 _数字后缀、_补仓N 后缀）
      3. 处理 【xxx】补仓N 格式
    """
    if pd.isna(signal_str):
        return ''
    s = str(signal_str).strip()

    # 处理 【xxx】补仓N 格式 → 提取 xxx
    m_bracket = re.match(r'【(.+?)】', s)
    if m_bracket:
        return m_bracket.group(1)

    # 取 # 前的部分
    hash_idx = s.find('#')
    prefix = s[:hash_idx] if hash_idx > 0 else s

    # 去掉补仓后缀: 策略1_补仓1 → 策略1
    prefix = re.sub(r'_补仓\d+$', '', prefix)

    # 对于"策略N_参数"格式（如 策略1_0.9, 策略1_0.948）→ 提取 策略N
    m = re.match(r'(策略\d+)(?:_[\d.]+)?$', prefix)
    if m:
        return m.group(1)

    # 兜底：返回去掉尾部下划线的 prefix
    return prefix.rstrip('_').strip() if prefix.strip() else ''


def _extract_exit_reason(signal_str):
    """
    从出场信号提取平仓原因（出场逻辑）。

    新版信号格式: "子策略名_平仓_出场原因@浮亏%"
      例: "策略1_平仓_ATR@0.00%", "抄底_平仓_强势突破@0.02%"

    规则：
    - 有 "平仓_" 时，取 "平仓_" 和 "@" 之间的内容
    - 兼容无 "平仓_" 的情况：取 "@" 前最后一个 "_" 之后的内容
    """
    if pd.isna(signal_str):
        return ''
    s = str(signal_str).strip()
    # 模式1: "平仓_xxx@" → xxx
    m = re.search(r'平仓_([^@]+?)@', s)
    if m:
        return m.group(1).strip()
    # 模式2: "平-策略N-xxx@" 或 "平-策略N-xxx*"
    m = re.search(r'平-策略\d+-(.+?)[\*@#]', s)
    if m:
        return m.group(1).strip()
    # 模式3: 没有"平仓_"但有"@"，取 @ 前最后一段有意义文字
    if '@' in s:
        before_at = s.split('@')[0]
        # 取最后一个 _ 之后的部分
        parts = before_at.rsplit('_', 1)
        return parts[-1].strip() if parts[-1].strip() else before_at.strip()
    # 兜底
    return s[:30] if len(s) > 30 else s


def _extract_sub_strategy_from_exit(signal_str):
    """
    从出场信号提取子策略名。

    新版信号格式: "子策略名_平仓_出场原因@浮亏%"
      例: "策略1_平仓_ATR@0.00%" → "策略1"
          "抄底_平仓_强势突破@0.02%" → "抄底"
          "突破_平仓_回踩次数达到上限@0.26%" → "突破"

    规则: 取第一个 "_平仓_" 或第一个 "_" 之前的部分
    """
    if pd.isna(signal_str):
        return ''
    s = str(signal_str).strip()
    # 优先匹配 "xxx_平仓_" 模式
    m = re.match(r'^(.+?)_平仓_', s)
    if m:
        return m.group(1).strip()
    # 旧格式兜底: "平仓_xxx@" → 无子策略信息
    if s.startswith('平仓_'):
        return ''
    # 其他格式: 取第一个 _ 前
    idx = s.find('_')
    if idx > 0:
        return s[:idx].strip()
    return ''


def _extract_capital(signal_str):
    """从进场信号提取资金池"""
    if pd.isna(signal_str):
        return None
    m = re.search(r'#([\d.]+)', str(signal_str))
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _build_equity_curve(decisions, initial_capital):
    """
    构建资金曲线时间序列。每个决策结束后记录一个数据点。
    使用 calculate_metrics 中预先计算的 leveraged_pnl（已含杠杆的盈亏）。
    """
    curve = [{'time': None, 'equity': initial_capital, 'label': '初始'}]

    equity = initial_capital
    for d in decisions:
        # 使用杠杆化盈亏（由 calculate_metrics 预先计算）
        pnl = d.get('leveraged_pnl', d['total_pnl_usdt'])
        equity += pnl
        # 安全下限：资金线不低于 0，与 capital_lev 钳位保持一致
        if equity < 0:
            equity = 0
        curve.append({
            'time': d['exit_time'].strftime('%Y-%m-%d %H:%M') if hasattr(d['exit_time'], 'strftime') else str(d['exit_time']),
            'equity': round(equity, 2),
            'label': f"决策{d['decision_id']}",
        })

    return curve


def _calculate_max_drawdown(equity_curve):
    """
    计算最大回撤（按百分比找最大）。
    返回：(最大回撤金额, 最大回撤百分比, 起始时间, 结束时间, 持续天数)
    """
    if len(equity_curve) < 2:
        return 0.0, 0.0, None, None, 0

    equities = [p['equity'] for p in equity_curve]
    times = [p['time'] for p in equity_curve]

    peak = equities[0]
    peak_idx = 0
    max_dd_pct = 0.0
    max_dd_pct_amount = 0.0
    dd_pct_start = None
    dd_pct_end = None

    for i in range(1, len(equities)):
        if equities[i] > peak:
            peak = equities[i]
            peak_idx = i

        dd = peak - equities[i]
        dd_pct = dd / peak * 100 if peak > 0 else 0

        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
            max_dd_pct_amount = dd
            dd_pct_start = times[peak_idx]
            dd_pct_end = times[i]

    dd_duration = 0
    if dd_pct_start and dd_pct_end:
        try:

            t1 = datetime.strptime(dd_pct_start, '%Y-%m-%d %H:%M') if isinstance(dd_pct_start, str) else dd_pct_start
            t2 = datetime.strptime(dd_pct_end, '%Y-%m-%d %H:%M') if isinstance(dd_pct_end, str) else dd_pct_end
            dd_duration = (t2 - t1).days
        except Exception:
            dd_duration = 0

    return max_dd_pct_amount, max_dd_pct, dd_pct_start, dd_pct_end, dd_duration


def _calculate_max_recovery_time(equity_curve):
    """
    计算最长回撤修复时间。
    从资金离开峰值到重新创新高之间的最长时间（天）。
    如果截止到数据结束仍未修复，也统计在内。

    注意：此指标衡量的是资金曲线从高点到恢复到该高点所经过的最长时间，
    而非某单笔亏损的恢复时间。
    """
    if len(equity_curve) < 2:
        return 0, None, None

    equities = [p['equity'] for p in equity_curve]
    times = [p['time'] for p in equity_curve]

    # 修正：初始点时间可能为 None，用第一笔决策的时间替代
    if times[0] is None and len(times) > 1:
        times = list(times)  # 确保是新列表
        times[0] = times[1]

    max_recovery = 0
    rec_start = None
    rec_end = None

    peak = equities[0]
    peak_time = times[0]
    in_drawdown = False
    dd_start_time = None

    for i in range(1, len(equities)):
        if equities[i] >= peak:
            # 创新高或恢复到峰值
            if in_drawdown and dd_start_time is not None:
                # 回撤修复完成
                recovery_days = _time_diff_days(dd_start_time, times[i])
                if recovery_days > max_recovery:
                    max_recovery = recovery_days
                    rec_start = dd_start_time
                    rec_end = times[i]
            peak = equities[i]
            peak_time = times[i]
            in_drawdown = False
            dd_start_time = None
        else:
            if not in_drawdown:
                in_drawdown = True
                dd_start_time = peak_time

    # 如果数据结束时仍在回撤中（未修复）
    if in_drawdown and dd_start_time is not None:
        recovery_days = _time_diff_days(dd_start_time, times[-1])
        if recovery_days > max_recovery:
            max_recovery = recovery_days
            rec_start = dd_start_time
            rec_end = times[-1] + '（未修复）' if isinstance(times[-1], str) else str(times[-1]) + '（未修复）'

    return max_recovery, rec_start, rec_end


def _calculate_recovery_to_initial(equity_curve, initial_capital):
    """
    计算最长"回到初始本金"的修复时间。
    当资金跌破初始本金后，到重新回到初始本金为止的最长时间（天）。
    如果截止到数据结束仍未回到初始本金，也统计在内。
    """
    if len(equity_curve) < 2:
        return 0, None, None

    equities = [p['equity'] for p in equity_curve]
    times = [p['time'] for p in equity_curve]

    if times[0] is None and len(times) > 1:
        times = list(times)
        times[0] = times[1]

    max_recovery = 0
    rec_start = None
    rec_end = None

    below = False
    below_start_time = None

    for i in range(len(equities)):
        if equities[i] < initial_capital:
            if not below:
                below = True
                # 回溯找到最后一次 >= initial_capital 的时间点
                below_start_time = times[i]
                # 向前找最后一个 >= initial_capital 的时间
                for j in range(i - 1, -1, -1):
                    if equities[j] >= initial_capital:
                        below_start_time = times[j]
                        break
        else:
            if below and below_start_time is not None:
                recovery_days = _time_diff_days(below_start_time, times[i])
                if recovery_days > max_recovery:
                    max_recovery = recovery_days
                    rec_start = below_start_time
                    rec_end = times[i]
            below = False
            below_start_time = None

    # 如果数据结束时仍低于初始本金
    if below and below_start_time is not None:
        recovery_days = _time_diff_days(below_start_time, times[-1])
        if recovery_days > max_recovery:
            max_recovery = recovery_days
            rec_start = below_start_time
            rec_end = times[-1] + '（未修复）' if isinstance(times[-1], str) else str(times[-1]) + '（未修复）'

    return max_recovery, rec_start, rec_end


def _time_diff_days(t1, t2):
    """计算两个时间点之间的天数差"""

    try:
        if isinstance(t1, str):
            t1 = datetime.strptime(t1, '%Y-%m-%d %H:%M')
        if isinstance(t2, str):
            # 去掉可能的后缀
            t2_clean = t2.split('（')[0] if '（' in t2 else t2
            t2 = datetime.strptime(t2_clean, '%Y-%m-%d %H:%M')
        return (t2 - t1).days
    except Exception:
        return 0


def forward_fill_daily(curve_points):
    """
    共享工具：将离散时间点序列前向填充为日频序列。

    输入：[(datetime, equity), ...] 已按时间排序
    返回：[(date, equity), ...] 每日一条

    被 metrics.py / group_metrics.py 的 Sharpe/Sortino、回撤修复、同步回撤共享。
    """
    if len(curve_points) < 2:
        return []

    start_date = curve_points[0][0].date()
    end_date = curve_points[-1][0].date()
    if start_date >= end_date:
        return []

    daily = []
    pt_idx = 0
    current_equity = curve_points[0][1]
    current_date = start_date

    while current_date <= end_date:
        while pt_idx < len(curve_points) and curve_points[pt_idx][0].date() <= current_date:
            current_equity = curve_points[pt_idx][1]
            pt_idx += 1
        daily.append((current_date, current_equity))
        current_date += timedelta(days=1)

    return daily


def _calculate_streaks(win_list):
    """计算最大连续盈利/亏损次数"""
    if not win_list:
        return 0, 0

    max_wins = 0
    max_losses = 0
    cur_wins = 0
    cur_losses = 0

    for w in win_list:
        if w:
            cur_wins += 1
            cur_losses = 0
            max_wins = max(max_wins, cur_wins)
        else:
            cur_losses += 1
            cur_wins = 0
            max_losses = max(max_losses, cur_losses)

    return max_wins, max_losses


def _calculate_flat_ratio(decisions):
    """计算空仓时间占比。"""
    if len(decisions) < 2:
        return 0.0, []

    total_start = decisions[0]['entry_time']
    total_end = decisions[-1]['exit_time']
    total_duration = (total_end - total_start).total_seconds()

    if total_duration <= 0:
        return 0.0, []

    flat_seconds = 0
    flat_periods = []
    for i in range(len(decisions) - 1):
        gap_start = decisions[i]['exit_time']
        gap_end = decisions[i + 1]['entry_time']
        gap = (gap_end - gap_start).total_seconds()
        if gap > 0:
            flat_seconds += gap
            flat_periods.append({
                'start': gap_start.strftime('%Y-%m-%d %H:%M') if hasattr(gap_start, 'strftime') else str(gap_start),
                'end': gap_end.strftime('%Y-%m-%d %H:%M') if hasattr(gap_end, 'strftime') else str(gap_end),
                'hours': round(gap / 3600, 1),
            })

    flat_ratio = flat_seconds / total_duration
    return flat_ratio, flat_periods


def _calculate_periodic_returns(decisions, initial_capital, period='M'):
    """
    计算周期收益率。
    使用 calculate_metrics 中预先计算的 leveraged_pnl（已含杠杆的盈亏）。
    """
    if not decisions:
        return []

    records = []
    for d in decisions:
        # 使用杠杆化盈亏
        pnl = d.get('leveraged_pnl', d['total_pnl_usdt'])
        records.append({'time': d['exit_time'], 'pnl': pnl})

    df = pd.DataFrame(records)
    df['time'] = pd.to_datetime(df['time'])
    df.set_index('time', inplace=True)

    if period == 'M':
        grouped = df.resample('ME')
        fmt = '%Y-%m'
    elif period == 'Q':
        grouped = df.resample('QE')
        fmt = '%Y-Q'
    else:
        grouped = df.resample('YE')
        fmt = '%Y'

    results = []
    running_capital = initial_capital

    for period_end, group in grouped:
        if group.empty:
            continue
        period_pnl = group['pnl'].sum()
        period_return = period_pnl / running_capital * 100 if running_capital > 0 else 0
        trade_count = len(group)
        running_capital += period_pnl

        if fmt == '%Y-Q':
            label = f"{period_end.year}-Q{period_end.quarter}"
        else:
            label = period_end.strftime(fmt)

        results.append({
            'period': label,
            'pnl': round(period_pnl, 2),
            'return_pct': round(period_return, 2),
            'trade_count': trade_count,
            'capital_end': round(running_capital, 2),
        })

    return results


def _build_decision_details(decisions):
    """
    构建决策明细列表。
    使用杠杆化的盈亏数据（由 calculate_metrics 预先计算）。
    """
    details = []
    for d in decisions:
        leveraged_pnl = d.get('leveraged_pnl', d['total_pnl_usdt'])
        details.append({
            'decision_id': int(d['decision_id']),
            'sub_strategy': str(d['sub_strategy']),
            'entry_time': d['entry_time'].strftime('%Y-%m-%d %H:%M') if hasattr(d['entry_time'], 'strftime') else str(d['entry_time']),
            'exit_time': d['exit_time'].strftime('%Y-%m-%d %H:%M') if hasattr(d['exit_time'], 'strftime') else str(d['exit_time']),
            'holding_hours': float(round(d['holding_duration'].total_seconds() / 3600, 1)),
            'num_trades': int(d['num_trades']),
            'total_entry_value': float(d['total_entry_value']),
            'capital_before': float(d.get('_cap_lev_before') or d.get('capital_before') or 0.0),  # 决策前杠杆资金线
            'total_pnl_usdt': float(leveraged_pnl),               # 杠杆化盈亏
            'pnl_pct': float(d.get('pnl_pct_capital', d['pnl_pct'])),  # 本金收益率（含杠杆）
            'max_fav_pct': float(d['max_fav_pct']),
            'max_adv_pct': float(d.get('max_adv_pct', 0.0)),      # 杠杆化浮亏率
            'total_adv_usdt': float(d.get('total_adv_usdt', 0.0)),
            'exit_reason': str(d['exit_reason']),
            'is_win': bool(leveraged_pnl > 0),
            '_position_pct': d.get('_position_pct', 100),
            '_scenario': d.get('_scenario', ''),
        })

    for i, det in enumerate(details):
        if i == 0:
            det['idle_hours_before'] = 0.0
        else:
            prev_exit = decisions[i - 1]['exit_time']
            cur_entry = decisions[i]['entry_time']
            gap = (cur_entry - prev_exit).total_seconds()
            det['idle_hours_before'] = float(round(max(gap, 0) / 3600, 1))

    return details


def _build_holding_analysis(decisions):
    """持仓分析：盈利/亏损单持仓时间、Top20、月/年度统计"""
    if not decisions:
        return {}

    from collections import defaultdict

    def _fmt_time(t):
        return t.strftime('%Y-%m-%d %H:%M') if hasattr(t, 'strftime') else str(t)

    win_hours = []
    loss_hours = []
    all_entries = []

    for d in decisions:
        h = d['holding_duration'].total_seconds() / 3600
        pnl = d.get('leveraged_pnl', d['total_pnl_usdt'])
        entry = {
            'id': d['decision_id'],
            'entry': _fmt_time(d['entry_time']),
            'exit': _fmt_time(d['exit_time']),
            'hours': round(h, 1),
            'pnl': round(float(pnl), 2),
            'is_win': pnl > 0,
        }
        all_entries.append(entry)
        if pnl > 0:
            win_hours.append(h)
        else:
            loss_hours.append(h)

    avg_win_h = round(np.mean(win_hours), 1) if win_hours else 0.0
    avg_loss_h = round(np.mean(loss_hours), 1) if loss_hours else 0.0

    longest_20 = sorted(all_entries, key=lambda x: -x['hours'])[:20]

    gaps = []
    for i in range(1, len(decisions)):
        prev_exit = decisions[i - 1]['exit_time']
        cur_entry = decisions[i]['entry_time']
        gap_h = (cur_entry - prev_exit).total_seconds() / 3600
        gaps.append({
            'id': decisions[i]['decision_id'],
            'entry': _fmt_time(cur_entry),
            'prev_exit': _fmt_time(prev_exit),
            'idle_hours': round(max(gap_h, 0), 1),
        })
    longest_idle_20 = sorted(gaps, key=lambda x: -x['idle_hours'])[:20]
    avg_idle_h = round(np.mean([g['idle_hours'] for g in gaps]), 1) if gaps else 0.0
    max_idle_h = longest_idle_20[0]['idle_hours'] if longest_idle_20 else 0.0

    monthly = defaultdict(lambda: {'hold_sec': 0.0, 'idle_sec': 0.0, 'count': 0, 'idle_count': 0})
    yearly = defaultdict(lambda: {'hold_sec': 0.0, 'idle_sec': 0.0, 'count': 0, 'idle_count': 0})

    for d in decisions:
        h_sec = d['holding_duration'].total_seconds()
        ym = d['entry_time'].strftime('%Y-%m') if hasattr(d['entry_time'], 'strftime') else str(d['entry_time'])[:7]
        yr = ym[:4]
        monthly[ym]['hold_sec'] += h_sec
        monthly[ym]['count'] += 1
        yearly[yr]['hold_sec'] += h_sec
        yearly[yr]['count'] += 1

    for i in range(1, len(decisions)):
        prev_exit = decisions[i - 1]['exit_time']
        cur_entry = decisions[i]['entry_time']
        gap_sec = max((cur_entry - prev_exit).total_seconds(), 0)
        ym = cur_entry.strftime('%Y-%m') if hasattr(cur_entry, 'strftime') else str(cur_entry)[:7]
        yr = ym[:4]
        monthly[ym]['idle_sec'] += gap_sec
        monthly[ym]['idle_count'] += 1
        yearly[yr]['idle_sec'] += gap_sec
        yearly[yr]['idle_count'] += 1

    def _period_stats(data):
        result = []
        for key in sorted(data.keys()):
            v = data[key]
            total = v['hold_sec'] + v['idle_sec']
            hold_pct = round(v['hold_sec'] / total * 100, 1) if total > 0 else 0
            avg_idle = round(v['idle_sec'] / v['idle_count'] / 3600, 1) if v['idle_count'] > 0 else 0.0
            result.append({
                'period': key,
                'count': v['count'],
                'hold_hours': round(v['hold_sec'] / 3600, 1),
                'idle_hours': round(v['idle_sec'] / 3600, 1),
                'avg_idle_hours': avg_idle,
                'hold_pct': hold_pct,
            })
        return result

    return {
        'avg_win_hours': avg_win_h,
        'avg_loss_hours': avg_loss_h,
        'avg_idle_hours': avg_idle_h,
        'max_idle_hours': max_idle_h,
        'longest_holding_20': longest_20,
        'longest_idle_20': longest_idle_20,
        'monthly': _period_stats(monthly),
        'yearly': _period_stats(yearly),
    }


def _build_sub_exit_map(decisions):
    """
    构建子策略 → 出场原因列表的映射。
    用于前端联动筛选：选择子策略后，出场原因下拉只显示对应选项。
    """
    mapping = {}
    for d in decisions:
        sub = str(d.get('sub_strategy', ''))
        reason = str(d.get('exit_reason', ''))
        if sub and reason:
            if sub not in mapping:
                mapping[sub] = set()
            mapping[sub].add(reason)
    # 转为有序列表
    return {k: sorted(list(v)) for k, v in sorted(mapping.items())}


def build_sub_strategy_comparison(decisions, initial_capital, leverage):
    """
    构建子策略对比数据，用于前端可视化。

    返回 dict:
        overview: [{sub, decisions, pct_of_total, total_pnl, pnl_contribution,
                    win_rate, plr, expected_value, avg_holding_h, avg_supplements,
                    max_drawdown_pct, max_floating_loss_pct,
                    max_consecutive_wins, max_consecutive_losses}]
        exit_analysis: [{sub, exit_reason, count, win_rate, avg_return_pct,
                         plr, avg_holding_h, total_pnl}]
    """
    if not decisions:
        return {'overview': [], 'exit_analysis': []}

    # 总决策数和总盈亏
    total_n = len(decisions)
    total_pnl = sum(d.get('leveraged_pnl', d['total_pnl_usdt']) for d in decisions)

    # 按子策略分组
    sub_map = {}
    for d in decisions:
        sub = d.get('sub_strategy', '') or '未分类'
        sub_map.setdefault(sub, []).append(d)

    overview = []
    exit_analysis = []

    for sub_name in sorted(sub_map.keys()):
        sub_decs = sub_map[sub_name]
        n = len(sub_decs)

        # 盈亏
        pnls = [d.get('leveraged_pnl', d['total_pnl_usdt']) for d in sub_decs]
        sub_total_pnl = sum(pnls)
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        n_wins = len(wins)
        n_losses = len(losses)
        win_rate = round(n_wins / n * 100, 2) if n > 0 else 0.0

        # 盈亏比
        avg_win = np.mean(wins) if wins else 0.0
        avg_loss = abs(np.mean(losses)) if losses else 0.0
        plr = round(avg_win / avg_loss, 2) if avg_loss > 0 else (999.0 if avg_win > 0 else 0.0)

        # 期望值（基于本金收益率百分比，与 calculate_metrics 同口径：abs + 减法）
        pnl_pcts = [d.get('pnl_pct_capital', 0.0) for d in sub_decs]
        win_pcts = [p for p in pnl_pcts if p > 0]
        loss_pcts = [p for p in pnl_pcts if p <= 0]
        avg_win_pct = np.mean(win_pcts) if win_pcts else 0.0
        avg_loss_pct = abs(np.mean(loss_pcts)) if loss_pcts else 0.0
        expected_value = round((win_rate / 100) * avg_win_pct - (1 - win_rate / 100) * avg_loss_pct, 4)

        # 平均持仓时间
        holding_secs = [d['holding_duration'].total_seconds() for d in sub_decs if 'holding_duration' in d]
        avg_holding_h = round(np.mean(holding_secs) / 3600, 1) if holding_secs else 0.0

        # 平均补仓次数（num_trades - 1）
        supplements = [d.get('num_trades', 1) - 1 for d in sub_decs]
        avg_supplements = round(np.mean(supplements), 2) if supplements else 0.0

        # 最大浮亏（已杠杆化的百分比）
        adv_pcts = [d.get('max_adv_pct', 0.0) for d in sub_decs]
        max_floating_loss_pct = round(min(adv_pcts), 2) if adv_pcts else 0.0

        # 最大回撤（简化版：基于子策略的资金曲线）
        max_dd_pct = _calc_sub_max_drawdown(sub_decs, initial_capital)

        # 最大连胜/连亏
        max_cw, max_cl = _calc_consecutive(pnls)

        # 收益贡献占比
        pnl_contribution = round(sub_total_pnl / total_pnl * 100, 2) if abs(total_pnl) > 0.01 else 0.0

        overview.append({
            'sub': sub_name,
            'decisions': n,
            'pct_of_total': round(n / total_n * 100, 1),
            'wins': n_wins,
            'losses': n_losses,
            'total_pnl': round(sub_total_pnl, 2),
            'pnl_contribution': pnl_contribution,
            'win_rate': win_rate,
            'plr': plr,
            'expected_value': round(expected_value, 2),
            'avg_holding_h': avg_holding_h,
            'avg_supplements': avg_supplements,
            'max_drawdown_pct': max_dd_pct,
            'max_floating_loss_pct': max_floating_loss_pct,
            'max_consecutive_wins': max_cw,
            'max_consecutive_losses': max_cl,
        })

        # ---- 出场方式分析 ----
        exit_map = {}
        for d in sub_decs:
            reason = d.get('exit_reason', '') or '未知'
            exit_map.setdefault(reason, []).append(d)

        for reason in sorted(exit_map.keys()):
            r_decs = exit_map[reason]
            r_n = len(r_decs)
            r_pnls = [d.get('leveraged_pnl', d['total_pnl_usdt']) for d in r_decs]
            r_total_pnl = sum(r_pnls)
            r_wins = [p for p in r_pnls if p > 0]
            r_losses = [p for p in r_pnls if p <= 0]
            r_win_rate = round(len(r_wins) / r_n * 100, 2) if r_n > 0 else 0.0

            r_avg_win = np.mean(r_wins) if r_wins else 0.0
            r_avg_loss = abs(np.mean(r_losses)) if r_losses else 0.0
            r_plr = round(r_avg_win / r_avg_loss, 2) if r_avg_loss > 0 else (999.0 if r_avg_win > 0 else 0.0)

            r_pnl_pcts = [d.get('pnl_pct_capital', 0.0) for d in r_decs]
            r_avg_return_pct = round(np.mean(r_pnl_pcts), 2) if r_pnl_pcts else 0.0

            r_holding = [d['holding_duration'].total_seconds() for d in r_decs if 'holding_duration' in d]
            r_avg_h = round(np.mean(r_holding) / 3600, 1) if r_holding else 0.0

            exit_analysis.append({
                'sub': sub_name,
                'exit_reason': reason,
                'count': r_n,
                'win_rate': r_win_rate,
                'avg_return_pct': r_avg_return_pct,
                'plr': r_plr,
                'avg_holding_h': r_avg_h,
                'total_pnl': round(r_total_pnl, 2),
            })

    return {
        'overview': overview,
        'exit_analysis': exit_analysis,
    }


def _calc_sub_max_drawdown(sub_decs, initial_capital):
    """
    计算子策略决策序列的最大回撤百分比。
    使用杠杆化资金线 (_cap_lev_before + leveraged_pnl) 构建
    该子策略在整体资金曲线上的观测点，正确反映真实资金规模。
    """
    if not sub_decs:
        return 0.0

    points = []
    for d in sub_decs:
        cap_before = d.get('_cap_lev_before', initial_capital)
        pnl = d.get('leveraged_pnl', d['total_pnl_usdt'])
        cap_after = cap_before + pnl
        if not points:
            points.append(cap_before)
        points.append(cap_after)

    peak = points[0]
    max_dd = 0.0
    for eq in points:
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    return round(max_dd, 2)


def _calc_consecutive(pnls):
    """计算最大连胜和最大连亏"""
    max_cw = max_cl = cw = cl = 0
    for p in pnls:
        if p > 0:
            cw += 1
            cl = 0
        else:
            cl += 1
            cw = 0
        max_cw = max(max_cw, cw)
        max_cl = max(max_cl, cl)
    return max_cw, max_cl


def _calculate_sharpe_sortino(equity_curve):
    """
    基于日频权益回报率计算 Sharpe 和 Sortino ratio。

    复用 forward_fill_daily() 构建日频序列。
    Sharpe  = mean(r) / std(r) × √365
    Sortino = mean(r) / downside_std(r) × √365
    无风险利率 = 0。
    """
    import math

    if len(equity_curve) < 3:
        return 0.0, 0.0

    # 提取有时间戳的点（跳过初始点 time=None）
    points = []
    for p in equity_curve:
        if p['time'] is not None:
            try:
                t = datetime.strptime(p['time'], '%Y-%m-%d %H:%M')
            except (ValueError, TypeError):
                continue
            points.append((t, p['equity']))

    if len(points) < 2:
        return 0.0, 0.0

    # 初始权益（equity_curve[0] 可能 time=None）
    initial_eq = equity_curve[0]['equity']
    # 将初始权益注入第一个点之前，确保日频从初始资金开始
    if points[0][1] != initial_eq:
        points.insert(0, (points[0][0], initial_eq))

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


def _empty_metrics():
    """返回空指标集"""
    return {
        'total_decisions': 0, 'total_wins': 0, 'total_losses': 0,
        'win_rate': 0.0, 'profit_loss_ratio': 0.0, 'expected_value': 0.0,
        'total_pnl': 0.0, 'total_return_pct': 0.0, 'leverage': 1,
        'avg_win_pct': 0.0, 'avg_loss_pct': 0.0, 'avg_holding_hours': 0.0,
        'max_single_profit_pct': 0.0, 'max_single_loss_pct': 0.0,
        'max_single_profit_decision_id': 0, 'max_single_loss_decision_id': 0,
        'max_floating_loss_pct': 0.0, 'floating_loss_details': [],
        'equity_curve': [], 'initial_capital': 0,
        'max_drawdown': 0.0, 'max_drawdown_pct': 0.0,
        'drawdown_start': None, 'drawdown_end': None,
        'drawdown_duration_days': 0, 'calmar_ratio': 0.0, 'sharpe_ratio': 0.0, 'sortino_ratio': 0.0,
        'max_recovery_days': 0, 'recovery_start': None, 'recovery_end': None,
        'recovery_initial_days': 0, 'recovery_initial_start': None, 'recovery_initial_end': None,
        'max_consecutive_wins': 0, 'max_consecutive_losses': 0,
        'flat_ratio': 0.0, 'total_days': 0,
        'monthly_returns': [], 'quarterly_returns': [], 'yearly_returns': [],
        'decision_details': [],
        'sub_exit_map': {},
        'holding_analysis': {},
    }
