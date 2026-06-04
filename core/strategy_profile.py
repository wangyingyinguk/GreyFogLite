"""策略画像引擎 —— 多维度评价策略特征、风险与健康度"""

import numpy as np

from core.market_analysis import get_market_history, PHASE_META


# ============================== 策略类型定义 ==============================

# 四种本质类型（二维象限）：
#   胜率 ≥ 50% + 盈亏比 ≥ 1.5  →  精准狙击（两端兼优）
#   胜率 ≥ 50% + 盈亏比 <  1.5  →  均值回归（本质靠"赢得多"）
#   胜率 <  50% + 盈亏比 ≥ 1.5  →  趋势捕捉（本质靠"赚得大"）
#   胜率 <  50% + 盈亏比 <  1.5  →  低效（两端均弱）

# 默认阈值（可通过设置页面覆盖）
DEFAULT_WR_THRESHOLD = 50.0
DEFAULT_PLR_THRESHOLD = 1.5

STRATEGY_TYPES = {
    'sniper': {
        'label': '精准狙击',
        'color': '#fbbf24',
        'description': '胜率与盈亏比双优，兼具稳定性与爆发力，是最理想的策略类型。',
        'risk_warning': '需警惕过拟合风险——如果策略仅在特定历史数据上表现优异，'
                        '实盘中可能失效。建议检查样本量是否充足、是否覆盖多种市场环境。',
        'focus_metrics': ['统计可信度', '收益集中度', '跨年度一致性', '样本量'],
    },
    'mean_reversion': {
        'label': '均值回归',
        'color': '#a78bfa',          # 紫色
        'description': '策略本质依赖高胜率获取收益，通过频繁的正确判断积累利润。'
                        '即使通过优化提升了盈亏比，核心竞争力仍在于"判断准"。',
        'risk_warning': '核心风险：安全边际通常较窄。胜率稍有下降（例如市场环境切换），'
                        '期望值可能迅速变为负数。一次大亏可能吞噬数十次小赚的利润。'
                        '需要特别关注胜率的稳定性和连续亏损的承受能力。',
        'focus_metrics': ['安全边际', 'EV归零敏感度', '最大连续亏损', '尾部风险'],
    },
    'trend_following': {
        'label': '趋势捕捉',
        'color': '#34d399',          # 绿色
        'description': '策略本质依赖高盈亏比获取收益，通过少数大趋势行情获取高额利润。'
                        '即使通过优化提升了胜率，核心竞争力仍在于"赚得大"。',
        'risk_warning': '核心风险：需要承受长期连续止损的心理压力和资金消耗。'
                        '如果收益高度依赖少数大赢单（收益集中度高），去掉这几笔后策略可能不赚钱。'
                        '关键是确保大赢单不是偶然事件。',
        'focus_metrics': ['收益集中度', '最大连续亏损金额', '极端交易依赖', '连续亏损存活率'],
    },
    'inefficient': {
        'label': '低效',
        'color': '#f87171',
        'description': '胜率和盈亏比均无明显优势，策略缺乏清晰的盈利逻辑。',
        'risk_warning': '策略期望值极低或为负数，长期运行大概率亏损。'
                        '建议重新审视策略逻辑，优化入场/出场条件，或考虑淘汰该策略。',
        'focus_metrics': ['期望值', '盈亏平衡胜率', '总收益率', '最大回撤'],
    },
}

# 手动录入的策略本质类型（manual_type 对应值）
MANUAL_STRATEGY_TYPES = {
    'mean_reversion': {
        'label': '均值回归',
        'color': '#a78bfa',
    },
    'trend_following': {
        'label': '趋势捕捉',
        'color': '#34d399',
    },
    'hybrid': {
        'label': '混合策略',
        'color': '#60a5fa',
    },
}

# 辅助评价标签（基于手动策略类型 + 胜率盈亏比的匹配程度）
BALANCE_LEVELS = {
    'extreme_typical': {'label': '极端典型', 'color': '#f87171',
                'badge_bg': 'rgba(248,113,113,0.12)', 'badge_border': 'rgba(248,113,113,0.25)'},
    'typical':         {'label': '典型', 'color': '#a78bfa',
                        'badge_bg': 'rgba(167,139,250,0.12)', 'badge_border': 'rgba(167,139,250,0.25)'},
    'balanced':        {'label': '均衡', 'color': '#34d399',
                 'badge_bg': 'rgba(52,211,153,0.12)', 'badge_border': 'rgba(52,211,153,0.25)'},
    'ineffective':     {'label': '无效', 'color': '#9ca3af',
                        'badge_bg': 'rgba(156,163,175,0.12)', 'badge_border': 'rgba(156,163,175,0.25)'},
}


# ============================== 分类 ==============================

def _classify_strategy(wr, plr, wr_threshold=None, plr_threshold=None):
    """二维象限分类，反映策略本质。阈值可由外部传入。"""
    wt = wr_threshold if wr_threshold is not None else DEFAULT_WR_THRESHOLD
    pt = plr_threshold if plr_threshold is not None else DEFAULT_PLR_THRESHOLD
    if wr >= wt and plr >= pt:
        return 'sniper'
    elif wr >= wt:
        return 'mean_reversion'
    elif plr >= pt:
        return 'trend_following'
    else:
        return 'inefficient'


def get_strategy_type_info(win_rate, profit_loss_ratio, manual_type=None):
    """公开接口：根据策略类型返回信息 dict（含 label / color）。
    优先使用手动类型，否则按胜率/盈亏比自动分类。"""
    if manual_type and manual_type in MANUAL_STRATEGY_TYPES:
        return MANUAL_STRATEGY_TYPES[manual_type]
    wr = float(win_rate or 0)
    plr = float(profit_loss_ratio or 0)
    stype = _classify_strategy(wr, plr)
    return STRATEGY_TYPES[stype]


def _assess_balance(stype, wr, plr, ev, manual_type=None):
    """
    基于手动录入的策略类型 + 胜率/盈亏比，评估策略的「类型匹配度」。

    新标签体系：
      - 极端典型：策略表现极端偏向其本质类型（如均值回归高胜率低盈亏比）
      - 典型：策略表现符合其本质类型的典型特征
      - 均衡：策略虽属于该类型，但另一端指标也不错，风格趋于均衡
      - 无效：期望值为负或过低，无论什么类型都无效

    manual_type: 用户手动录入的策略本质类型 (mean_reversion / trend_following / hybrid)
    stype: 由胜率/盈亏比自动分类的象限类型 (sniper / mean_reversion / trend_following / inefficient)
    """
    # 期望值为负 → 无效
    if ev < 0:
        return 'ineffective', (
            f'期望值为负（{ev:.2f}%），策略在数学上是亏损的。'
            f'胜率 {wr}% 配合盈亏比 {plr}，当前盈利逻辑不成立。'
            f'建议重新审视策略参数或暂停使用。'
        )

    # 有手动类型时，按手动类型评估匹配度
    if manual_type == 'mean_reversion':
        # 均值回归：高胜率 + 低盈亏比 = 极端典型，高胜率 + 中盈亏比 = 典型，高胜率 + 高盈亏比 = 均衡
        if wr >= 50 and plr < 0.5:
            return 'extreme_typical', (
                f'胜率 {wr}%、盈亏比仅 {plr}，完全依赖高胜率维持正期望值。'
                f'属于极端典型的均值回归模式——"赚小亏大、赢多输少"。'
                f'一旦遭遇连续异常亏损，资金回撤将非常剧烈。'
            )
        elif wr >= 50 and plr < 1.2:
            return 'typical', (
                f'胜率 {wr}%、盈亏比 {plr}，呈现典型的均值回归策略特征——'
                f'以较高的胜率弥补相对较低的单笔盈亏比。'
                f'策略盈利模式清晰，但需关注安全边际是否充足。'
            )
        elif wr >= 50:
            return 'balanced', (
                f'虽然本质是均值回归策略，但盈亏比已达到 {plr}，'
                f'在保持高胜率（{wr}%）的同时兼具不错的盈亏比，策略风格趋于均衡。'
                f'这降低了对高胜率的依赖，策略抗风险能力更强。'
            )
        else:
            return 'ineffective', (
                f'虽然定义为均值回归策略，但胜率仅 {wr}%，'
                f'均值回归策略的核心竞争力——高胜率——并未体现。'
                f'建议优化入场逻辑或重新评估策略定位。'
            )

    elif manual_type == 'trend_following':
        # 趋势捕捉：低胜率 + 高盈亏比 = 极端典型，中胜率 + 高盈亏比 = 典型，高胜率 + 高盈亏比 = 均衡
        if wr < 35 and plr >= 2.0:
            return 'extreme_typical', (
                f'胜率仅 {wr}%，但盈亏比高达 {plr}，完全依赖少数大赢单覆盖大量小亏损。'
                f'属于极端典型的趋势捕捉模式——"亏小赚大、输多赢少"。'
                f'需要极强的心理承受力和充足的资金应对连续止损。'
            )
        elif wr < 50 and plr >= 1.5:
            return 'typical', (
                f'胜率 {wr}% 配合盈亏比 {plr}，呈现典型的趋势捕捉策略特征——'
                f'频繁止损但靠少数趋势行情获取高额回报。'
                f'核心挑战是在连续止损期间保持策略执行纪律。'
            )
        elif wr >= 50 and plr >= 1.5:
            return 'balanced', (
                f'虽然本质是趋势捕捉策略，但胜率已达到 {wr}%，'
                f'在保持高盈亏比（{plr}）的同时兼具不错的胜率，策略风格趋于均衡。'
                f'入场准确率已有相当水平。'
            )
        else:
            return 'ineffective', (
                f'虽然定义为趋势捕捉策略，但盈亏比仅 {plr}，'
                f'趋势捕捉策略的核心竞争力——高盈亏比——并未体现。'
                f'建议优化出场逻辑或重新评估策略定位。'
            )

    elif manual_type == 'hybrid':
        # 混合策略：两端都不错 = 均衡，一端突出 = 典型，两端都极强 = 极端典型
        if wr >= 60 and plr >= 2.0:
            return 'extreme_typical', (
                f'胜率 {wr}% 且盈亏比 {plr}，两项指标都极为优秀。'
                f'混合策略表现出罕见的双端优势，建议重点验证是否存在过拟合。'
            )
        elif (wr >= 50 and plr >= 1.5) or (wr >= 55 or plr >= 2.0):
            return 'typical', (
                f'胜率 {wr}%、盈亏比 {plr}，混合策略的两端能力分布合理，'
                f'策略逻辑清晰，具备稳定的盈利基础。'
            )
        elif wr >= 45 and plr >= 1.0 and ev > 0:
            return 'balanced', (
                f'胜率 {wr}%、盈亏比 {plr}，虽然两端均无突出优势，'
                f'但整体期望值为正，策略仍具备盈利能力。'
            )
        else:
            return 'ineffective', (
                f'胜率 {wr}% 配合盈亏比 {plr}，两端均无明显优势。'
                f'建议明确策略的核心盈利逻辑，向均值回归或趋势捕捉方向优化。'
            )

    # ---- 无手动类型时，使用自动分类的 stype（向后兼容）----
    if stype == 'sniper':
        if wr > 70 and plr > 3.0:
            return 'extreme_typical', (
                f'胜率 {wr}% 且盈亏比 {plr}，两项指标都极为优秀。'
                f'这种表现极为罕见，建议重点验证是否存在过拟合或数据偏差。'
            )
        elif wr > 60 or plr > 3.0:
            return 'typical', (
                f'胜率 {wr}%、盈亏比 {plr}，两端均高于基准线（50% / 1.5），'
                f'且其中一端表现突出。策略盈利模式明确，攻守能力都较强。'
            )
        else:
            return 'balanced', (
                f'胜率 {wr}%、盈亏比 {plr}，两端均稍高于基准线（50% / 1.5），'
                f'处于"精准狙击"象限的均衡位置。策略逻辑清晰，建议持续观察稳定性。'
            )

    elif stype == 'mean_reversion':
        if plr < 0.4:
            return 'extreme_typical', (
                f'盈亏比仅 {plr}，平均每笔亏损远大于盈利。'
                f'策略完全依赖高胜率（{wr}%）维持正期望值，属于极端的"赚小亏大"模式。'
                f'一旦遭遇连续异常亏损，资金回撤将非常剧烈。'
            )
        elif plr < 0.8:
            return 'typical', (
                f'盈亏比 {plr}，呈现典型的均值回归策略特征——'
                f'以较高的胜率（{wr}%）弥补相对较低的单笔盈亏比。'
                f'策略盈利模式清晰，但需关注安全边际是否充足。'
            )
        else:
            return 'balanced', (
                f'虽然核心依赖胜率（{wr}%），但盈亏比已达到 {plr}，'
                f'接近精准狙击象限。这降低了对高胜率的依赖，策略抗风险能力更强。'
            )

    elif stype == 'trend_following':
        if wr < 30:
            return 'extreme_typical', (
                f'胜率仅 {wr}%，意味着超过70%的交易都是亏损的。'
                f'策略完全依赖少数大赢单（盈亏比 {plr}）覆盖大量小亏损，'
                f'属于极端的"亏小赚大"模式。需要极强的心理承受力和充足的资金。'
            )
        elif wr < 40:
            return 'typical', (
                f'胜率 {wr}% 配合盈亏比 {plr}，呈现典型的趋势捕捉策略特征——'
                f'频繁止损但靠少数趋势行情获取高额回报。'
                f'核心挑战是在连续止损期间保持策略执行纪律。'
            )
        else:
            return 'balanced', (
                f'胜率已达到 {wr}%，配合盈亏比 {plr}，'
                f'接近精准狙击象限。入场准确率已有一定水平，'
                f'但仍需确认优化没有牺牲捕捉大趋势的能力。'
            )

    else:  # inefficient
        return 'ineffective', (
                f'期望值勉强为正（{ev:.2f}%），但非常脆弱。'
                f'胜率 {wr}% 和盈亏比 {plr} 都处于临界状态，'
                f'稍有市场变化就可能转为亏损。建议优化策略或增加样本验证。'
            )


# ============================== 主函数 ==============================

def generate_strategy_profile(metrics, thresholds=None, market_adapt_cfg=None, manual_type=None, decisions=None):
    """
    根据已计算的 metrics 生成策略画像。
    thresholds: dict with optional keys 'win_rate', 'profit_loss_ratio'
    market_adapt_cfg: dict with market adaptation thresholds
    manual_type: 用户手动录入的策略类型 (mean_reversion / trend_following / hybrid / None)
    decisions: list[dict], 交易决策列表（用于计算失败模式和行为统计）
    """
    if not metrics or metrics.get('total_decisions', 0) == 0:
        return None

    th = thresholds or {}
    wr_th = th.get('win_rate', DEFAULT_WR_THRESHOLD)
    plr_th = th.get('profit_loss_ratio', DEFAULT_PLR_THRESHOLD)

    wr_pct = metrics['win_rate']
    wr = wr_pct / 100.0
    plr = metrics['profit_loss_ratio']
    avg_win = metrics['avg_win_pct']
    avg_loss = metrics['avg_loss_pct']
    ev = metrics['expected_value']
    details = metrics.get('decision_details', [])

    # 自动象限分类（用于市场适应性等模块）
    stype = _classify_strategy(wr_pct, plr, wr_th, plr_th)

    # 如果有手动类型，策略类型以手动为准；否则用自动分类
    if manual_type and manual_type in MANUAL_STRATEGY_TYPES:
        display_type = manual_type
        type_info = MANUAL_STRATEGY_TYPES[manual_type].copy()
        # 补充完整字段（从 STRATEGY_TYPES 继承 description / risk_warning / focus_metrics）
        base = STRATEGY_TYPES.get(manual_type, STRATEGY_TYPES.get(stype, {}))
        for key in ('description', 'risk_warning', 'focus_metrics'):
            if key not in type_info:
                type_info[key] = base.get(key, '')
    else:
        display_type = stype
        type_info = STRATEGY_TYPES[stype]

    balance_key, balance_desc = _assess_balance(stype, wr_pct, plr, ev, manual_type=manual_type)
    balance_info = BALANCE_LEVELS[balance_key]

    safety = _calc_safety_margin(wr, wr_pct, plr, avg_win, avg_loss)
    quality = _calc_return_quality(details, metrics)
    resilience = _calc_risk_resilience(details, metrics)
    sensitivity = _calc_ev_sensitivity(avg_win, avg_loss, wr_pct)
    extremes = _calc_extreme_trade_analysis(details, metrics)
    confidence = _calc_statistical_confidence(metrics)
    market_adaptation = _calc_market_adaptation(details, stype, market_adapt_cfg)

    # 各维度评分（0-100），用于雷达图
    scores = _calc_dimension_scores(safety, quality, resilience, extremes, confidence, metrics)

    # 失败模式 + 行为统计（需要 decisions 列表）
    failure_modes = _calc_failure_modes(decisions, metrics) if decisions else None
    behavioral_stats = _calc_behavioral_stats(decisions, metrics) if decisions else None

    return {
        'strategy_type': display_type,
        'auto_quadrant': stype,
        'manual_type': manual_type,
        'type_info': type_info,
        'balance_key': balance_key,
        'balance_info': balance_info,
        'balance_desc': balance_desc,
        'safety_margin': safety,
        'return_quality': quality,
        'risk_resilience': resilience,
        'ev_sensitivity': sensitivity,
        'extreme_analysis': extremes,
        'confidence': confidence,
        'dimension_scores': scores,
        'market_adaptation': market_adaptation,
        'thresholds': {'win_rate': wr_th, 'profit_loss_ratio': plr_th},
        'failure_modes': failure_modes,
        'behavioral_stats': behavioral_stats,
    }


# ============================== 安全边际 ==============================

def _calc_safety_margin(win_rate, win_rate_pct, plr, avg_win, avg_loss):
    if avg_win + avg_loss > 0:
        breakeven_wr = avg_loss / (avg_win + avg_loss)
    elif plr > 0:
        breakeven_wr = 1.0 / (1.0 + plr)
    else:
        breakeven_wr = 1.0

    breakeven_wr_pct = round(breakeven_wr * 100, 2)
    margin = (win_rate - breakeven_wr) / win_rate if win_rate > 0 else 0.0
    margin_pct = round(margin * 100, 2)
    ev_zero_drop = round((win_rate - breakeven_wr) * 100, 2)

    if margin_pct >= 25:
        level, level_label, level_color = 'safe', '安全', '#34d399'
    elif margin_pct >= 10:
        level, level_label, level_color = 'moderate', '适中', '#fbbf24'
    elif margin_pct > 0:
        level, level_label, level_color = 'danger', '危险', '#f87171'
    else:
        level, level_label, level_color = 'critical', '临界/亏损', '#ef4444'

    # 生成结论
    if level == 'safe':
        conclusion_text = (
            f'安全边际 {margin_pct}%，属于安全水平。'
            f'当前胜率（{win_rate_pct}%）远高于盈亏平衡胜率（{breakeven_wr_pct}%），'
            f'即使胜率下降 {ev_zero_drop} 个百分点，策略依然能保持盈利。'
            f'策略具备较强的抗波动能力。'
        )
    elif level == 'moderate':
        conclusion_text = (
            f'安全边际 {margin_pct}%，处于适中水平。'
            f'当前胜率（{win_rate_pct}%）高于盈亏平衡胜率（{breakeven_wr_pct}%），'
            f'但余量有限，胜率仅需下降 {ev_zero_drop} 个百分点就会归零。'
            f'建议关注市场环境变化对胜率的影响。'
        )
    elif level == 'danger':
        conclusion_text = (
            f'安全边际仅 {margin_pct}%，处于危险水平。'
            f'当前胜率（{win_rate_pct}%）仅略高于盈亏平衡胜率（{breakeven_wr_pct}%），'
            f'胜率稍有波动就可能导致期望值变为负数。'
            f'策略非常脆弱，建议优化盈亏比或提升胜率稳定性。'
        )
    else:
        conclusion_text = (
            f'安全边际 {margin_pct}%，已处于临界或亏损状态。'
            f'当前胜率（{win_rate_pct}%）不足以覆盖盈亏平衡胜率（{breakeven_wr_pct}%），'
            f'策略在数学上不具备盈利能力，需要根本性的调整。'
        )

    conclusion = {
        'level': level, 'label': level_label, 'color': level_color,
        'text': conclusion_text,
    }

    return {
        'breakeven_win_rate': breakeven_wr_pct,
        'current_win_rate': win_rate_pct,
        'safety_margin_pct': margin_pct,
        'ev_zero_drop': ev_zero_drop,
        'level': level, 'level_label': level_label, 'level_color': level_color,
        'conclusion': conclusion,
    }


# ============================== 收益质量 ==============================

def _calc_return_quality(details, metrics):
    if not details:
        return {}

    pnl_list = [d['total_pnl_usdt'] for d in details]
    win_pnls = sorted([p for p in pnl_list if p > 0], reverse=True)
    loss_pnls = sorted([p for p in pnl_list if p <= 0])
    total_profit = sum(win_pnls) if win_pnls else 0
    total_loss = abs(sum(loss_pnls)) if loss_pnls else 0

    profit_factor = round(total_profit / total_loss, 2) if total_loss > 0 else float('inf')

    n_top3 = min(3, len(win_pnls))
    top3_profit = sum(win_pnls[:n_top3]) if n_top3 > 0 else 0
    top3_pct = round(top3_profit / total_profit * 100, 1) if total_profit > 0 else 0

    if len(pnl_list) >= 3:
        arr = np.array(pnl_list)
        m, s = np.mean(arr), np.std(arr, ddof=1)
        skewness = round(float(np.mean(((arr - m) / s) ** 3)) if s > 0 else 0, 2)
    else:
        skewness = 0

    if top3_pct >= 70:
        cl, clbl, cclr = 'high', '高度集中', '#f87171'
    elif top3_pct >= 40:
        cl, clbl, cclr = 'moderate', '中度集中', '#fbbf24'
    else:
        cl, clbl, cclr = 'low', '分散', '#34d399'

    # 生成结论
    parts = []
    if profit_factor == float('inf'):
        q_level, q_label, q_color = 'excellent', '优秀', '#059669'
        parts.append('策略无亏损交易，利润因子为无穷大。')
    elif profit_factor >= 2.0:
        q_level, q_label, q_color = 'excellent', '优秀', '#059669'
        parts.append(f'利润因子 {profit_factor}，每亏损 1 元可赚回 {profit_factor} 元，盈利效率优秀。')
    elif profit_factor >= 1.5:
        q_level, q_label, q_color = 'good', '良好', '#3b82f6'
        parts.append(f'利润因子 {profit_factor}，盈利效率良好，但仍有提升空间。')
    elif profit_factor >= 1.2:
        q_level, q_label, q_color = 'moderate', '一般', '#d97706'
        parts.append(f'利润因子仅 {profit_factor}，扣除手续费和滑点后盈利空间有限。')
    else:
        q_level, q_label, q_color = 'weak', '脆弱', '#dc2626'
        parts.append(f'利润因子仅 {profit_factor}，接近盈亏平衡线，实际交易中很可能亏损。')

    if cl == 'high':
        parts.append(f'收益高度集中（前{n_top3}笔贡献 {top3_pct}%），利润来源不够分散，可持续性存疑。')
    elif cl == 'moderate':
        parts.append(f'收益中度集中（前{n_top3}笔贡献 {top3_pct}%），盈利来源有一定分散性。')
    else:
        parts.append(f'收益来源分散（前{n_top3}笔仅贡献 {top3_pct}%），盈利模式稳定可重复。')

    if skewness < -1:
        parts.append(f'收益分布呈强负偏（偏度 {skewness}），存在较高的"黑天鹅"亏损风险。')
    elif skewness > 1:
        parts.append(f'收益分布呈正偏（偏度 {skewness}），策略有捕获极端盈利的能力。')

    quality_conclusion = {
        'level': q_level, 'label': q_label, 'color': q_color,
        'text': ' '.join(parts),
    }

    return {
        'profit_factor': profit_factor,
        'total_gross_profit': round(total_profit, 2),
        'total_gross_loss': round(total_loss, 2),
        'top3_contribution_pct': top3_pct,
        'n_top3': n_top3,
        'skewness': skewness,
        'concentration_level': cl, 'concentration_label': clbl, 'concentration_color': cclr,
        'avg_win_amount': round(total_profit / len(win_pnls), 2) if win_pnls else 0,
        'avg_loss_amount': round(total_loss / len(loss_pnls), 2) if loss_pnls else 0,
        'conclusion': quality_conclusion,
    }


# ============================== 风险韧性 ==============================

def _calc_risk_resilience(details, metrics):
    if not details:
        return {}

    pnl_list = [d['total_pnl_usdt'] for d in details]
    n = len(pnl_list)

    # 最大连续亏损
    max_consec_loss_amount = 0
    max_consec_loss_count = 0
    cur_loss_amount = 0
    cur_loss_count = 0
    for pnl in pnl_list:
        if pnl <= 0:
            cur_loss_amount += pnl
            cur_loss_count += 1
        else:
            if abs(cur_loss_amount) > abs(max_consec_loss_amount):
                max_consec_loss_amount = cur_loss_amount
                max_consec_loss_count = cur_loss_count
            cur_loss_amount = 0
            cur_loss_count = 0
    if abs(cur_loss_amount) > abs(max_consec_loss_amount):
        max_consec_loss_amount = cur_loss_amount
        max_consec_loss_count = cur_loss_count

    # 构建月份 → 市场阶段速查表
    _month_phase_map = {}
    for md in get_market_history():
        _month_phase_map[md['month']] = md['phase']

    def _enrich_trade(d):
        """为交易附加市场阶段信息"""
        entry_time = d.get('entry_time', '')
        entry_time_str = entry_time.strftime('%Y-%m-%d %H:%M:%S') if hasattr(entry_time, 'strftime') else str(entry_time)
        month_key = entry_time_str[:7] if len(entry_time_str) >= 7 else ''
        phase_key = _month_phase_map.get(month_key, '')
        phase_info = PHASE_META.get(phase_key, {})
        return {
            'decision_id': d.get('decision_id', 0),
            'pnl': round(d['total_pnl_usdt'], 2),
            'pnl_pct': round(d.get('pnl_pct', 0), 2),
            'entry_time': entry_time,
            'exit_time': d.get('exit_time', ''),
            'max_adv_pct': round(d.get('max_adv_pct', 0), 2),
            'market_phase': phase_key,
            'market_phase_label': phase_info.get('label', '未知'),
            'market_phase_color': phase_info.get('color', '#6b7280'),
            'market_phase_icon': phase_info.get('icon', ''),
        }

    # 亏损率最高的 5 笔交易（按 pnl_pct 升序，即亏损比例最大的排前面）
    by_pnl_pct = sorted(details, key=lambda x: x.get('pnl_pct', 0))
    worst_by_loss_pct = [_enrich_trade(d) for d in by_pnl_pct[:min(5, n)]]

    # 最大浮亏率最高的 5 笔交易（按 max_adv_pct 升序，值越负浮亏越大）
    by_adv_pct = sorted(details, key=lambda x: x.get('max_adv_pct', 0))
    worst_by_floating = [_enrich_trade(d) for d in by_adv_pct[:min(5, n)]]

    worst_loss_total_pct = round(sum(w['pnl_pct'] for w in worst_by_loss_pct), 2)

    initial_cap = metrics.get('initial_capital', 1)

    max_dd_pct = metrics.get('max_drawdown_pct', 0)
    recovery_needed = round(max_dd_pct / (100 - max_dd_pct) * 100, 2) if max_dd_pct < 100 else float('inf')

    # 生成结论
    parts = []
    if max_dd_pct < 10:
        r_level, r_label, r_color = 'excellent', '优秀', '#059669'
        parts.append(f'最大回撤仅 {max_dd_pct}%，风险控制出色。')
    elif max_dd_pct < 20:
        r_level, r_label, r_color = 'good', '良好', '#3b82f6'
        parts.append(f'最大回撤 {max_dd_pct}%，风险可控。回撤后需 {recovery_needed}% 的收益才能恢复。')
    elif max_dd_pct < 35:
        r_level, r_label, r_color = 'moderate', '一般', '#d97706'
        parts.append(f'最大回撤 {max_dd_pct}%，回撤较大。回撤后需要 {recovery_needed}% 的收益才能恢复，这对策略是严峻考验。')
    else:
        r_level, r_label, r_color = 'weak', '较差', '#dc2626'
        parts.append(f'最大回撤高达 {max_dd_pct}%，风险控制不足。回撤后需 {recovery_needed}% 的收益才能恢复，恢复难度极大。')

    if max_consec_loss_count >= 8:
        parts.append(f'最大连续亏损 {max_consec_loss_count} 笔（{round(max_consec_loss_amount, 2)} U），连亏压力极大，非常考验执行纪律。')
    elif max_consec_loss_count >= 5:
        parts.append(f'最大连续亏损 {max_consec_loss_count} 笔（{round(max_consec_loss_amount, 2)} U），需要一定的心理准备。')
    elif max_consec_loss_count > 0:
        parts.append(f'最大连续亏损 {max_consec_loss_count} 笔（{round(max_consec_loss_amount, 2)} U），连亏压力较小。')

    if abs(worst_loss_total_pct) > 30:
        parts.append(f'亏损率最高的 5 笔交易累计亏损 {worst_loss_total_pct}%，个别极端亏损对整体伤害显著。')

    resilience_conclusion = {
        'level': r_level, 'label': r_label, 'color': r_color,
        'text': ' '.join(parts),
    }

    return {
        'max_consec_loss_amount': round(max_consec_loss_amount, 2),
        'max_consec_loss_count': max_consec_loss_count,
        'worst_by_loss_pct': worst_by_loss_pct,
        'worst_by_floating': worst_by_floating,
        'worst_loss_total_pct': worst_loss_total_pct,
        'recovery_needed_pct': recovery_needed,
        'conclusion': resilience_conclusion,
    }


# ============================== EV敏感性 ==============================

def _calc_ev_sensitivity(avg_win, avg_loss, current_wr_pct):
    curve = []
    for wr_int in range(0, 101, 2):
        wr = wr_int / 100.0
        ev_val = wr * avg_win - (1 - wr) * avg_loss
        curve.append({'win_rate': wr_int, 'ev': round(ev_val, 4)})
    return {'curve': curve, 'current_wr': current_wr_pct, 'avg_win': avg_win, 'avg_loss': avg_loss}


# ============================== 极端交易依赖 ==============================

def _calc_extreme_trade_analysis(details, metrics):
    if not details:
        return {}

    pnl_list = [d['total_pnl_usdt'] for d in details]
    total_pnl = sum(pnl_list)
    initial_cap = metrics.get('initial_capital', 1)
    n = len(pnl_list)
    total_return_pct = round(total_pnl / initial_cap * 100, 2) if initial_cap > 0 else 0
    indexed_pnl = sorted(enumerate(pnl_list), key=lambda x: x[1], reverse=True)

    results = []
    first_unprofitable_n = None
    for remove_n in [1, 3, 5, 10]:
        if remove_n >= n:
            break
        removed = sum(p for _, p in indexed_pnl[:remove_n])
        remaining = total_pnl - removed
        ret = round(remaining / initial_cap * 100, 2) if initial_cap > 0 else 0
        still_profitable = remaining > 0
        results.append({
            'remove_count': remove_n,
            'remaining_pnl': round(remaining, 2),
            'remaining_return_pct': ret,
            'still_profitable': still_profitable,
        })
        if not still_profitable and first_unprofitable_n is None:
            first_unprofitable_n = remove_n

    worst_results = []
    indexed_worst = sorted(enumerate(pnl_list), key=lambda x: x[1])
    for remove_n in [1, 3, 5]:
        if remove_n >= n:
            break
        removed = sum(p for _, p in indexed_worst[:remove_n])
        remaining = total_pnl - removed
        ret = round(remaining / initial_cap * 100, 2) if initial_cap > 0 else 0
        worst_results.append({
            'remove_count': remove_n,
            'remaining_pnl': round(remaining, 2),
            'remaining_return_pct': ret,
        })

    # ---- 生成分析结论 ----
    conclusion = _build_extreme_conclusion(
        results, worst_results, first_unprofitable_n, total_return_pct, n)

    return {
        'remove_best': results,
        'remove_worst': worst_results,
        'conclusion': conclusion,
    }


def _build_extreme_conclusion(results, worst_results, first_unprofitable_n, total_return_pct, n):
    """根据极端交易去除结果生成结论。"""
    parts = []

    # —— 对头部盈利交易的依赖度 ——
    if first_unprofitable_n is not None:
        if first_unprofitable_n <= 1:
            dep_level, dep_label, dep_color = 'critical', '极度依赖', '#dc2626'
            r0 = results[0]
            parts.append(
                f'仅去掉最好的 1 笔交易，策略就从盈利（{total_return_pct}%）变为亏损'
                f'（{r0["remaining_return_pct"]}%），说明策略的盈利几乎完全'
                f'依赖于单笔极端交易。如果这笔交易没有发生，整个策略就是亏损的。'
            )
        elif first_unprofitable_n <= 3:
            dep_level, dep_label, dep_color = 'high', '高度依赖', '#ea580c'
            for r in results:
                if not r['still_profitable']:
                    parts.append(
                        f'去掉最好的 {r["remove_count"]} 笔交易后策略变为亏损'
                        f'（收益率从 {total_return_pct}% 降至 {r["remaining_return_pct"]}%），'
                        f'策略对少数头部交易依赖较强。需要警惕这些高盈利交易是否具有可重复性。'
                    )
                    break
        elif first_unprofitable_n <= 5:
            dep_level, dep_label, dep_color = 'moderate', '中度依赖', '#d97706'
            for r in results:
                if not r['still_profitable']:
                    parts.append(
                        f'去掉最好的 {r["remove_count"]} 笔交易后策略变为亏损'
                        f'（收益率从 {total_return_pct}% 降至 {r["remaining_return_pct"]}%），'
                        f'策略对头部交易有一定依赖，但尚在合理范围内。'
                    )
                    break
        else:
            dep_level, dep_label, dep_color = 'low', '依赖度低', '#16a34a'
            parts.append(
                f'需要去掉 {first_unprofitable_n} 笔以上的最佳交易策略才会变为亏损，'
                f'说明收益来源较为分散，对少数极端交易的依赖度低。'
            )
    else:
        dep_level, dep_label, dep_color = 'healthy', '健康', '#16a34a'
        if results:
            last = results[-1]
            parts.append(
                f'即使去掉最好的 {last["remove_count"]} 笔交易，策略仍然盈利'
                f'（收益率从 {total_return_pct}% 降至 {last["remaining_return_pct"]}%），'
                f'收益来源分散，策略不依赖少数极端行情，稳健性良好。'
            )

    # —— 最差交易影响 ——
    if worst_results:
        last_worst = worst_results[-1]
        improvement = round(last_worst['remaining_return_pct'] - total_return_pct, 2)
        if improvement > abs(total_return_pct) * 0.5 and improvement > 5:
            parts.append(
                f'去掉最差的 {last_worst["remove_count"]} 笔交易后，收益率从 {total_return_pct}% '
                f'提升至 {last_worst["remaining_return_pct"]}%（提升 {improvement} 个百分点），'
                f'少数大亏损对整体收益拖累显著，优化止损策略可能大幅改善整体表现。'
            )
        elif improvement > 0:
            parts.append(
                f'去掉最差的 {last_worst["remove_count"]} 笔交易后，收益率从 {total_return_pct}% '
                f'变为 {last_worst["remaining_return_pct"]}%，最差交易对整体收益的影响有限。'
            )

    return {
        'dependency_level': dep_level,
        'dependency_label': dep_label,
        'dependency_color': dep_color,
        'first_unprofitable_n': first_unprofitable_n,
        'total_return_pct': total_return_pct,
        'text': ' '.join(parts),
    }


# ============================== 统计可信度 ==============================

def _calc_statistical_confidence(metrics):
    n = metrics.get('total_decisions', 0)
    total_days = metrics.get('total_days', 0)

    if n >= 200:
        sl, slbl, sclr = 'excellent', '优秀', '#34d399'
        sdesc = f'{n} 笔决策，样本量充足，统计指标可信度高。'
    elif n >= 100:
        sl, slbl, sclr = 'good', '良好', '#4f8ce5'
        sdesc = f'{n} 笔决策，样本量较好，主要指标有参考价值。'
    elif n >= 50:
        sl, slbl, sclr = 'moderate', '适中', '#fbbf24'
        sdesc = f'{n} 笔决策，样本量一般，指标可能存在一定偏差。'
    elif n >= 30:
        sl, slbl, sclr = 'weak', '偏少', '#fb923c'
        sdesc = f'{n} 笔决策，样本量偏少，指标参考价值有限。'
    else:
        sl, slbl, sclr = 'insufficient', '不足', '#f87171'
        sdesc = f'{n} 笔决策，样本量严重不足，所有统计指标均不可靠。'

    years = total_days / 365.0 if total_days > 0 else 0
    if years >= 3:
        tlbl, tclr = '充足', '#34d399'
    elif years >= 1:
        tlbl, tclr = '适中', '#fbbf24'
    else:
        tlbl, tclr = '偏短', '#fb923c'

    wr = metrics.get('win_rate', 0) / 100.0
    if n > 0 and 0 < wr < 1:
        se = np.sqrt(wr * (1 - wr) / n)
        ci_lower = max(0, round((wr - 1.96 * se) * 100, 1))
        ci_upper = min(100, round((wr + 1.96 * se) * 100, 1))
    else:
        ci_lower, ci_upper = 0, 0

    # 生成结论
    parts = []
    if sl in ('excellent', 'good'):
        c_level, c_label, c_color = 'good', '可信', '#059669'
        parts.append(f'{n} 笔决策样本量{slbl}，主要统计指标（胜率、盈亏比、期望值）具有较高可信度。')
    elif sl == 'moderate':
        c_level, c_label, c_color = 'moderate', '中等', '#d97706'
        parts.append(f'{n} 笔决策样本量适中，统计结论有一定参考价值，但仍需更多数据验证。')
    else:
        c_level, c_label, c_color = 'weak', '不足', '#dc2626'
        parts.append(f'{n} 笔决策样本量偏少，所有指标可能存在较大偏差，结论参考价值有限。')

    if years >= 2:
        parts.append(f'交易跨度 {round(years, 1)} 年，覆盖了一定的市场周期变化。')
    elif years >= 1:
        parts.append(f'交易跨度 {round(years, 1)} 年，建议积累更长时间的数据以覆盖更多市场环境。')
    else:
        parts.append(f'交易跨度仅 {round(years, 1)} 年，可能只经历了单一市场环境，适应性尚不明确。')

    # 置信区间跨越盈亏平衡胜率的检查
    breakeven_check = metrics.get('win_rate', 0) > 0 and ci_lower > 0
    if breakeven_check:
        parts.append(f'胜率 95% 置信区间为 {ci_lower}%~{ci_upper}%，区间宽度 {round(ci_upper - ci_lower, 1)} 个百分点。')

    confidence_conclusion = {
        'level': c_level, 'label': c_label, 'color': c_color,
        'text': ' '.join(parts),
    }

    return {
        'total_decisions': n, 'total_days': total_days, 'years': round(years, 1),
        'sample_level': sl, 'sample_label': slbl, 'sample_color': sclr, 'sample_desc': sdesc,
        'time_label': tlbl, 'time_color': tclr,
        'win_rate_ci_lower': ci_lower, 'win_rate_ci_upper': ci_upper,
        'win_rate_display': metrics.get('win_rate', 0),
        'conclusion': confidence_conclusion,
    }


# ============================== 维度评分（雷达图） ==============================

def _calc_dimension_scores(safety, quality, resilience, extremes, confidence, metrics):
    """计算各维度 0-100 评分，用于雷达图可视化。"""

    # 1. 策略韧性（安全边际）
    margin = safety.get('safety_margin_pct', 0)
    if margin >= 30:
        s_safety = min(95, 80 + (margin - 30) * 0.5)
    elif margin >= 25:
        s_safety = 75 + (margin - 25) * 1.0
    elif margin >= 10:
        s_safety = 50 + (margin - 10) * 1.67
    elif margin > 0:
        s_safety = 20 + margin * 3.0
    else:
        s_safety = max(5, 20 + margin * 0.5)

    # 2. 收益质量
    if quality:
        pf = quality.get('profit_factor', 1)
        if pf == float('inf'):
            pf = 5.0
        pf = min(pf, 5.0)
        pf_score = min(50, max(0, (pf - 1.0) / 1.5 * 50))

        conc = quality.get('top3_contribution_pct', 50)
        conc_score = min(30, max(0, (100 - conc) / 100 * 30))

        skew = quality.get('skewness', 0)
        skew_score = min(20, max(0, (skew + 2) / 4 * 20))

        s_quality = pf_score + conc_score + skew_score
    else:
        s_quality = 30

    # 3. 风险韧性
    dd = metrics.get('max_drawdown_pct', 50)
    if dd <= 5:
        s_risk = 90 + (5 - dd)
    elif dd <= 15:
        s_risk = 70 + (15 - dd) * 2
    elif dd <= 30:
        s_risk = 40 + (30 - dd) * 2
    elif dd <= 50:
        s_risk = 10 + (50 - dd) * 1.5
    else:
        s_risk = max(5, 10 - (dd - 50) * 0.2)

    # 4. 可持续性（极端交易依赖）
    if extremes and extremes.get('conclusion'):
        dep = extremes['conclusion'].get('dependency_level', 'healthy')
        dep_map = {'healthy': 90, 'low': 75, 'moderate': 55, 'high': 35, 'critical': 15}
        s_sustain = dep_map.get(dep, 50)
    else:
        s_sustain = 50

    # 5. 统计可信度
    if confidence:
        sl = confidence.get('sample_level', 'moderate')
        sl_map = {'excellent': 90, 'good': 75, 'moderate': 55, 'weak': 35, 'insufficient': 15}
        s_conf = sl_map.get(sl, 50)
        # 时间跨度加分
        yrs = confidence.get('years', 0)
        if yrs >= 3:
            s_conf = min(95, s_conf + 5)
        elif yrs < 0.5:
            s_conf = max(10, s_conf - 10)
    else:
        s_conf = 30

    # 前 4 个维度参与综合评分，可信度独立展示
    quality_scores = [
        {'name': '策略韧性', 'value': round(min(100, max(0, s_safety)))},
        {'name': '收益质量', 'value': round(min(100, max(0, s_quality)))},
        {'name': '风险控制', 'value': round(min(100, max(0, s_risk)))},
        {'name': '可持续性', 'value': round(min(100, max(0, s_sustain)))},
    ]
    confidence_score = {'name': '可信度', 'value': round(min(100, max(0, s_conf)))}

    # 雷达图仍展示全部 5 个维度
    all_dimensions = quality_scores + [confidence_score]

    # 综合评分仅基于 4 个质量维度（不含可信度）
    avg = round(sum(s['value'] for s in quality_scores) / len(quality_scores))
    if avg >= 75:
        overall_label, overall_color = '优秀', '#059669'
    elif avg >= 60:
        overall_label, overall_color = '良好', '#3b82f6'
    elif avg >= 45:
        overall_label, overall_color = '一般', '#d97706'
    else:
        overall_label, overall_color = '较差', '#dc2626'

    return {
        'dimensions': all_dimensions,
        'average': avg,
        'overall_label': overall_label,
        'overall_color': overall_color,
        'confidence_score': confidence_score,
    }


# ============================== 市场环境适应性 ==============================

# ============================== 市场适应性 — 默认阈值 ==============================

_DEFAULT_MARKET_CFG = {
    'bad_trade_drawdown_sigma': 1.5,   # 均值回归：坏交易回撤阈值 = 均值 + N*σ
    'extreme_drawdown_sigma': 2.5,     # 均值回归：极端风险回撤阈值 = 均值 + N*σ
    'bad_streak_min': 3,               # 趋势/狙击：连续亏损 ≥ N 笔算坏事件
    'extreme_streak_min': 5,           # 趋势/狙击：连续亏损 ≥ N 笔算极端风险
}


def _classify_trades(details, strategy_type, cfg):
    """
    按策略类型对交易进行好/坏分类。
    返回 (good_trades, bad_trades, bad_events, extreme_events, meta_info)
    - good_trades: list of trade dicts (仅趋势/狙击)
    - bad_trades: list of trade dicts (均值回归: 回撤超标; 趋势: 不使用)
    - bad_events: list of {trades, total_pnl, streak_len, ...} (趋势/狙击: 连亏序列)
    - extreme_events: list of extreme risk trade/streak
    - meta_info: 分类相关的元数据
    """
    bd_sigma = cfg.get('bad_trade_drawdown_sigma', 1.5)
    ex_sigma = cfg.get('extreme_drawdown_sigma', 2.5)
    bad_streak_min = cfg.get('bad_streak_min', 3)
    extreme_streak_min = cfg.get('extreme_streak_min', 5)

    is_mean_reversion = (strategy_type == 'mean_reversion')

    if is_mean_reversion:
        # ---- 均值回归：以回撤(max_adv_pct)为标准 ----
        adv_values = [abs(d.get('max_adv_pct', 0)) for d in details]
        if len(adv_values) >= 3:
            adv_mean = float(np.mean(adv_values))
            adv_std = float(np.std(adv_values))
        else:
            adv_mean = float(np.mean(adv_values)) if adv_values else 0
            adv_std = 0

        bad_threshold = adv_mean + bd_sigma * adv_std
        extreme_threshold = adv_mean + ex_sigma * adv_std

        bad_trades = []
        extreme_events = []
        for d in details:
            adv = abs(d.get('max_adv_pct', 0))
            if adv >= extreme_threshold:
                extreme_events.append(dict(d, _adv=adv))
            elif adv >= bad_threshold:
                bad_trades.append(dict(d, _adv=adv))

        meta = {
            'mode': 'drawdown',
            'adv_mean': round(adv_mean, 2),
            'adv_std': round(adv_std, 2),
            'bad_sigma': bd_sigma,
            'extreme_sigma': ex_sigma,
            'bad_threshold': round(bad_threshold, 2),
            'extreme_threshold': round(extreme_threshold, 2),
        }
        return [], bad_trades, [], extreme_events, meta

    else:
        # ---- 趋势捕捉 / 精准狙击 / 低效：好交易 + 连亏序列 ----
        # 好交易 = 盈利单中收益率 > 盈利单平均收益率
        win_trades = [d for d in details if d.get('is_win')]
        if win_trades:
            avg_win_pct = float(np.mean([d['pnl_pct'] for d in win_trades]))
        else:
            avg_win_pct = 0
        good_trades = [d for d in win_trades if d['pnl_pct'] > avg_win_pct]

        # 连续亏损序列检测
        sorted_details = sorted(details, key=lambda d: d.get('entry_time', ''))
        bad_events = []
        extreme_events = []
        streak = []
        for d in sorted_details:
            if not d.get('is_win'):
                streak.append(d)
            else:
                if len(streak) >= bad_streak_min:
                    evt = _build_streak_event(streak)
                    if len(streak) >= extreme_streak_min:
                        extreme_events.append(evt)
                    else:
                        bad_events.append(evt)
                streak = []
        # 处理尾部连亏
        if len(streak) >= bad_streak_min:
            evt = _build_streak_event(streak)
            if len(streak) >= extreme_streak_min:
                extreme_events.append(evt)
            else:
                bad_events.append(evt)

        meta = {
            'mode': 'streak',
            'avg_win_pct': round(avg_win_pct, 4),
            'good_count': len(good_trades),
            'bad_streak_min': bad_streak_min,
            'extreme_streak_min': extreme_streak_min,
        }
        return good_trades, [], bad_events, extreme_events, meta


def _build_streak_event(streak):
    """将一组连续亏损交易构建成一个坏事件。"""
    total_pnl = round(sum(d['total_pnl_usdt'] for d in streak), 2)
    return {
        'streak_len': len(streak),
        'total_pnl': total_pnl,
        'start_entry': str(streak[0].get('entry_time', '')),
        'end_exit': str(streak[-1].get('exit_time', '')),
        'trades': streak,
    }


def _calc_market_adaptation(details, strategy_type, cfg_override=None):
    """
    按策略类型分析不同市场阶段下的表现。
    - 均值回归：按回撤判定坏交易，统计各阶段坏交易占比
    - 趋势/狙击：按好交易(高收益)和连亏序列判定，统计各阶段好交易密度和连亏暴露
    统一使用开仓时间匹配市场阶段。
    """
    if not details:
        return None

    cfg = dict(_DEFAULT_MARKET_CFG)
    if cfg_override:
        cfg.update(cfg_override)

    # 市场数据
    market_data = get_market_history()
    month_phase = {}
    month_data = {}
    for md in market_data:
        month_phase[md['month']] = md['phase']
        month_data[md['month']] = md

    # 好/坏交易分类
    good_trades, bad_trades, bad_events, extreme_events, classify_meta = \
        _classify_trades(details, strategy_type, cfg)

    is_mr = (strategy_type == 'mean_reversion')

    # ---- 按开仓时间将交易归入市场阶段 ----
    phase_all = {}    # phase → [trade, ...]
    uncovered = []
    for d in details:
        entry_t = d.get('entry_time', '')
        if not entry_t:
            continue
        month_key = str(entry_t)[:7]
        phase = month_phase.get(month_key)
        if phase:
            phase_all.setdefault(phase, []).append(d)
        else:
            uncovered.append(d)

    # 好/坏交易也按开仓时间归入阶段
    def _group_by_entry_phase(trade_list):
        groups = {}
        for d in trade_list:
            entry_t = d.get('entry_time', '')
            if not entry_t:
                continue
            mk = str(entry_t)[:7]
            ph = month_phase.get(mk)
            if ph:
                groups.setdefault(ph, []).append(d)
        return groups

    if is_mr:
        bad_by_phase = _group_by_entry_phase(bad_trades)
        good_by_phase = {}
    else:
        good_by_phase = _group_by_entry_phase(good_trades)
        bad_by_phase = {}  # 趋势策略不按单笔分坏交易

    # 连亏序列涉及的阶段统计（趋势策略）
    streak_phase_count = {}  # phase → 涉及的连亏序列数
    if not is_mr:
        for evt in bad_events + extreme_events:
            phases_hit = set()
            for d in evt['trades']:
                et = str(d.get('entry_time', ''))[:7]
                ph = month_phase.get(et)
                if ph:
                    phases_hit.add(ph)
            for ph in phases_hit:
                streak_phase_count[ph] = streak_phase_count.get(ph, 0) + 1

    # ---- 构建各阶段统计 ----
    phase_stats = []
    total_pnl_all = sum(d['total_pnl_usdt'] for d in details)

    for phase_key in PHASE_META:
        trades = phase_all.get(phase_key, [])
        if not trades:
            continue
        n = len(trades)
        wins = [t for t in trades if t.get('is_win')]
        losses = [t for t in trades if not t.get('is_win')]
        win_rate = round(len(wins) / n * 100, 1) if n > 0 else 0
        pnls = [t['total_pnl_usdt'] for t in trades]
        total_pnl = round(sum(pnls), 2)
        avg_pnl = round(total_pnl / n, 2) if n > 0 else 0

        # 收益率指标（pnl_pct 已经是百分比形式，如 14.91 表示 14.91%）
        pnl_pcts = [t.get('pnl_pct', 0) for t in trades]
        total_return_pct = round(sum(pnl_pcts), 2)
        avg_return_pct = round(total_return_pct / n, 2) if n > 0 else 0
        win_pcts = [t.get('pnl_pct', 0) for t in wins]
        loss_pcts = [t.get('pnl_pct', 0) for t in losses]
        avg_win_return_pct = round(sum(win_pcts) / len(win_pcts), 2) if win_pcts else 0
        avg_loss_return_pct = round(sum(loss_pcts) / len(loss_pcts), 2) if loss_pcts else 0

        # 最大浮亏（max_adv_pct 已经是杠杆化后的百分比，负值表示浮亏）
        advs_raw = [t.get('max_adv_pct', 0) for t in trades]
        max_floating_loss = round(min(advs_raw), 2) if advs_raw else 0  # 最大浮亏（最负值）

        # 计算阶段内最大回撤（基于收益率序列的峰谷差）
        cumulative = 0.0
        peak = 0.0
        phase_max_dd = 0.0
        for t in trades:
            cumulative += t.get('pnl_pct', 0)
            if cumulative > peak:
                peak = cumulative
            dd = peak - cumulative
            if dd > phase_max_dd:
                phase_max_dd = dd
        phase_max_dd = round(phase_max_dd, 2)

        # 交易决策笔数统计
        total_num_trades = sum(t.get('num_trades', 1) for t in trades)

        meta = PHASE_META[phase_key]
        stat = {
            'phase': phase_key,
            'label': meta['label'],
            'color': meta['color'],
            'bg': meta['bg'],
            'trade_count': n,
            'total_num_trades': total_num_trades,
            'win_rate': win_rate,
            'total_pnl': total_pnl,
            'avg_pnl': avg_pnl,
            'total_return_pct': total_return_pct,
            'avg_return_pct': avg_return_pct,
            'avg_win_return_pct': avg_win_return_pct,
            'avg_loss_return_pct': avg_loss_return_pct,
            'max_floating_loss': max_floating_loss,
            'max_drawdown': phase_max_dd,
            'sample_sufficient': n >= 5,
        }

        if is_mr:
            # 均值回归特有指标
            bad_n = len(bad_by_phase.get(phase_key, []))
            bad_pct = round(bad_n / n * 100, 1) if n > 0 else 0
            advs = [abs(d.get('max_adv_pct', 0)) for d in trades]
            avg_adv = round(float(np.mean(advs)), 2) if advs else 0
            # 均值回归"好交易" = 回撤在阈值内的交易
            good_n = n - bad_n
            good_pct = round(good_n / n * 100, 1) if n > 0 else 0

            stat.update({
                'bad_count': bad_n,
                'bad_pct': bad_pct,
                'good_count': good_n,
                'good_pct': good_pct,
                'avg_drawdown': avg_adv,
                'streak_count': 0,
                'good_concentration': 0,
            })
        else:
            # 趋势/狙击特有指标
            good_n = len(good_by_phase.get(phase_key, []))
            good_pct = round(good_n / n * 100, 1) if n > 0 else 0
            total_good = len(good_trades) if good_trades else 1
            good_concentration = round(good_n / total_good * 100, 1) if total_good > 0 else 0
            streak_n = streak_phase_count.get(phase_key, 0)
            # 趋势策略"坏交易" = 参与连亏序列的交易（按阶段统计笔数）
            bad_trades_in_phase = 0
            for evt in bad_events + extreme_events:
                for d in evt['trades']:
                    et = str(d.get('entry_time', ''))[:7]
                    if month_phase.get(et) == phase_key:
                        bad_trades_in_phase += 1
            bad_pct = round(bad_trades_in_phase / n * 100, 1) if n > 0 else 0

            stat.update({
                'good_count': good_n,
                'good_pct': good_pct,
                'good_concentration': good_concentration,
                'streak_count': streak_n,
                'bad_count': bad_trades_in_phase,
                'bad_pct': bad_pct,
            })

        phase_stats.append(stat)

    # ---- 极端风险事件溯源 ----
    extreme_risk = _build_extreme_risk_events(
        extreme_events, is_mr, month_phase, month_data, classify_meta
    )

    uncov = len(uncovered)

    return {
        'strategy_type': strategy_type,
        'is_mean_reversion': is_mr,
        'classify_meta': classify_meta,
        'phases': phase_stats,
        'extreme_risk': extreme_risk,
        'uncovered_count': uncov,
        'total_trades': len(details),
    }



def _build_extreme_risk_events(extreme_events, is_mr, month_phase, month_data, classify_meta):
    """
    构建极端风险事件列表，每个事件关联时间窗口内的历史事件标签。
    """
    if not extreme_events:
        return {'has_events': False, 'events': [], 'summary': '未检测到极端风险事件。'}

    results = []
    for evt in extreme_events:
        if is_mr:
            # 均值回归极端事件：单笔交易
            entry_t = str(evt.get('entry_time', ''))
            exit_t = str(evt.get('exit_time', ''))
            pnl = round(evt['total_pnl_usdt'], 2)
            adv = round(evt.get('_adv', abs(evt.get('max_adv_pct', 0))), 2)
            pnl_word = '亏损' if pnl < 0 else '盈利'
            event_label = f'单笔回撤 {adv}%，{pnl_word} {pnl:+.2f} U'
            window_start = _month_offset(entry_t[:7], -1)
            window_end = exit_t[:7]
        else:
            # 趋势策略极端事件：连亏序列
            entry_t = evt['start_entry']
            exit_t = evt['end_exit']
            pnl = evt['total_pnl']
            event_label = f'连续亏损 {evt["streak_len"]} 笔，累计 {pnl:+.2f} U'
            window_start = _month_offset(entry_t[:7], -1)
            window_end = exit_t[:7]

        # 识别事件所处的市场环境
        entry_month = entry_t[:7] if len(entry_t) >= 7 else ''
        entry_phase_key = month_phase.get(entry_month, '')
        entry_phase_info = PHASE_META.get(entry_phase_key, {})
        entry_phase_label = entry_phase_info.get('label', '未知')
        entry_phase_color = entry_phase_info.get('color', '#9ca3af')

        # 收集时间窗口内的历史事件标签
        event_tags = []
        m = window_start
        while m <= window_end:
            md = month_data.get(m)
            if md and md.get('events'):
                for tag in md['events']:
                    if tag not in event_tags:
                        event_tags.append(tag)
            m = _next_month(m)

        results.append({
            'entry_time': entry_t[:10] if len(entry_t) >= 10 else entry_t,
            'exit_time': exit_t[:10] if len(exit_t) >= 10 else exit_t,
            'label': event_label,
            'pnl': pnl,
            'phase_label': entry_phase_label,
            'phase_color': entry_phase_color,
            'event_tags': event_tags,
        })

    # 总结
    n = len(results)
    if n == 1:
        summary = f'检测到 1 次极端风险事件。'
    else:
        summary = f'检测到 {n} 次极端风险事件。'

    # 判断是否与黑天鹅相关
    tag_count = sum(len(e['event_tags']) for e in results)
    if tag_count > 0:
        summary += ' 以下事件期间均有重大市场事件发生，建议建立极端行情应急机制。'

    return {'has_events': True, 'events': results, 'summary': summary}


def _month_offset(month_str, offset):
    """将 'YYYY-MM' 偏移 N 个月。"""
    try:
        y, m = int(month_str[:4]), int(month_str[5:7])
        m += offset
        while m < 1:
            m += 12
            y -= 1
        while m > 12:
            m -= 12
            y += 1
        return f'{y:04d}-{m:02d}'
    except (ValueError, IndexError):
        return month_str


def _next_month(month_str):
    """返回下一个月 'YYYY-MM'。"""
    return _month_offset(month_str, 1)


# ============================== 失败模式 ==============================

def _calc_failure_modes(decisions, metrics):
    """
    计算策略的失败模式标签。
    输出自然语言列表（如 ["单笔巨亏", "连续止损"]），附判定依据。
    """
    if not decisions or not metrics:
        return {'labels': [], 'details': {}}

    labels = []
    details = {}

    # 止损锐度：max(|loss|) / median(|loss|)
    loss_pcts = [abs(d.get('pnl_pct_capital', 0))
                 for d in decisions if d.get('pnl_pct_capital', 0) < 0]
    if loss_pcts:
        median_loss = float(np.median(loss_pcts))
        max_loss = max(loss_pcts)
        sharpness = max_loss / median_loss if median_loss > 0 else 0
    else:
        sharpness = 0

    # 亏损聚集度：sum(>=3连亏串中笔数) / total_losses
    streaks = []
    current = 0
    for d in decisions:
        if d.get('pnl_pct_capital', 0) < 0:
            current += 1
        else:
            if current >= 3:
                streaks.append(current)
            current = 0
    if current >= 3:
        streaks.append(current)
    total_losses = len(loss_pcts)
    clustering = sum(streaks) / total_losses * 100 if total_losses > 0 else 0

    # 盈亏比
    plr = metrics.get('profit_loss_ratio', 1)

    # 极端 MAE 存活率
    mae_vals = [d.get('max_adv_pct', 0) for d in decisions if d.get('max_adv_pct') is not None]
    if mae_vals:
        p10 = float(np.percentile(mae_vals, 10))
        extreme_mae = [d for d in decisions if (d.get('max_adv_pct') or 0) <= p10]
        survival = sum(1 for d in extreme_mae if d.get('pnl_pct_capital', 0) > 0) / len(extreme_mae) if extreme_mae else 0
    else:
        survival = 0

    # 判定
    if sharpness > 20:
        labels.append('单笔巨亏')
        details['单笔巨亏'] = f'止损锐度 {sharpness:.1f}（max/median > 20）'
    if clustering > 30:
        labels.append('连续止损')
        details['连续止损'] = f'亏损聚集度 {clustering:.1f}%（≥3连亏占比 > 30%）'
    if plr < 0.3 and survival > 0.5:
        if '单笔巨亏' not in labels:
            labels.append('单笔巨亏')
        labels.append('累积中等亏损')
        details['累积中等亏损'] = f'PLR={plr:.2f} + 极端MAE存活率={survival:.0%}'
    if not labels:
        labels.append('累积中等亏损')
        details['累积中等亏损'] = '无显著单笔巨亏或连续止损风险'

    return {
        'labels': labels,
        'details': details,
        'metrics': {
            'sharpness': round(sharpness, 1),
            'clustering_pct': round(clustering, 1),
        },
    }


# ============================== 行为统计 ==============================

def _calc_behavioral_stats(decisions, metrics):
    """
    计算关键行为统计：止损锐度、MAE 容忍度、极端 MAE 存活率、
    保本出场率、持仓时间比、亏损聚集度、亏损后恢复胜率。
    """
    if not decisions or not metrics:
        return None

    loss_pcts = [abs(d.get('pnl_pct_capital', 0))
                 for d in decisions if d.get('pnl_pct_capital', 0) < 0]

    # 止损锐度
    if loss_pcts:
        median_loss = float(np.median(loss_pcts))
        sharpness = max(loss_pcts) / median_loss if median_loss > 0 else 0
    else:
        sharpness = 0

    # MAE 容忍度（分位数）
    mae_vals = [abs(d.get('max_adv_pct', 0))
                for d in decisions if (d.get('max_adv_pct') or 0) < 0]
    if mae_vals:
        mae_tolerance = {
            'p50': round(float(np.percentile(mae_vals, 50)), 2),
            'p10': round(float(np.percentile(mae_vals, 10)), 2),
            'p5': round(float(np.percentile(mae_vals, 5)), 2),
        }
    else:
        mae_tolerance = {'p50': 0, 'p10': 0, 'p5': 0}

    # 极端 MAE 存活率
    all_mae = [d.get('max_adv_pct', 0) for d in decisions if d.get('max_adv_pct') is not None]
    if all_mae:
        p10 = float(np.percentile(all_mae, 10))
        extreme = [d for d in decisions if (d.get('max_adv_pct') or 0) <= p10]
        survival_rate = sum(1 for d in extreme if d.get('pnl_pct_capital', 0) > 0) / len(extreme) if extreme else 0
    else:
        survival_rate = 0

    # 保本出场率：count(loss<0.5%) / total_losses
    near_zero = sum(1 for p in loss_pcts if p < 0.5)
    breakeven_rate = near_zero / len(loss_pcts) if loss_pcts else 0

    # 持仓时间比：avg_loss_hold / avg_win_hold
    win_hours, loss_hours = [], []
    for d in decisions:
        dur = d.get('holding_duration')
        if dur and hasattr(dur, 'total_seconds'):
            h = dur.total_seconds() / 3600
            if d.get('pnl_pct_capital', 0) > 0:
                win_hours.append(h)
            elif d.get('pnl_pct_capital', 0) < 0:
                loss_hours.append(h)
    avg_win_h = sum(win_hours) / len(win_hours) if win_hours else 1
    avg_loss_h = sum(loss_hours) / len(loss_hours) if loss_hours else 1
    hold_ratio = avg_loss_h / avg_win_h if avg_win_h > 0 else 1

    # 亏损聚集度
    streaks = []
    current = 0
    for d in decisions:
        if d.get('pnl_pct_capital', 0) < 0:
            current += 1
        else:
            if current >= 3:
                streaks.append(current)
            current = 0
    if current >= 3:
        streaks.append(current)
    clustering = sum(streaks) / len(loss_pcts) * 100 if loss_pcts else 0

    # 亏损后恢复胜率
    recovery_wins = 0
    total_losses_for_recovery = 0
    for i, d in enumerate(decisions):
        if d.get('pnl_pct_capital', 0) < 0 and i + 1 < len(decisions):
            total_losses_for_recovery += 1
            if decisions[i + 1].get('pnl_pct_capital', 0) > 0:
                recovery_wins += 1
    recovery_rate = recovery_wins / total_losses_for_recovery if total_losses_for_recovery > 0 else 0

    return {
        'sharpness': round(sharpness, 1),
        'mae_tolerance': mae_tolerance,
        'extreme_mae_survival': round(survival_rate * 100, 1),
        'breakeven_exit_rate': round(breakeven_rate * 100, 1),
        'hold_time_ratio': round(hold_ratio, 2),
        'loss_clustering_pct': round(clustering, 1),
        'recovery_win_rate': round(recovery_rate * 100, 1),
    }
