"""
ABCD 配置验证器 — 穷举 slot 组合 + 仓位比例，批量回测
=====================================================

目标：找「稳健」而非「最优」的配置——单调性成立、敏感度低、逐年稳定。

维度 1：Slot 组合（A/C/D 各从 big_loss/streak/并集/不配置 中选）
维度 2：仓位比例网格（A: 110-150 / B: 固定100 / C: 60-90 / D: 30-70）
"""

import itertools
import logging
import os
from typing import Dict, List

from config import TRADE_LISTS_DIR
from core.cache import cached_parse
from core.metrics import identify_decisions, calculate_metrics
from core.regression_engine import load_regression_abcd
from core.regime_trade_analyzer import apply_rebalance_to_decisions
from core.data_io import get_strategy

logger = logging.getLogger('greyfog.abcd_validator')

# ── 默认参数 ──

DEFAULT_POSITIONS = {'A': 130, 'B': 100, 'C': 80, 'D': 50}

POSITION_GRID_A = [110, 120, 130, 140, 150]
POSITION_GRID_C = [60, 70, 80, 90]
POSITION_GRID_D = [30, 40, 50, 60, 70]


# ═══════════════════════════════════════
# 核心计算函数
# ═══════════════════════════════════════

def compute_composite_dry_run(mode_results: dict,
                              slots_config: dict) -> Dict[str, str]:
    """从 slot 配置生成 composite trade_states，不写文件。

    与 save_composite_config() 的合并逻辑完全一致。
    返回 {decision_id: state_id}。
    """
    # 收集所有 decision_id
    all_dids = set()
    for mode_data in mode_results.values():
        all_dids.update(mode_data.get('trade_states', {}).keys())

    # 合并 trade_states：D > C > A > B
    composite_ts = {}
    priority_order = ['D', 'C', 'A']

    for did in all_dids:
        assigned = 'B'
        for slot_id in priority_order:
            slot = slots_config.get(slot_id)
            if not slot or not slot.get('sources'):
                continue
            for src in slot['sources']:
                src_mode = src.get('mode', '')
                src_state = src.get('state', '')
                mr = mode_results.get(src_mode, {})
                ts = mr.get('trade_states', {})
                if ts.get(did) == src_state:
                    assigned = slot_id
                    break
            if assigned != 'B':
                break
        composite_ts[did] = assigned

    return composite_ts


def generate_slot_combinations() -> List[dict]:
    """生成所有 A/C/D slot 组合。

    每个 slot 有 4 种选择：big_loss.X / streak.X / 并集 / 不配置。
    B 固定不配置（fallback）。
    """
    def _slot_options(state_id: str):
        return [
            None,  # 不配置 → 回落 B
            {'sources': [{'mode': 'big_loss', 'state': state_id}]},
            {'sources': [{'mode': 'streak', 'state': state_id}]},
            {'sources': [
                {'mode': 'big_loss', 'state': state_id},
                {'mode': 'streak', 'state': state_id},
            ]},
        ]

    combos = []
    for a_opt, c_opt, d_opt in itertools.product(
        _slot_options('A'), _slot_options('C'), _slot_options('D')
    ):
        slots = {'B': {'sources': []}}
        if a_opt:
            slots['A'] = a_opt
        if c_opt:
            slots['C'] = c_opt
        if d_opt:
            slots['D'] = d_opt
        combos.append(slots)

    return combos


def generate_position_grid() -> List[Dict[str, int]]:
    """生成仓位比例网格。B 固定 100。"""
    grid = []
    for a, c, d in itertools.product(POSITION_GRID_A, POSITION_GRID_C, POSITION_GRID_D):
        grid.append({'A': a, 'B': 100, 'C': c, 'D': d})
    return grid


def _build_adjustments(trade_states: dict,
                       positions: Dict[str, int]) -> dict:
    """从 trade_states + 仓位比例构建 adjustments dict。"""
    adjustments = {}
    for did, state in trade_states.items():
        adjustments[did] = {
            'position_pct': positions.get(state, 100),
            'scenario': 'abcd_validate',
            'signal_type': state,
        }
    return adjustments


def _extract_key_metrics(metrics: dict) -> dict:
    """从 calculate_metrics 结果中提取验证关键指标。"""
    return {
        'total_return_pct': metrics.get('total_return_pct', 0),
        'max_drawdown_pct': metrics.get('max_drawdown_pct', 0),
        'sharpe_ratio': metrics.get('sharpe_ratio', 0),
        'calmar_ratio': metrics.get('calmar_ratio', 0),
        'max_consecutive_losses': metrics.get('max_consecutive_losses', 0),
        'max_single_loss_pct': metrics.get('max_single_loss_pct', 0),
        'win_rate': metrics.get('win_rate', 0),
    }


def _slot_label(slots_config: dict) -> str:
    """生成 slot 组合的可读标签。"""
    parts = []
    for sid in ['A', 'C', 'D']:
        slot = slots_config.get(sid)
        if not slot or not slot.get('sources'):
            parts.append(f'{sid}:空')
            continue
        sources = slot['sources']
        if len(sources) == 2:
            parts.append(f'{sid}:并集')
        else:
            s = sources[0]
            mode_label = '大亏' if s['mode'] == 'big_loss' else '连亏'
            parts.append(f'{sid}:{mode_label}')
    return ' | '.join(parts)


def _count_distribution(trade_states: dict) -> dict:
    """统计 ABCD 分布计数。"""
    dist = {'A': 0, 'B': 0, 'C': 0, 'D': 0}
    for s in trade_states.values():
        dist[s] = dist.get(s, 0) + 1
    return dist


# ═══════════════════════════════════════
# 稳健性检验
# ═══════════════════════════════════════

def _check_monotonicity(decisions: list, trade_states: dict) -> dict:
    """逐年检查 avg_pnl A > B > C > D 是否成立。"""
    # 按年分组
    dec_map = {}
    for d in decisions:
        did = str(d.get('decision_id', ''))
        dec_map[did] = d

    yearly = {}
    for did, state in trade_states.items():
        d = dec_map.get(did)
        if not d:
            continue
        # 提取年份
        entry = d.get('entry_time', '')
        year = str(entry)[:4] if entry else 'unknown'
        if year not in yearly:
            yearly[year] = {'A': [], 'B': [], 'C': [], 'D': []}
        yearly[year][state].append(d.get('pnl_pct', 0))

    results = []
    reversals = 0
    for year in sorted(yearly.keys()):
        avgs = {}
        for sid in ['A', 'B', 'C', 'D']:
            vals = yearly[year][sid]
            avgs[sid] = round(sum(vals) / len(vals), 3) if vals else None

        # 检查单调性（忽略 None）
        valid = [(sid, avgs[sid]) for sid in ['A', 'B', 'C', 'D'] if avgs[sid] is not None]
        is_monotonic = all(valid[i][1] >= valid[i + 1][1] for i in range(len(valid) - 1))
        if not is_monotonic:
            reversals += 1

        results.append({
            'year': year,
            'avg_pnl': avgs,
            'is_monotonic': is_monotonic,
        })

    return {
        'yearly': results,
        'total_years': len(results),
        'reversal_count': reversals,
        'reversal_rate': round(reversals / len(results) * 100, 1) if results else 0,
    }


def _check_sensitivity(decisions: list, init_cap: float, leverage: float,
                       trade_states: dict, base_positions: dict) -> dict:
    """敏感度检验：各状态仓位 ±10%，计算 calmar 变化率。"""
    # 基准 calmar
    adj = _build_adjustments(trade_states, base_positions)
    rb = apply_rebalance_to_decisions(decisions, adj)
    base_m = calculate_metrics(rb, init_cap, leverage)
    base_calmar = base_m.get('calmar_ratio', 0)

    perturbations = []
    for sid in ['A', 'C', 'D']:
        base_val = base_positions[sid]
        for delta in [-10, 10]:
            perturbed = dict(base_positions)
            perturbed[sid] = base_val + delta
            adj_p = _build_adjustments(trade_states, perturbed)
            rb_p = apply_rebalance_to_decisions(decisions, adj_p)
            m_p = calculate_metrics(rb_p, init_cap, leverage)
            calmar_p = m_p.get('calmar_ratio', 0)
            change_pct = abs(calmar_p - base_calmar) / abs(base_calmar) * 100 if base_calmar else 0
            perturbations.append({
                'state': sid,
                'delta': delta,
                'new_value': perturbed[sid],
                'calmar': round(calmar_p, 4),
                'change_pct': round(change_pct, 1),
                'is_fragile': bool(change_pct > 20),
            })

    fragile_count = sum(1 for p in perturbations if p['is_fragile'])
    return {
        'base_calmar': round(base_calmar, 4),
        'perturbations': perturbations,
        'fragile_count': fragile_count,
        'is_robust': fragile_count == 0,
    }


def _check_yearly_concentration(decisions: list, init_cap: float,
                                leverage: float,
                                trade_states: dict,
                                positions: dict) -> dict:
    """逐年贡献分析：某配置的优势是否集中在 1-2 年。"""
    dec_map = {}
    for d in decisions:
        dec_map[str(d.get('decision_id', ''))] = d

    # 按年分组
    yearly_pnl = {}
    for did, state in trade_states.items():
        d = dec_map.get(did)
        if not d:
            continue
        entry = d.get('entry_time', '')
        year = str(entry)[:4] if entry else 'unknown'
        pnl = d.get('pnl_pct', 0)
        multiplier = positions.get(state, 100) / 100.0
        adjusted_pnl = pnl * multiplier
        if year not in yearly_pnl:
            yearly_pnl[year] = 0
        yearly_pnl[year] += adjusted_pnl

    total = sum(yearly_pnl.values())
    contributions = []
    for year in sorted(yearly_pnl.keys()):
        pnl = yearly_pnl[year]
        pct = round(pnl / total * 100, 1) if total else 0
        contributions.append({'year': year, 'pnl': round(pnl, 2), 'contribution_pct': pct})

    # 集中度：前 2 年贡献占比
    sorted_by_abs = sorted(contributions, key=lambda x: abs(x['contribution_pct']), reverse=True)
    top2_pct = sum(abs(c['contribution_pct']) for c in sorted_by_abs[:2])
    is_concentrated = bool(top2_pct > 70)

    return {
        'yearly': contributions,
        'top2_concentration_pct': round(float(top2_pct), 1),
        'is_concentrated': is_concentrated,
    }


# ═══════════════════════════════════════
# 主入口
# ═══════════════════════════════════════

def run_validation(strategy_id: int, group_name: str,
                   top_n: int = 10) -> dict:
    """运行 ABCD 配置验证。

    Returns:
        {
            slot_results: [...],      # 维度 1 按 calmar 排序
            position_results: [...],  # 维度 2 按 calmar 排序
            robustness: {...},        # Top 5 稳健性
            current_config: {...},    # 当前配置排名和指标
            original_metrics: {...},  # 未调仓的原始指标
        }
    """
    # 加载策略和交易数据
    strategy = get_strategy(strategy_id)
    if not strategy:
        raise ValueError(f'策略 {strategy_id} 不存在')

    filepath = os.path.join(TRADE_LISTS_DIR, strategy.get('trade_list_file', ''))
    if not os.path.exists(filepath):
        raise ValueError(f'交易清单文件不存在: {filepath}')

    df = cached_parse(filepath)
    all_decisions = identify_decisions(df)
    if not all_decisions:
        raise ValueError('无交易决策')

    init_cap = strategy['initial_capital']
    lev = strategy['leverage']

    # 加载 ABCD 持久化数据
    abcd_data = load_regression_abcd(strategy_id)
    if not abcd_data or group_name not in abcd_data.get('groups', {}):
        raise ValueError(f'分析组 {group_name} 无 ABCD 数据')

    gd = abcd_data['groups'][group_name]
    mode_results = gd.get('mode_results', {})

    # 过滤只属于该分析组的 decisions
    all_dids_in_group = set()
    for md in mode_results.values():
        all_dids_in_group.update(md.get('trade_states', {}).keys())
    group_decisions = [d for d in all_decisions
                       if str(d.get('decision_id', '')) in all_dids_in_group]

    if not group_decisions:
        raise ValueError(f'分析组 {group_name} 无匹配的决策')

    # 原始指标（未调仓）
    orig_metrics = calculate_metrics(group_decisions, init_cap, lev)

    logger.info(f'ABCD 验证: strategy={strategy_id} group={group_name} '
                f'decisions={len(group_decisions)}')

    # ── 维度 1：穷举 slot 组合 ──
    slot_combos = generate_slot_combinations()
    slot_results = []

    for slots in slot_combos:
        ts = compute_composite_dry_run(mode_results, slots)
        adj = _build_adjustments(ts, DEFAULT_POSITIONS)
        rb = apply_rebalance_to_decisions(group_decisions, adj)
        m = calculate_metrics(rb, init_cap, lev)
        slot_results.append({
            'slots': slots,
            'label': _slot_label(slots),
            'distribution': _count_distribution(ts),
            'metrics': _extract_key_metrics(m),
            'trade_states': ts,  # 保留用于后续分析
        })

    # 按 calmar 排序
    slot_results.sort(key=lambda x: x['metrics']['calmar_ratio'], reverse=True)

    # 标记排名
    for i, r in enumerate(slot_results):
        r['rank'] = i + 1

    logger.info(f'  维度 1 完成: {len(slot_results)} 种 slot 组合')

    # ── 维度 2：锁定 Top 1 slot，穷举仓位比例 ──
    best_slot = slot_results[0]
    best_ts = best_slot['trade_states']
    pos_grid = generate_position_grid()
    position_results = []

    for pos in pos_grid:
        adj = _build_adjustments(best_ts, pos)
        rb = apply_rebalance_to_decisions(group_decisions, adj)
        m = calculate_metrics(rb, init_cap, lev)
        position_results.append({
            'positions': pos,
            'label': f"A:{pos['A']} B:100 C:{pos['C']} D:{pos['D']}",
            'metrics': _extract_key_metrics(m),
        })

    position_results.sort(key=lambda x: x['metrics']['calmar_ratio'], reverse=True)
    for i, r in enumerate(position_results):
        r['rank'] = i + 1

    logger.info(f'  维度 2 完成: {len(position_results)} 种仓位组合')

    # ── 当前配置在排名中的位置 ──
    current_cc = gd.get('composite_config')
    current_rank_slot = None
    current_rank_pos = None

    if current_cc:
        current_slots = current_cc.get('slots', {})
        current_label = _slot_label(current_slots)
        for r in slot_results:
            if r['label'] == current_label:
                current_rank_slot = r['rank']
                break

    # ── 稳健性检验 Top 5 ──
    robustness = []
    for r in slot_results[:min(5, len(slot_results))]:
        ts = r['trade_states']
        mono = _check_monotonicity(group_decisions, ts)
        sens = _check_sensitivity(group_decisions, init_cap, lev,
                                  ts, DEFAULT_POSITIONS)
        conc = _check_yearly_concentration(group_decisions, init_cap, lev,
                                           ts, DEFAULT_POSITIONS)
        robustness.append({
            'rank': r['rank'],
            'label': r['label'],
            'metrics': r['metrics'],
            'monotonicity': mono,
            'sensitivity': sens,
            'yearly_concentration': conc,
        })

    logger.info(f'  稳健性检验完成: Top {len(robustness)}')

    # 清理 trade_states（太大不返回）
    for r in slot_results:
        r.pop('trade_states', None)

    return {
        'strategy_id': strategy_id,
        'group_name': group_name,
        'total_decisions': len(group_decisions),
        'original_metrics': _extract_key_metrics(orig_metrics),
        'slot_results': slot_results[:top_n],
        'slot_total': len(slot_results),
        'best_slot_label': best_slot['label'],
        'position_results': position_results[:top_n],
        'position_total': len(position_results),
        'robustness': robustness,
        'current_rank_slot': current_rank_slot,
    }
