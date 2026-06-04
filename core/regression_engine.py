"""
回归分析引擎 — 策略敏感度分析
=========================================

核心功能：
  1. 统计基线驱动配置：根据交易数据自动选择分析维度和阈值
  2. 结果类型标注：巨亏 / 高浮亏 / 连亏起始 / 大赢家 / 大赢家干旱
  3. 多时间框架 T-1 匹配：为每笔交易匹配多个 TF 的 22 个指标快照
  4. Layer 1 相关性矩阵：22 特征 × N 时间框架 × M 子策略
  5. Layer 2 分桶分析：对显著指标做条件概率深度分析
  6. 智能洞察生成
  7. 可靠性诊断：BH FDR 校正 + 样本量 + walk-forward 关联（标注模式，不过滤）

输入：交易决策列表 + 指标统计
输出：敏感度矩阵 + 关键发现
"""

import json
import os
from datetime import datetime

import numpy as np
import pandas as pd
from typing import Dict, List, Optional, Tuple
from collections import defaultdict
from math import erfc, sqrt
import bisect
import logging

from core.indicator_engine import (
    compute_regression_features,
    REGRESSION_FEATURES,
)
from core.kline_cache import query_candles

logger = logging.getLogger('greyfog.regression_engine')


# ════════════════════════════════════════
# 常量
# ════════════════════════════════════════

# 策略操作 TF → 分析 TFs
TIMEFRAME_MAP = {
    '5m':  ['1H', '4H', '1D'],
    '15m': ['1H', '4H', '1D'],
    '1H':  ['1H', '4H', '1D'],
    '4H':  ['4H', '1D', '1W'],
    '1D':  ['1D', '1W'],
}

# 相关性显著性阈值
SIGNIFICANCE_P = 0.05
SIGNIFICANCE_MIN_CORR = 0.10
MIN_SAMPLE_SIZE = 30

# 分桶分析中"显著偏离"的倍数阈值
DEVIATION_THRESHOLD = 2.0

# 结果类型最低事件数（低于此数时分桶分析不具统计意义）
MIN_OUTCOME_EVENTS = 5


# ════════════════════════════════════════
# 工具函数
# ════════════════════════════════════════

def _select_timeframes(strategy_tf: str) -> List[str]:
    """根据策略操作时间框架选择分析 TFs"""
    return TIMEFRAME_MAP.get(strategy_tf, ['1H', '4H', '1D'])


def _get_entry_ts(d: dict) -> Optional[int]:
    """从决策中提取入场时间戳（毫秒）。使用 core.utils.dt_to_utc_ms 统一转换。"""
    from core.utils import dt_to_utc_ms
    entry = d.get('entry_time')
    if entry is None:
        return None
    result = dt_to_utc_ms(entry)
    return result if result != 0 else None


def _spearman_corr(x_vals: list, y_vals: list) -> Tuple[float, float]:
    """
    Spearman 等级相关系数 + p-value（无 scipy 依赖）。
    使用 t 分布的正态近似（n > 30 时精度足够）。
    """
    x = pd.Series(x_vals, dtype=float)
    y = pd.Series(y_vals, dtype=float)

    mask = x.notna() & y.notna()
    x, y = x[mask], y[mask]
    n = len(x)

    if n < 10:
        return np.nan, 1.0

    corr = x.rank().corr(y.rank())
    if np.isnan(corr):
        return np.nan, 1.0
    if abs(corr) >= 0.9999:
        return float(corr), 0.0

    # t-test → 正态近似 p-value
    t_stat = corr * sqrt((n - 2) / (1 - corr ** 2))
    p_value = erfc(abs(t_stat) / sqrt(2))  # 双尾

    return float(corr), float(p_value)


# ════════════════════════════════════════
# Block 0：数据准备层（缓存 + 统一入口）
# ════════════════════════════════════════

# 策略级缓存（进程内），key = "block0_{strategy_id}_{data_hash}"
_block0_cache: Dict[str, dict] = {}

# 回归分析结果缓存（进程内），key = "regression_{strategy_id}"
# 供调仓页面读取双树 ABCD 结果，避免重复训练
_regression_result_cache: Dict[str, dict] = {}


def get_cached_regression_result(strategy_id: int) -> Optional[dict]:
    """读取回归分析结果缓存（供调仓页面使用）。"""
    return _regression_result_cache.get(f"regression_{strategy_id}")


def clear_regression_result_cache(strategy_id: int = None):
    """清除回归分析结果缓存。strategy_id=None 时清除全部。"""
    if strategy_id is None:
        _regression_result_cache.clear()
    else:
        _regression_result_cache.pop(f"regression_{strategy_id}", None)


# ── ABCD 结果持久化（按分析组累积） ──

def _abcd_file_path(strategy_id: int) -> str:
    from config import REGRESSION_ABCD_DIR
    return os.path.join(REGRESSION_ABCD_DIR, f"{strategy_id}.json")


def save_regression_abcd(strategy_id: int, group_name: str, market_state: dict):
    """将当前分析组的 ABCD 结果追加/更新到持久化文件。

    只提取 ABCD 相关字段，不存相关矩阵等大体积产物。
    """
    filepath = _abcd_file_path(strategy_id)

    # 读取已有数据
    existing = {}
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                existing = json.load(f)
        except (json.JSONDecodeError, OSError):
            existing = {}

    if 'groups' not in existing:
        existing['groups'] = {}
    existing['strategy_id'] = strategy_id

    # 提取当前组的 ABCD 数据
    existing['groups'][group_name] = {
        'mode_results': market_state.get('mode_results', {}),
        'danger_tree': market_state.get('danger_tree', {}),
        'opportunity_tree': market_state.get('opportunity_tree', {}),
        'danger_trees': market_state.get('danger_trees', {}),
        'feature_ranking': market_state.get('feature_ranking', []),
        'total_trades': market_state.get('total_trades', 0),
        'outcome_stats': market_state.get('outcome_stats', {}),
        'active_danger_mode': market_state.get('active_danger_mode', 'big_loss'),
        'analyzed_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
    }
    existing['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M')

    # 写回（原子写入：先写临时文件再 rename）
    tmp_path = filepath + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, filepath)

    logger.info(f"ABCD 持久化: strategy={strategy_id} group={group_name} "
                f"→ {filepath}")


def load_regression_abcd(strategy_id: int) -> Optional[dict]:
    """读取持久化的所有分析组 ABCD 结果。"""
    filepath = _abcd_file_path(strategy_id)
    if not os.path.exists(filepath):
        return None
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def clear_regression_abcd(strategy_id: int, group_name: str = None):
    """清除持久化的 ABCD 结果。group_name=None 时删除整个文件。"""
    filepath = _abcd_file_path(strategy_id)
    if not os.path.exists(filepath):
        return
    if group_name is None:
        os.remove(filepath)
        return
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            data = json.load(f)
        data.get('groups', {}).pop(group_name, None)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except (json.JSONDecodeError, OSError):
        pass


# ── 综合模式 ABCD（跨 mode 拼合） ──

def save_composite_config(strategy_id: int, group_name: str,
                          slots_config: dict,
                          decisions: list = None) -> dict:
    """保存综合模式配置并计算合并后的 trade_states + 统计。

    slots_config: {"A": {"sources": [{"mode":"big_loss","state":"A"}]}, ...}
    decisions: 决策列表，用于计算统计指标（可选）

    返回 composite_config dict。
    """
    data = load_regression_abcd(strategy_id)
    if not data or group_name not in data.get('groups', {}):
        raise ValueError(f'分析组 {group_name} 不存在')

    gd = data['groups'][group_name]
    mode_results = gd.get('mode_results', {})

    # 收集所有 decision_id
    all_dids = set()
    for mode_data in mode_results.values():
        all_dids.update(mode_data.get('trade_states', {}).keys())

    # 预计算公式匹配的 decision_id 集合
    formula_match_cache = {}  # formula_id -> set(did)
    _formula_sources_exist = any(
        src.get('type') == 'formula'
        for slot in slots_config.values()
        for src in (slot.get('sources') or [])
    )
    if _formula_sources_exist:
        from core.formula_engine import get_all_formulas, evaluate_formula
        all_formulas = {f['formula_id']: f for f in get_all_formulas()}
        cached_reg = get_cached_regression_result(strategy_id)
        matched_decisions = cached_reg.get('matched_decisions', []) if cached_reg else []
        # 建 decision_id → tf_features 索引
        did_features = {}
        for d in matched_decisions:
            did_str = str(d.get('decision_id', ''))
            did_features[did_str] = d.get('_tf_features', {})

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
                if src.get('type') == 'formula':
                    # 公式来源：用 evaluate_formula 判断
                    fid = src.get('formula_id', '')
                    if fid not in formula_match_cache:
                        formula = all_formulas.get(fid)
                        matched_set = set()
                        if formula:
                            for d_id, tf_feats in did_features.items():
                                if evaluate_formula(formula, tf_feats):
                                    matched_set.add(d_id)
                        formula_match_cache[fid] = matched_set
                    if did in formula_match_cache[fid]:
                        assigned = slot_id
                        break
                else:
                    # 模式来源（向后兼容）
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

    # 计算统计指标
    state_stats = {}
    if decisions:
        # 建决策 PnL 索引
        dec_map = {}
        for d in decisions:
            did_str = str(d.get('decision_id', ''))
            dec_map[did_str] = d

        # 预计算每个 slot 的危险标签并集：
        # 一笔交易属于某 slot 的危险，当且仅当它在该 slot 的某个来源模式里被标记为 y_d==1
        slot_danger_dids = {sid: set() for sid in ['A', 'B', 'C', 'D']}
        for slot_id, slot in slots_config.items():
            for src in (slot.get('sources') or []):
                src_mode = src.get('mode', '')
                src_state = src.get('state', '')
                src_ts = mode_results.get(src_mode, {}).get('trade_states', {})
                src_danger = mode_results.get(src_mode, {}).get('danger_labels', {})
                for did, state in src_ts.items():
                    if state == src_state and src_danger.get(did, False):
                        slot_danger_dids[slot_id].add(did)

        for sid in ['A', 'B', 'C', 'D']:
            dids_in_state = [did for did, s in composite_ts.items() if s == sid]
            count = len(dids_in_state)
            if count == 0:
                state_stats[sid] = {'count': 0, 'win_rate': 0,
                                    'avg_pnl': 0, 'total_pnl': 0,
                                    'actual_danger_count': 0}
                continue
            wins = 0
            total_pnl = 0.0
            danger_count = 0
            for did in dids_in_state:
                d = dec_map.get(did)
                if not d:
                    continue
                pnl = d.get('pnl_pct', 0)
                total_pnl += pnl
                if pnl > 0:
                    wins += 1
                if did in slot_danger_dids[sid]:
                    danger_count += 1
            state_stats[sid] = {
                'count': count,
                'win_rate': round(wins / count * 100, 1) if count else 0,
                'avg_pnl': round(total_pnl / count, 3) if count else 0,
                'total_pnl': round(total_pnl, 2),
                'actual_danger_count': danger_count,
            }
    else:
        # 无决策数据时仅统计计数
        for sid in ['A', 'B', 'C', 'D']:
            cnt = sum(1 for s in composite_ts.values() if s == sid)
            state_stats[sid] = {'count': cnt, 'win_rate': 0,
                                'avg_pnl': 0, 'total_pnl': 0,
                                'actual_danger_count': 0}

    composite = {
        'slots': slots_config,
        'trade_states': composite_ts,
        'state_stats': state_stats,
        'source_analyzed_at': gd.get('analyzed_at', ''),
        'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
    }

    # 写入持久化文件
    gd['composite_config'] = composite
    data['groups'][group_name] = gd

    filepath = _abcd_file_path(strategy_id)
    tmp_path = filepath + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, filepath)

    logger.info(f"综合模式保存: strategy={strategy_id} group={group_name} "
                f"A={state_stats.get('A',{}).get('count',0)} "
                f"B={state_stats.get('B',{}).get('count',0)} "
                f"C={state_stats.get('C',{}).get('count',0)} "
                f"D={state_stats.get('D',{}).get('count',0)}")

    return composite


def load_composite_config(strategy_id: int, group_name: str) -> Optional[dict]:
    """读取综合模式配置。"""
    data = load_regression_abcd(strategy_id)
    if not data:
        return None
    gd = data.get('groups', {}).get(group_name)
    if not gd:
        return None
    return gd.get('composite_config')


def clear_composite_config(strategy_id: int, group_name: str):
    """删除综合模式配置。"""
    data = load_regression_abcd(strategy_id)
    if not data:
        return
    gd = data.get('groups', {}).get(group_name)
    if not gd or 'composite_config' not in gd:
        return
    del gd['composite_config']
    filepath = _abcd_file_path(strategy_id)
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _formula_to_text(formula: dict) -> str:
    """将公式转为可读文本，如 'RSI变化率(1D) < 0.44 AND ADX(4H) > 25'"""
    from core.indicator_engine import REGRESSION_FEATURES
    sep = ' OR ' if formula.get('logic') == 'or' else ' AND '
    parts = []
    for c in formula.get('conditions', []):
        feat = REGRESSION_FEATURES.get(c.get('indicator', ''), {})
        label = feat.get('label', c.get('indicator', '?'))
        tf = c.get('timeframe', '')
        op = c.get('operator', '?')
        val = c.get('value', '?')
        parts.append(f'{label}({tf}) {op} {val}')
    return sep.join(parts) if parts else formula.get('name', '?')


def load_abcd_for_rebalance(strategy_id: int) -> Optional[dict]:
    """从持久化文件加载 ABCD，返回与 build_market_state_analysis() 兼容的多组格式。

    每个分析组优先使用 composite_config（综合模式），否则使用 active_danger_mode。
    返回格式供调仓页面直接消费（和 api_regression_cached 返回兼容）。
    """
    data = load_regression_abcd(strategy_id)
    if not data or not data.get('groups'):
        return None

    MODE_LABELS = {'big_loss': '大亏', 'streak': '连亏'}
    groups_result = {}
    merged_trade_states = {}

    for group_name, gd in data['groups'].items():
        cc = gd.get('composite_config')
        mode = gd.get('active_danger_mode', 'big_loss')
        mr = gd.get('mode_results', {})

        if cc and cc.get('trade_states'):
            # ── 综合模式：用 composite 的 trade_states ──
            trade_states = cc['trade_states']
            state_stats = cc.get('state_stats', {})
            slots = cc.get('slots', {})

            # 构建 states 数组：从 active_mode 的 states 取壳，替换 stats，标注条件来源
            # 综合模式下只保留用户实际配置了的状态 + B（默认状态始终保留）
            base_states = mr.get(mode, {}).get('states', [])
            states = []
            for st in base_states:
                sid = st['id']
                slot = slots.get(sid, {})
                sources = slot.get('sources', [])

                # 跳过用户未配置的非 B 状态
                if sid != 'B' and not sources:
                    continue

                new_st = {
                    'id': sid,
                    'name': st.get('name', ''),
                    'color': st.get('color', ''),
                    'emoji': st.get('emoji', ''),
                    'default_position': st.get('default_position', 100),
                    'stats': state_stats.get(sid, st.get('stats', {})),
                }

                # 从 slot sources 构建条件文本
                if sid == 'B' or not sources:
                    new_st['condition_text'] = st.get('condition_text', '其他所有交易')
                    new_st['conditions'] = []
                    new_st['composite_sources'] = []
                else:
                    src_texts = []
                    src_conditions = []
                    for src in sources:
                        if src.get('type') == 'formula':
                            # 公式来源：从 formulas.json 读取展示文本
                            from core.formula_engine import get_all_formulas
                            fid = src.get('formula_id', '')
                            formula = next((f for f in get_all_formulas()
                                            if f['formula_id'] == fid), None)
                            if formula:
                                expr = _formula_to_text(formula)
                                src_texts.append(f'[公式] {expr}')
                        else:
                            src_mode = src.get('mode', '')
                            src_state = src.get('state', '')
                            src_mr = mr.get(src_mode, {})
                            src_states = src_mr.get('states', [])
                            for ss in src_states:
                                if ss['id'] == src_state:
                                    label = MODE_LABELS.get(src_mode, src_mode)
                                    ct = ss.get('condition_text', '')
                                    src_texts.append(f'[{label}·{src_state}] {ct}')
                                    src_conditions.extend(ss.get('conditions', []))
                                    break
                    new_st['condition_text'] = ' ∪ '.join(src_texts) if src_texts else ''
                    new_st['conditions'] = src_conditions
                    new_st['composite_sources'] = sources

                states.append(new_st)
        else:
            # ── 无综合模式：用 active_danger_mode 的原始数据 ──
            mode_data = mr.get(mode, {})
            trade_states = mode_data.get('trade_states', {})
            states = mode_data.get('states', [])

        group_result = {
            'states': states,
            'trade_states': trade_states,
            'total_trades': gd.get('total_trades', 0),
            'danger_tree': gd.get('danger_tree', {}),
            'opportunity_tree': gd.get('opportunity_tree', {}),
            'feature_ranking': gd.get('feature_ranking', []),
            'insights': [],
            'outcome_stats': gd.get('outcome_stats', {}),
            'sub_strategies': [],
        }
        groups_result[group_name] = group_result
        merged_trade_states.update(trade_states)

    result = {
        'groups': groups_result,
        'trade_states': merged_trade_states,
        'danger_mode': 'composite',
        'danger_mode_label': '综合模式',
        'timeframes': [],
        'source': 'persisted',
    }
    return result


def _compute_data_hash(decisions: list, strategy_config: dict) -> str:
    """计算数据指纹，用于缓存 key。
    包含：决策数量 + 最后一笔 exit_time + 策略 ID + 策略画像关键字段。
    """
    import hashlib
    n = len(decisions)
    last_exit = ''
    if decisions:
        last_d = decisions[-1]
        et = last_d.get('exit_time')
        last_exit = str(et) if et else ''
    sid = str(strategy_config.get('id', ''))
    pair = strategy_config.get('pair', '')
    tf = strategy_config.get('timeframe', '')
    stype = strategy_config.get('strategy_type', '')
    raw = f"{n}|{last_exit}|{sid}|{pair}|{tf}|{stype}"
    return hashlib.md5(raw.encode()).hexdigest()[:12]


def prepare_analysis_data(
    decisions: list,
    metrics: dict,
    strategy_config: dict,
    outcome_overrides: dict = None,
    danger_mode: str = None,
) -> dict:
    """
    Block 0：数据准备层——统一入口。

    将 build_analysis_config → outcome_overrides 应用 → label_outcome_types
    → match_decisions_multi_tf 的流程封装为一个函数，支持策略级缓存。

    Parameters
    ----------
    decisions : list
        交易决策列表
    metrics : dict
        指标计算结果
    strategy_config : dict
        策略配置
    outcome_overrides : dict, optional
        前端自定义结果类型覆盖
    danger_mode : str, optional
        'streak' 时强制 streak_start 阈值为 2

    Returns
    -------
    dict
        {
            'config': dict,           # 分析配置
            'labeled_decisions': list, # 标注后的决策（未匹配特征）
            'matched_decisions': list, # 标注 + T-1 特征匹配后的决策
        }
    """
    strategy_name = strategy_config.get('name', '?')

    # ── 缓存检查 ──
    # 缓存 key 包含 overrides 和 danger_mode，因为它们影响标注结果
    sid = strategy_config.get('id', '')
    data_hash = _compute_data_hash(decisions, strategy_config)
    override_sig = str(sorted(outcome_overrides.items())) if outcome_overrides else ''
    dm_sig = danger_mode or ''
    cache_key = f"block0_{sid}_{data_hash}_{hash(override_sig + dm_sig) & 0xFFFFFFFF:08x}"

    cached = _block0_cache.get(cache_key)
    if cached is not None:
        logger.info(f"Block 0 缓存命中: {strategy_name} (key={cache_key[:20]}...)")
        return cached

    logger.info(f"Block 0 开始: {strategy_name}（{len(decisions)} 笔交易）")

    # ── 1. 配置 ──
    config = build_analysis_config(decisions, metrics, strategy_config)

    # danger_mode='streak' 时强制 streak_start 阈值为 2
    if danger_mode == 'streak' and 'streak_start' in config['outcome_types']:
        config['outcome_types']['streak_start']['threshold'] = 2

    # 应用前端自定义覆盖
    if outcome_overrides:
        for ot_key, override in outcome_overrides.items():
            if ot_key in config['outcome_types']:
                if not override.get('enabled', True):
                    del config['outcome_types'][ot_key]
                elif 'threshold' in override:
                    config['outcome_types'][ot_key]['threshold'] = override['threshold']

    logger.info(f"  配置: {len(config['outcome_types'])} 种结果类型, "
                f"TFs={config['timeframes']}, 子策略={config['sub_strategies']}")

    # ── 2. 标注 ──
    labeled = label_outcome_types(decisions, config)

    # ── 3. 多 TF T-1 匹配 ──
    logger.info(f"  T-1 匹配: pair={config['pair']}, TFs={config['timeframes']}")
    matched = match_decisions_multi_tf(
        labeled,
        pair=config['pair'],
        timeframes=config['timeframes'],
    )

    result = {
        'config': config,
        'labeled_decisions': labeled,
        'matched_decisions': matched,
    }

    # ── 写入缓存 ──
    _block0_cache[cache_key] = result
    logger.info(f"Block 0 完成并缓存: {strategy_name} (key={cache_key[:20]}...)")

    return result


def clear_block0_cache(strategy_id: int = None):
    """清除 Block 0 缓存。strategy_id=None 时清除全部。"""
    if strategy_id is None:
        _block0_cache.clear()
        logger.info("Block 0 缓存已全部清除")
    else:
        prefix = f"block0_{strategy_id}_"
        keys_to_del = [k for k in _block0_cache if k.startswith(prefix)]
        for k in keys_to_del:
            del _block0_cache[k]
        if keys_to_del:
            logger.info(f"Block 0 缓存已清除: strategy_id={strategy_id}, {len(keys_to_del)} 条")


# ════════════════════════════════════════
# 1. 分析配置（从交易数据自动生成）
# ════════════════════════════════════════

def build_analysis_config(decisions: list, metrics: dict, strategy_config: dict,
                          sub_strategy_filter: list = None) -> dict:
    """
    从交易数据自动生成回归分析配置。

    Parameters
    ----------
    decisions : list[dict]
        交易决策列表
    metrics : dict
        指标计算结果
    strategy_config : dict
        策略配置（来自 strategies.json）
    sub_strategy_filter : list, optional
        限定子策略范围（用于分析组级配置）。
        指定时 sub_strategies = ['全部'] + sub_strategy_filter

    Returns
    -------
    dict
        分析配置：结果类型定义、时间框架、子策略列表
    """
    # 策略类型：手动标注优先，WR 推断兜底
    manual_type = strategy_config.get('strategy_type', '')
    if manual_type:
        core_type = manual_type
    else:
        wr = metrics.get('win_rate', 0)
        core_type = 'mean_reversion' if wr >= 55 else 'trend_following'

    # 从交易数据计算分布基线
    loss_pcts = sorted([abs(d.get('pnl_pct_capital', 0))
                        for d in decisions if d.get('pnl_pct_capital', 0) < 0])
    win_pcts = sorted([d.get('pnl_pct_capital', 0)
                       for d in decisions if d.get('pnl_pct_capital', 0) > 0])
    mae_vals = [abs(d.get('max_adv_pct', 0))
                for d in decisions if d.get('max_adv_pct', 0) < 0]

    p95_loss = float(np.percentile(loss_pcts, 95)) if loss_pcts else 5.0
    p90_win = float(np.percentile(win_pcts, 90)) if win_pcts else 5.0
    mae_p10 = -float(np.percentile(mae_vals, 90)) if mae_vals else -10.0

    outcome_types = {}

    # ── 巨亏 ──
    outcome_types['big_loss'] = {
        'label': '巨亏',
        'threshold': -p95_loss,
        'priority': 'high' if core_type == 'mean_reversion' else 'medium',
    }

    # ── 高浮亏 ──
    outcome_types['high_mae'] = {
        'label': '高浮亏',
        'threshold': mae_p10,
        'priority': 'medium',
    }

    # ── 连续亏损起始 ──
    # 计算平均连亏长度
    avg_streak = 3
    if core_type == 'trend_following':
        streaks = []
        current = 0
        for d in decisions:
            if d.get('pnl_pct_capital', 0) < 0:
                current += 1
            else:
                if current >= 2:
                    streaks.append(current)
                current = 0
        if current >= 2:
            streaks.append(current)
        if streaks:
            avg_streak = sum(streaks) / len(streaks)

    outcome_types['streak_start'] = {
        'label': '连亏起始',
        'threshold': max(2, int(avg_streak)),
        'priority': 'medium' if core_type == 'mean_reversion' else 'high',
    }

    # ── 大赢家 ──
    outcome_types['big_winner'] = {
        'label': '大赢家',
        'threshold': p90_win,
        'priority': 'high' if core_type == 'trend_following' else 'medium',
    }

    # ── 大赢家干旱（仅趋势策略）──
    if core_type == 'trend_following':
        # 计算大赢之前最长连续非大赢笔数
        big_wins = [i for i, d in enumerate(decisions)
                    if d.get('pnl_pct_capital', 0) >= p90_win]
        if len(big_wins) >= 2:
            gaps = [big_wins[i+1] - big_wins[i] - 1 for i in range(len(big_wins)-1)]
            drought_threshold = max(gaps) if gaps else 10
        else:
            drought_threshold = 10
        outcome_types['winner_drought'] = {
            'label': '大赢家干旱',
            'threshold': drought_threshold,
            'big_win_pct': p90_win,
            'priority': 'high',
        }

    # 子策略列表（始终包含 '全部'）
    if sub_strategy_filter:
        sub_strategies = ['全部'] + list(sub_strategy_filter)
    else:
        sub_strategies = ['全部']
        sub_cfg = strategy_config.get('sub_strategy_config', {})
        if sub_cfg and len(sub_cfg) > 1:
            sub_strategies += list(sub_cfg.keys())

    # 时间框架
    timeframes = _select_timeframes(strategy_config.get('timeframe', '1H'))

    return {
        'outcome_types': outcome_types,
        'sub_strategies': sub_strategies,
        'timeframes': timeframes,
        'core_type': core_type,
        'pair': strategy_config.get('pair', 'BTC-USDT'),
    }


# ════════════════════════════════════════
# 2. 结果类型标注
# ════════════════════════════════════════

def label_outcome_types(decisions: list, config: dict) -> list:
    """
    为每笔交易标注结果类型（二值标签）。

    一笔交易可以同时属于多种类型（如既是巨亏又是高浮亏）。
    """
    outcome_types = config['outcome_types']

    # 预处理：连续亏损序列
    streak_threshold = outcome_types.get('streak_start', {}).get('threshold', 3)
    streak_starts = _find_streak_starts(decisions, streak_threshold)

    # 预处理：大赢家干旱
    drought_flags = set()
    if 'winner_drought' in outcome_types:
        ot = outcome_types['winner_drought']
        drought_flags = _find_winner_drought(
            decisions,
            threshold=ot['threshold'],
            big_win_pct=ot.get('big_win_pct', 5.0),
        )

    result = []
    for i, d in enumerate(decisions):
        dc = dict(d)
        labels = {}

        pnl = d.get('pnl_pct_capital', 0) or 0
        mae = d.get('max_adv_pct', 0) or 0

        if 'big_loss' in outcome_types:
            labels['big_loss'] = pnl < outcome_types['big_loss']['threshold']

        if 'high_mae' in outcome_types:
            labels['high_mae'] = mae < outcome_types['high_mae']['threshold']

        labels['streak_start'] = i in streak_starts

        if 'big_winner' in outcome_types:
            labels['big_winner'] = pnl > outcome_types['big_winner']['threshold']

        if 'winner_drought' in outcome_types:
            labels['winner_drought'] = i in drought_flags

        labels['normal'] = not any(v for k, v in labels.items() if k != 'normal')

        dc['_outcome_labels'] = labels
        result.append(dc)

    return result


def _find_streak_starts(decisions: list, threshold: int) -> set:
    """找出连亏长度 >= threshold 的序列起始笔索引"""
    starts = set()
    streak_len = 0
    streak_start = 0

    for i, d in enumerate(decisions):
        if not d.get('is_win', True):
            if streak_len == 0:
                streak_start = i
            streak_len += 1
        else:
            if streak_len >= threshold:
                starts.add(streak_start)
            streak_len = 0

    if streak_len >= threshold:
        starts.add(streak_start)
    return starts


def _find_winner_drought(decisions: list, threshold: int, big_win_pct: float) -> set:
    """
    标记大赢家干旱：当自上一个大赢家以来的亏损笔数达到 threshold 时，
    标记该笔交易。
    """
    flags = set()
    losses_since_big_win = 0

    for i, d in enumerate(decisions):
        pnl = d.get('pnl_pct_capital', 0) or 0
        if pnl >= big_win_pct:
            losses_since_big_win = 0
        elif not d.get('is_win', True):
            losses_since_big_win += 1
            if losses_since_big_win >= threshold:
                flags.add(i)

    return flags


# ════════════════════════════════════════
# 3. 多时间框架 T-1 匹配
# ════════════════════════════════════════

def match_decisions_multi_tf(
    decisions: list,
    pair: str,
    timeframes: List[str],
    btc_pair: str = 'BTC-USDT',
) -> list:
    """
    为每笔交易在多个时间框架上做 T-1 指标匹配。

    对每个 TF：
      1. 查询 K 线数据
      2. 计算全部 28 个回归特征
      3. T-1 匹配（使用入场前一根 K 线的指标值）

    Returns
    -------
    list[dict]
        决策列表，每条新增 _tf_features: {tf: {feature_col: value, ...}}
    """
    # 收集入场时间范围
    entry_timestamps = []
    for d in decisions:
        ts = _get_entry_ts(d)
        if ts:
            entry_timestamps.append(ts)

    if not entry_timestamps:
        return decisions

    max_ts = max(entry_timestamps)

    # 为每个 TF 构建 (ts, features) 映射
    tf_records = {}  # {tf: [(ts, {col: val}), ...]}

    feature_cols = [v['col'] for v in REGRESSION_FEATURES.values()
                    if v['category'] != 'cross_asset']

    for tf in timeframes:
        logger.info(f"  计算特征: {pair} / {tf}")

        candles = query_candles(pair, tf, end_ts=max_ts + 86400000)
        if not candles or len(candles) < 50:
            logger.warning(f"  K 线数据不足: {pair}/{tf} ({len(candles) if candles else 0} 根)")
            continue

        df = pd.DataFrame(candles)
        for c in ['open', 'high', 'low', 'close', 'vol']:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors='coerce')
        df = df.sort_values('ts').reset_index(drop=True)

        # BTC 数据（跨标的特征）
        btc_close = None
        if pair != btc_pair:
            btc_candles = query_candles(btc_pair, tf, end_ts=max_ts + 86400000)
            if btc_candles and len(btc_candles) > 50:
                btc_df = pd.DataFrame(btc_candles)
                btc_df['close'] = pd.to_numeric(btc_df['close'], errors='coerce')
                btc_df = btc_df.sort_values('ts').reset_index(drop=True)
                # 按 ts 对齐到主 df
                btc_map = dict(zip(btc_df['ts'].astype(int), btc_df['close']))
                btc_close = df['ts'].map(btc_map)
                btc_close.index = df.index

        # Funding rate 数据
        funding_data = None
        try:
            from core.kline_cache import query_funding_rates
            funding_data = query_funding_rates(pair, end_ts=max_ts + 86400000)
            if not funding_data:
                # 尝试用 BTC 的 funding rate 作为 fallback
                funding_data = query_funding_rates(btc_pair, end_ts=max_ts + 86400000)
        except Exception:
            logger.debug('funding rate 获取失败（可选特征，不阻塞）', exc_info=True)

        # 计算全部特征
        compute_regression_features(df, btc_close=btc_close, funding_data=funding_data)

        # 收集所有特征列（包括跨标的）
        all_feat_cols = [v['col'] for v in REGRESSION_FEATURES.values()
                         if v['col'] in df.columns]

        records = []
        for _, row in df.iterrows():
            ts_val = int(row['ts'])
            feats = {}
            for col in all_feat_cols:
                val = row[col]
                if pd.notna(val) and np.isfinite(val):
                    feats[col] = round(float(val), 6)
            records.append((ts_val, feats))

        tf_records[tf] = records
        logger.info(f"  {pair}/{tf}: {len(records)} 根K线, {len(all_feat_cols)} 个特征")

    # T-1 匹配
    result = []
    for d in decisions:
        dc = dict(d)
        tf_features = {}

        entry_ts = _get_entry_ts(d)
        if entry_ts is not None:
            for tf, records in tf_records.items():
                if not records:
                    continue
                ts_list = [r[0] for r in records]
                # T-1：entry_ts 之前的倒数第二根
                idx = bisect.bisect_right(ts_list, entry_ts) - 1
                idx = max(0, idx - 1)
                if 0 <= idx < len(records) and records[idx][1]:
                    tf_features[tf] = records[idx][1]

        dc['_tf_features'] = tf_features
        result.append(dc)

    matched_count = sum(1 for d in result if d.get('_tf_features'))
    logger.info(f"  匹配完成: {matched_count}/{len(result)} 笔交易有特征数据")

    return result


# ════════════════════════════════════════
# 4. Layer 1：相关性矩阵
# ════════════════════════════════════════

def compute_correlation_matrix(
    decisions: list,
    timeframes: List[str],
    sub_strategies: List[str],
) -> dict:
    """
    计算 Layer 1 相关性矩阵。

    22 特征 × N 时间框架 × M 子策略，使用 Spearman 等级相关。
    BH FDR 校正结果作为独立 fdr_passed 字段标注，不影响显著性判定。

    Returns
    -------
    dict
        matrix: {key: {corr, p_value, n, significant, fdr_passed}}
        significant_cells: 按 |corr| 排序的显著格子列表（基于原始 p<0.05）
    """
    matrix = {}
    significant_cells = []

    for sub_s in sub_strategies:
        if sub_s == '全部':
            sub_decisions = decisions
        else:
            sub_decisions = [d for d in decisions if d.get('sub_strategy') == sub_s]

        if len(sub_decisions) < MIN_SAMPLE_SIZE:
            continue

        for tf in timeframes:
            for feat_key, feat_meta in REGRESSION_FEATURES.items():
                col = feat_meta['col']

                # 提取 (feature_value, pnl) 配对
                feat_vals = []
                pnl_vals = []
                for d in sub_decisions:
                    val = d.get('_tf_features', {}).get(tf, {}).get(col)
                    if val is not None:
                        feat_vals.append(val)
                        pnl_vals.append(d.get('pnl_pct_capital', 0) or 0)

                if len(feat_vals) < MIN_SAMPLE_SIZE:
                    continue

                corr, p_val = _spearman_corr(feat_vals, pnl_vals)
                if np.isnan(corr):
                    continue

                is_sig = p_val < SIGNIFICANCE_P and abs(corr) > SIGNIFICANCE_MIN_CORR

                cell = {
                    'corr': round(corr, 4),
                    'p_value': round(p_val, 6),
                    'n': len(feat_vals),
                    'significant': is_sig,
                }

                key = f"{feat_key}|{tf}|{sub_s}"
                matrix[key] = cell

                if is_sig:
                    significant_cells.append({
                        'feature': feat_key,
                        'feature_label': feat_meta['label'],
                        'category': feat_meta['category'],
                        'timeframe': tf,
                        'sub_strategy': sub_s,
                        **cell,
                    })

    # ── BH FDR 校正（Benjamini-Hochberg）——标注模式 ──
    # 多重检验控制：N 次 Spearman 检验中，p<0.05 期望 5% 假阳性。
    # BH 校正对 p 值排序后逐级比较，控制 FDR 至目标水平。
    # 设计原则：FDR 结果作为独立 fdr_passed 字段标注，不改变 significant 判定。
    all_keys = list(matrix.keys())
    fdr_pass_count = 0
    if all_keys:
        p_values = [matrix[k]['p_value'] for k in all_keys]
        n_tests = len(p_values)

        # 排序：(原始索引, p_value)
        indexed = sorted(enumerate(p_values), key=lambda x: x[1])

        # BH 阶梯：p_(k) <= (k/n) * alpha
        bh_significant = [False] * n_tests
        bh_thresholds = [0.0] * n_tests  # 每个格子对应的 BH 阈值
        last_significant = -1
        for rank, (orig_idx, p) in enumerate(indexed, 1):
            threshold = (rank / n_tests) * SIGNIFICANCE_P
            bh_thresholds[orig_idx] = threshold
            if p <= threshold:
                last_significant = rank

        # BH 规则：如果第 k 个通过，则前 k 个都通过
        if last_significant > 0:
            for rank, (orig_idx, _) in enumerate(indexed, 1):
                if rank <= last_significant:
                    bh_significant[orig_idx] = True

        # fdr_passed 作为独立标注字段，不覆盖 significant
        for idx, key in enumerate(all_keys):
            cell = matrix[key]
            fdr_pass = bh_significant[idx] and abs(cell['corr']) > SIGNIFICANCE_MIN_CORR
            cell['fdr_passed'] = fdr_pass
            cell['bh_threshold'] = round(bh_thresholds[idx], 6)
            if fdr_pass:
                fdr_pass_count += 1

    # significant_cells 基于原始显著性（raw p < 0.05），附带 fdr_passed 标注
    for sc in significant_cells:
        key = f"{sc['feature']}|{sc['timeframe']}|{sc['sub_strategy']}"
        cell = matrix.get(key, {})
        sc['fdr_passed'] = cell.get('fdr_passed', False)
        sc['bh_threshold'] = cell.get('bh_threshold', 0)

    significant_cells.sort(key=lambda x: abs(x['corr']), reverse=True)

    return {
        'matrix': matrix,
        'significant_cells': significant_cells,
        'total_tests': len(all_keys),
        'fdr_pass_count': fdr_pass_count,
        'raw_significant_count': len(significant_cells),
    }


# ════════════════════════════════════════
# 4b. 可靠性诊断表
# ════════════════════════════════════════

# 样本量充足阈值
MIN_RELIABLE_SAMPLE = 50


def build_reliability_diagnosis(
    correlation: dict,
    market_state: Optional[dict] = None,
) -> list:
    """
    为每个显著指标生成可靠性诊断。

    诊断维度：
      1. FDR 校验：通过/未通过 + p 值 vs BH 阈值
      2. 样本量：是否 >= MIN_RELIABLE_SAMPLE
      3. walk-forward 关联：该指标是否被决策树选中，对应树的验证结果

    可靠性综合判定：
      - reliable   = FDR 通过 + 样本充足
      - warning    = FDR 未通过 或 样本不足（至少一项存疑）
      - unreliable = 多项不可靠指标叠加

    Parameters
    ----------
    correlation : dict
        compute_correlation_matrix() 的返回值
    market_state : dict, optional
        build_market_state_analysis() 的返回值（含决策树特征重要性和 walk-forward）

    Returns
    -------
    list[dict]
        诊断条目列表，按可靠性分级排序（reliable → warning → unreliable）
    """
    significant_cells = correlation.get('significant_cells', [])
    if not significant_cells:
        return []

    # 提取决策树使用的特征和对应的 walk-forward 结果
    tree_features = {}  # feature_key.tf → {tree: 'danger'|'opportunity', wf: {...}}
    if market_state:
        for tree_name in ('danger', 'opportunity'):
            tree_data = market_state.get(tree_name, {})
            validation = tree_data.get('validation')
            for fi in tree_data.get('feature_importance', []):
                fk = fi.get('feature', '')
                tree_features[fk] = {
                    'tree': tree_name,
                    'importance': fi.get('importance', 0),
                    'validation': validation,
                }

    diagnosis = []
    for cell in significant_cells:
        feat_key = cell.get('feature', '')
        feat_label = cell.get('feature_label', feat_key)
        tf = cell.get('timeframe', '')
        sub = cell.get('sub_strategy', '')
        corr = abs(cell.get('corr', 0))
        p_value = cell.get('p_value', 1.0)
        n = cell.get('n', 0)
        fdr_passed = cell.get('fdr_passed', False)
        bh_threshold = cell.get('bh_threshold', 0)

        # ── 诊断维度 ──
        issues = []

        # 1. FDR
        if not fdr_passed:
            issues.append(f"FDR 校验未通过（p={p_value:.4f}, BH阈值={bh_threshold:.4f}）")

        # 2. 样本量
        sample_ok = n >= MIN_RELIABLE_SAMPLE
        if not sample_ok:
            issues.append(f"样本量不足（{n} 笔，阈值 {MIN_RELIABLE_SAMPLE}）")

        # 3. walk-forward 关联
        tree_key = f"{feat_key}.{tf}"
        wf_info = tree_features.get(tree_key)
        wf_status = None
        if wf_info:
            val = wf_info.get('validation')
            if val:
                wf_status = {
                    'tree': wf_info['tree'],
                    'is_reliable': val.get('is_reliable', False),
                    'overfit_gap': val.get('overfit_gap', 0),
                }
                if not val.get('is_reliable', False):
                    tree_label = '避险树' if wf_info['tree'] == 'danger' else '机会树'
                    issues.append(
                        f"被{tree_label}选中，但过拟合差距 {val['overfit_gap']}%"
                    )

        # ── 综合判定 ──
        if len(issues) == 0:
            level = 'reliable'
        elif len(issues) >= 2:
            level = 'unreliable'
        else:
            level = 'warning'

        diagnosis.append({
            'feature': feat_key,
            'feature_label': feat_label,
            'timeframe': tf,
            'sub_strategy': sub,
            'corr': round(corr, 4),
            'p_value': round(p_value, 6),
            'n': n,
            'fdr_passed': fdr_passed,
            'bh_threshold': round(bh_threshold, 6),
            'sample_sufficient': sample_ok,
            'wf_status': wf_status,
            'level': level,
            'issues': issues,
        })

    # 排序：reliable 在前，unreliable 在后；同级按 |corr| 降序
    level_order = {'reliable': 0, 'warning': 1, 'unreliable': 2}
    diagnosis.sort(key=lambda x: (level_order.get(x['level'], 9), -x['corr']))

    return diagnosis


# ════════════════════════════════════════
# 5. Layer 2：分桶分析
# ════════════════════════════════════════

def compute_bucket_analysis(
    decisions: list,
    feature_key: str,
    timeframe: str,
    sub_strategy: str,
    outcome_types: dict,
) -> Optional[dict]:
    """
    对单个指标做自适应分桶（四分位）× 结果类型分析。

    每桶计算：
      - 交易笔数、胜率、平均 PnL
      - 各结果类型的条件概率 vs 整体基线
      - 偏离度（条件概率 / 基线概率）
    """
    feat_meta = REGRESSION_FEATURES.get(feature_key)
    if not feat_meta:
        return None

    col = feat_meta['col']

    # 筛选子策略
    if sub_strategy == '全部':
        filtered = decisions
    else:
        filtered = [d for d in decisions if d.get('sub_strategy') == sub_strategy]

    # 提取有效 (value, decision) 对
    valid = []
    for d in filtered:
        val = d.get('_tf_features', {}).get(timeframe, {}).get(col)
        if val is not None:
            valid.append((val, d))

    if len(valid) < MIN_SAMPLE_SIZE:
        return None

    values = np.array([v for v, _ in valid])

    # 自适应分桶：四分位数
    q25, q50, q75 = np.percentile(values, [25, 50, 75])

    # 如果四分位数相同（数据集中），使用等频分桶
    if q25 == q75:
        unique_vals = np.unique(values)
        if len(unique_vals) < 4:
            return None
        q25, q50, q75 = np.percentile(unique_vals, [25, 50, 75])

    bins = [(-np.inf, q25), (q25, q50), (q50, q75), (q75, np.inf)]
    bin_labels = [
        f'≤ {q25:.2f}',
        f'{q25:.2f} ~ {q50:.2f}',
        f'{q50:.2f} ~ {q75:.2f}',
        f'≥ {q75:.2f}',
    ]

    # 整体基线
    all_count = len(valid)
    all_wins = sum(1 for _, d in valid if d.get('is_win', False))
    all_pnl = [d.get('pnl_pct_capital', 0) or 0 for _, d in valid]

    baseline = {
        'count': all_count,
        'win_rate': round(all_wins / all_count * 100, 1) if all_count else 0,
        'avg_pnl': round(float(np.mean(all_pnl)), 3) if all_pnl else 0,
    }
    for ot_key in outcome_types:
        ot_count = sum(1 for _, d in valid
                       if d.get('_outcome_labels', {}).get(ot_key, False))
        baseline[f'{ot_key}_rate'] = round(ot_count / all_count * 100, 1) if all_count else 0

    # 分桶统计
    buckets = []
    for b_idx, (lo, hi) in enumerate(bins):
        if b_idx == 0:
            bucket_data = [(v, d) for v, d in valid if v <= hi]
        elif b_idx == len(bins) - 1:
            bucket_data = [(v, d) for v, d in valid if v > lo]
        else:
            bucket_data = [(v, d) for v, d in valid if lo < v <= hi]

        b_count = len(bucket_data)
        if b_count == 0:
            buckets.append({'label': bin_labels[b_idx], 'count': 0})
            continue

        b_pnl = [d.get('pnl_pct_capital', 0) or 0 for _, d in bucket_data]
        b_wins = sum(1 for _, d in bucket_data if d.get('is_win', False))

        bucket = {
            'label': bin_labels[b_idx],
            'range': [round(lo, 4) if lo != -np.inf else None,
                      round(hi, 4) if hi != np.inf else None],
            'count': b_count,
            'win_rate': round(b_wins / b_count * 100, 1),
            'avg_pnl': round(float(np.mean(b_pnl)), 3),
        }

        # 各结果类型的条件概率 + 偏离度
        for ot_key in outcome_types:
            ot_count = sum(1 for _, d in bucket_data
                          if d.get('_outcome_labels', {}).get(ot_key, False))
            rate = ot_count / b_count * 100
            base_rate = baseline.get(f'{ot_key}_rate', 0)

            bucket[f'{ot_key}_rate'] = round(rate, 1)
            if base_rate > 0:
                bucket[f'{ot_key}_deviation'] = round(rate / base_rate, 2)
            else:
                bucket[f'{ot_key}_deviation'] = None

        buckets.append(bucket)

    return {
        'feature': feature_key,
        'feature_label': feat_meta['label'],
        'category': feat_meta['category'],
        'timeframe': timeframe,
        'sub_strategy': sub_strategy,
        'baseline': baseline,
        'buckets': buckets,
        'quartiles': {
            'q25': round(float(q25), 4),
            'q50': round(float(q50), 4),
            'q75': round(float(q75), 4),
        },
    }


# ════════════════════════════════════════
# 6. 洞察生成
# ════════════════════════════════════════

def generate_insights(
    correlation_result: dict,
    bucket_analyses: list,
) -> list:
    """
    自动生成关键发现。

    Returns
    -------
    list[dict]
        洞察列表，每条包含 type, text, severity, dna_match
    """
    insights = []

    # ── 从相关性中提取 ──
    for cell in correlation_result.get('significant_cells', [])[:10]:
        corr = cell['corr']
        feat = cell['feature_label']
        tf = cell['timeframe']
        sub = cell['sub_strategy']

        direction = '正相关' if corr > 0 else '负相关'
        strength = '强' if abs(corr) > 0.30 else '中等'

        text = f"{sub} 的收益与 {feat}({tf}) {strength}{direction}（r={corr:.3f}, n={cell['n']}）"

        insights.append({
            'type': 'correlation',
            'text': text,
            'severity': 'high' if abs(corr) > 0.25 else 'medium',
            'feature': cell['feature'],
            'feature_label': feat,
            'timeframe': tf,
            'sub_strategy': sub,
            'corr': corr,
            'n': cell['n'],
        })

    # ── 从分桶异常中提取 ──
    # 先统计各结果类型的总事件数，过滤掉事件太少的（统计噪声）
    outcome_total_counts = {}
    if bucket_analyses:
        first_ba = bucket_analyses[0]
        if first_ba and first_ba.get('baseline'):
            base = first_ba['baseline']
            total_n = base.get('count', 0)
            for ot_key in ['big_loss', 'big_winner', 'streak_start',
                           'high_mae', 'winner_drought']:
                rate = base.get(f'{ot_key}_rate', 0)
                outcome_total_counts[ot_key] = round(rate * total_n / 100)

    ot_label_map = {
        'big_loss': '巨亏',
        'big_winner': '大赢家',
        'streak_start': '连亏',
        'high_mae': '高浮亏',
        'winner_drought': '大赢家干旱',
    }

    # 仅保留事件数 >= MIN_OUTCOME_EVENTS 的结果类型
    valid_ot_keys = {k for k, v in outcome_total_counts.items()
                     if v >= MIN_OUTCOME_EVENTS}

    seen_anomalies = set()  # 去重：(outcome_type, sub_strategy, deviation_rounded)

    for ba in bucket_analyses:
        if not ba or not ba.get('buckets'):
            continue

        for bucket in ba['buckets']:
            if bucket.get('count', 0) < 10:
                continue

            for ot_key in valid_ot_keys:
                ot_label = ot_label_map.get(ot_key, ot_key)
                dev = bucket.get(f'{ot_key}_deviation')
                if dev is not None and dev > DEVIATION_THRESHOLD:
                    # 去重：同结果类型、同子策略、相近偏离度只保留一条
                    dedup_key = (ot_key, ba['sub_strategy'], round(dev, 0))
                    if dedup_key in seen_anomalies:
                        continue
                    seen_anomalies.add(dedup_key)

                    text = (
                        f"{ba['sub_strategy']}：当 {ba['feature_label']}({ba['timeframe']}) "
                        f"在 {bucket['label']} 区间时，"
                        f"{ot_label}率为基线的 {dev:.1f} 倍"
                        f"（样本 {bucket['count']} 笔）"
                    )
                    insights.append({
                        'type': 'bucket_anomaly',
                        'text': text,
                        'severity': 'high' if dev > 3.0 else 'medium',
                        'feature': ba['feature'],
                        'feature_label': ba['feature_label'],
                        'timeframe': ba['timeframe'],
                        'sub_strategy': ba['sub_strategy'],
                        'outcome_type': ot_key,
                        'ot_label': ot_label,
                        'bucket_label': bucket['label'],
                        'rate': bucket.get(f'{ot_key}_rate', 0),
                        'baseline_rate': ba.get('baseline', {}).get(f'{ot_key}_rate', 0),
                        'count': bucket.get('count', 0),
                        'deviation': dev,
                    })

    # 按严重度 + 偏离度排序
    severity_order = {'high': 0, 'medium': 1, 'low': 2}
    insights.sort(key=lambda x: (
        severity_order.get(x.get('severity', 'low'), 2),
        -abs(x.get('corr', 0) or x.get('deviation', 0)),
    ))

    # 限制总数，避免信息过载
    return insights[:30]


# ════════════════════════════════════════
# 7. Block 3：交叉验证（Block 1 × Block 2）
# ════════════════════════════════════════

def cross_validate_blocks(correlation: dict, combination_trees: dict) -> dict:
    """
    交叉验证 Block 1（Spearman 相关性）与 Block 2（5 棵决策树）的发现。

    Block 1 以单指标线性相关性为维度，Block 2 以非线性组合为维度。
    两者同时命中的特征 → 高置信度信号。
    仅 Block 1 命中 → 线性关系存在但树未利用（可能被更强特征遮蔽）。
    仅 Block 2 命中 → 非线性/交互效应，单指标 Spearman 捕获不到。

    Parameters
    ----------
    correlation : dict
        Block 1 输出，含 significant_cells 列表
    combination_trees : dict
        Block 2 输出，{outcome_type: {feature_importance: [...], skipped: bool, ...}}

    Returns
    -------
    dict  {overlap, block1_only, block2_only, summary}
    """
    # ── 收集 Block 1 显著特征（去重：同一 feature.tf 在多个 sub_strategy 中只算一次）──
    b1_features = {}  # key = 'feature.timeframe' → {corr, p_value, feature_label, ...}
    for cell in correlation.get('significant_cells', []):
        fk = cell.get('feature', '')
        tf = cell.get('timeframe', '')
        unified_key = f"{fk}.{tf}" if tf else fk
        if unified_key not in b1_features:
            b1_features[unified_key] = {
                'feature': fk,
                'timeframe': tf,
                'feature_label': cell.get('feature_label', fk),
                'corr': cell.get('corr', 0),
                'p_value': cell.get('p_value', 1),
                'fdr_passed': cell.get('fdr_passed', False),
            }
        else:
            # 多个 sub_strategy 中出现，保留 |corr| 最大的
            if abs(cell.get('corr', 0)) > abs(b1_features[unified_key]['corr']):
                b1_features[unified_key]['corr'] = cell.get('corr', 0)
                b1_features[unified_key]['p_value'] = cell.get('p_value', 1)

    # ── 收集 Block 2 重要特征（去重：同一 feature.tf 在多棵树中只算一次，取最高 importance）──
    b2_features = {}  # key = 'feature.timeframe' → {importance, outcome_types: [...]}
    for ot_key, tree_data in (combination_trees or {}).items():
        if not isinstance(tree_data, dict) or tree_data.get('skipped', False):
            continue
        for fi in tree_data.get('feature_importance', []):
            fk = fi.get('feature', '')  # 已经是 'rsi_14.4H' 格式
            imp = fi.get('importance', 0)
            if fk not in b2_features:
                b2_features[fk] = {
                    'feature': fk,
                    'label': fi.get('label', fk),
                    'importance': imp,
                    'outcome_types': [ot_key],
                }
            else:
                b2_features[fk]['importance'] = max(b2_features[fk]['importance'], imp)
                if ot_key not in b2_features[fk]['outcome_types']:
                    b2_features[fk]['outcome_types'].append(ot_key)

    b1_keys = set(b1_features.keys())
    b2_keys = set(b2_features.keys())

    overlap_keys = b1_keys & b2_keys
    b1_only_keys = b1_keys - b2_keys
    b2_only_keys = b2_keys - b1_keys

    # ── 构建结果列表 ──
    overlap = []
    for k in sorted(overlap_keys):
        b1 = b1_features[k]
        b2 = b2_features[k]
        overlap.append({
            'feature_key': k,
            'feature_label': b1['feature_label'],
            'block1_corr': b1['corr'],
            'block1_p_value': b1['p_value'],
            'block1_fdr_passed': b1['fdr_passed'],
            'block2_importance': b2['importance'],
            'block2_outcome_types': b2['outcome_types'],
        })
    overlap.sort(key=lambda x: -abs(x['block1_corr']))

    block1_only = []
    for k in sorted(b1_only_keys):
        b1 = b1_features[k]
        block1_only.append({
            'feature_key': k,
            'feature_label': b1['feature_label'],
            'corr': b1['corr'],
            'p_value': b1['p_value'],
            'fdr_passed': b1['fdr_passed'],
        })
    block1_only.sort(key=lambda x: -abs(x['corr']))

    block2_only = []
    for k in sorted(b2_only_keys):
        b2 = b2_features[k]
        block2_only.append({
            'feature_key': k,
            'label': b2['label'],
            'importance': b2['importance'],
            'outcome_types': b2['outcome_types'],
        })
    block2_only.sort(key=lambda x: -x['importance'])

    total = len(overlap_keys) + len(b1_only_keys) + len(b2_only_keys)
    agreement_ratio = round(len(overlap_keys) / total, 3) if total > 0 else 0.0

    return {
        'overlap': overlap,
        'block1_only': block1_only,
        'block2_only': block2_only,
        'summary': {
            'overlap_count': len(overlap_keys),
            'block1_only_count': len(b1_only_keys),
            'block2_only_count': len(b2_only_keys),
            'agreement_ratio': agreement_ratio,
        },
    }


# ════════════════════════════════════════
# 8. 主入口
# ════════════════════════════════════════

def run_regression_analysis(
    decisions: list,
    metrics: dict,
    strategy_config: dict,
    outcome_overrides: dict = None,
    analysis_group: str = None,
    active_danger_mode: str = None,
) -> dict:
    """
    运行完整回归分析（v3：双危险模式 + 分析组独立计算）。

    数据流：
        Block 0（策略级缓存）→ 分析组解析 → 组级重配置 → 重标注
        → Block 1（单指标回归）→ Block 2（3 棵树训练 + 双模式 ABCD）→ Block 3（交叉验证）

    Parameters
    ----------
    decisions : list[dict]
        交易决策列表
    metrics : dict
        指标计算结果
    strategy_config : dict
        策略配置（来自 strategies.json）
    outcome_overrides : dict, optional
        前端自定义结果类型覆盖，格式 {key: {enabled: bool, threshold: float}}
    analysis_group : str, optional
        分析组名。None=自动选择（无组策略用全部，有组策略选第一组）
    active_danger_mode : str, optional
        当前激活的危险模式。None 时从 group_danger_modes 或 loss_mode 读取。

    Returns
    -------
    dict
        {
            # ── 分析组元数据 ──
            analysis_groups: [str],           # 可用分析组名列表（含"全部"）
            group_decision_counts: {str: int},# 每组交易笔数
            selected_group: str|None,         # 当前选中的分析组名

            # ── Block 0 配置 ──
            config: {                         # 分析配置
                timeframes: [str],            # 使用的时间框架列表
                outcome_types: {str: {enabled, threshold, ...}},
                ...
            },

            # ── Block 1 单指标回归 ──
            correlation: {                    # feature_key → 相关性分析结果
                str: {
                    spearman_corr: float, p_value: float, fdr_significant: bool,
                    buckets: [{range, count, avg_pnl, win_rate, ...}],
                    ...
                }
            },
            bucket_analyses: dict,            # 分桶分析详情
            insights: [str],                  # 自动生成的文字洞察
            stats: {total, matched, ...},     # 数据统计
            reliability_diagnosis: dict,      # BH FDR 可靠性诊断

            # ── Block 1 特征元数据 ──
            feature_meta: {str: {col, label, ...}},  # REGRESSION_FEATURES 副本

            # ── Block 2 市场状态（双树 ABCD） ──
            market_state: {
                danger_tree: {accuracy, feature_importance: {str: float}, rules: [...], walk_forward: {...}, features_used: [str], ...},
                opportunity_tree: {accuracy, feature_importance, rules, walk_forward, features_used, ...},
                states: [{id: 'A'|'B'|'C'|'D', name, color, emoji, conditions: [{...}], condition_text, stats: {count, win_rate, avg_pnl, total_pnl, actual_danger_count}}],
                trade_states: [{decision_id, state: 'A'|'B'|'C'|'D', danger_score, opportunity_score}],
                feature_ranking: [{feature, importance, tf}],  # Top N 特征排名
                insights: [str],
                danger_mode: 'big_loss'|'streak',
                danger_mode_label: str,
                outcome_stats: {str: int},    # 结果类型计数
                total_trades: int,
                error: str|None,              # 训练失败时的错误信息
            },

            # ── Block 3 交叉验证 ──
            cross_validation: {
                overlap: [{feature, timeframe, spearman_corr, tree_importance, ...}],
                block1_only: [{feature, timeframe, spearman_corr, ...}],
                block2_only: [{feature, timeframe, tree_importance, ...}],
                summary: {overlap_count, block1_only_count, block2_only_count, agreement_ratio},
            },
        }

    消费者
    ------
    - blueprints/market.py  api_regression_run()        → 透传给前端
    - templates/regression_analysis.html  renderMarketState() → 读 market_state
    - templates/regression_analysis.html  renderCrossValidation() → 读 cross_validation
    - core/gehrman_analyzer.py  _build_analysis_prompt() → 读 correlation + market_state
    - _regression_result_cache → blueprints/rebalance.py 读取 market_state 子集
    """
    strategy_name = strategy_config.get('name', '?')
    logger.info(f"开始回归分析: {strategy_name}（{len(decisions)} 笔交易）")

    # Block 0 标注：始终用 streak 模式（强制 streak_start 阈值=2），
    # 确保 streak 树有足够的标签样本。big_loss/high_mae 等标签不受影响。
    danger_mode = 'streak'

    # ══ Block 0：数据准备（策略级缓存，含 danger_mode 确保标注一致）══
    block0 = prepare_analysis_data(
        decisions, metrics, strategy_config, danger_mode=danger_mode,
    )
    base_config = block0['config']
    matched = block0['matched_decisions']

    # ══ 分析组解析 ══
    groups_info = resolve_analysis_groups(strategy_config)
    available_groups = groups_info['available_groups']
    group_map = groups_info['group_map']
    has_groups = groups_info['has_groups']

    # 计算每个分析组的决策数（用于前端 tab 展示）
    group_decision_counts = {}
    if has_groups and group_map:
        for gn, subs in group_map.items():
            if gn == '全部' and not subs:
                continue
            sub_set = set(subs)
            group_decision_counts[gn] = sum(
                1 for d in matched if d.get('sub_strategy', '') in sub_set
            )

    # 自动选择分析组
    selected_group = None
    if has_groups:
        if analysis_group and analysis_group in group_map:
            selected_group = analysis_group
        elif available_groups:
            selected_group = available_groups[0]

    # ══ 组级决策筛选 ══
    if selected_group and group_map:
        group_decisions = filter_group_decisions(matched, selected_group, group_map)
        group_subs = group_map.get(selected_group, [])
        logger.info(f"  分析组 [{selected_group}]: {len(group_decisions)}/{len(matched)} 笔交易, "
                    f"子策略={group_subs}")
    else:
        group_decisions = matched
        group_subs = []
        logger.info(f"  无分析组，使用全部 {len(matched)} 笔交易")

    # ══ 组级重配置 + 重标注 ══
    if selected_group and group_subs:
        config = build_group_config(
            group_decisions, base_config, metrics, strategy_config, group_subs,
        )
    else:
        config = base_config

    # 应用用户自定义覆盖（最高优先级）
    if outcome_overrides:
        for ot_key, override in outcome_overrides.items():
            if ot_key in config['outcome_types']:
                if not override.get('enabled', True):
                    del config['outcome_types'][ot_key]
                elif 'threshold' in override:
                    config['outcome_types'][ot_key]['threshold'] = override['threshold']

    # 用最终配置重新标注（创建副本，不改 Block 0 缓存）
    labeled_decisions = relabel_outcome_types(group_decisions, config)

    logger.info(f"  配置: {len(config['outcome_types'])} 种结果类型, "
                f"TFs={config['timeframes']}, 子策略={config['sub_strategies']}")

    # ══ Block 1：单指标相关性矩阵 ══
    logger.info("  计算 Block 1 相关性矩阵...")
    correlation = compute_correlation_matrix(
        labeled_decisions,
        timeframes=config['timeframes'],
        sub_strategies=config['sub_strategies'],
    )
    sig_count = len(correlation.get('significant_cells', []))
    logger.info(f"  Block 1 完成: {len(correlation['matrix'])} 个格子, {sig_count} 个显著")

    # Block 1 补充：分桶分析（最多 20 个显著指标）
    logger.info("  计算分桶分析...")
    bucket_analyses = []
    for cell in correlation.get('significant_cells', [])[:20]:
        ba = compute_bucket_analysis(
            labeled_decisions,
            feature_key=cell['feature'],
            timeframe=cell['timeframe'],
            sub_strategy=cell['sub_strategy'],
            outcome_types=config['outcome_types'],
        )
        if ba:
            bucket_analyses.append(ba)
    logger.info(f"  分桶完成: {len(bucket_analyses)} 个")

    # 洞察
    insights = generate_insights(correlation, bucket_analyses)

    # 统计摘要
    outcome_stats = {}
    active_outcome_types = {}
    for ot_key, ot_cfg in config['outcome_types'].items():
        count = sum(1 for d in labeled_decisions
                    if d.get('_outcome_labels', {}).get(ot_key, False))
        outcome_stats[ot_key] = {
            'count': count,
            'rate': round(count / len(labeled_decisions) * 100, 1) if labeled_decisions else 0,
            'label': ot_cfg['label'],
        }
        if count >= MIN_OUTCOME_EVENTS:
            active_outcome_types[ot_key] = ot_cfg

    stats = {
        'total_decisions': len(labeled_decisions),
        'decisions_with_features': sum(1 for d in labeled_decisions if d.get('_tf_features')),
        'timeframes': config['timeframes'],
        'sub_strategies': config['sub_strategies'],
        'outcome_stats': outcome_stats,
        'active_outcome_types': {k: v['label'] for k, v in active_outcome_types.items()},
        'significant_count': sig_count,
        'bucket_count': len(bucket_analyses),
        'insight_count': len(insights),
    }

    # 可靠性诊断
    reliability = build_reliability_diagnosis(correlation)

    # ══ Block 2：双树 ABCD 市场状态分类 ══
    logger.info("  Block 2: 训练双树（危险树+机会树）...")

    # 构建特征列（与 build_market_state_analysis 使用相同逻辑）
    feature_cols = []
    for tf in config['timeframes']:
        for fk, fmeta in REGRESSION_FEATURES.items():
            col = fmeta['col']
            label = f"{fmeta['label']}.{tf}"
            feature_cols.append((fk, tf, col, label))

    # 解析当前分析组的 active_danger_mode
    # 优先级：显式传入 > group_danger_modes[组名] > 策略 loss_mode > 默认 big_loss
    if active_danger_mode is None:
        gdm = strategy_config.get('group_danger_modes', {})
        group_key = selected_group or '全部'
        active_danger_mode = gdm.get(group_key,
                                     strategy_config.get('loss_mode', 'big_loss'))
    if active_danger_mode not in ('big_loss', 'streak'):
        active_danger_mode = 'big_loss'

    # 训练 3 棵树（2 危险 + 1 机会），预计算双模式 ABCD
    block2_result = _train_group_trees(
        group_decisions=labeled_decisions,
        feature_cols=feature_cols,
        active_danger_mode=active_danger_mode,
        group_label=selected_group or '全部',
    )

    danger_mode_labels = {
        'big_loss': '大亏模式（单笔大亏/高浮亏/连亏）',
        'streak': '连亏模式（连续亏损≥2的首笔）',
    }

    # 组装 market_state 结果
    market_state = {
        # 向后兼容字段（active 模式）
        'danger_tree': block2_result.get('danger_tree', {}),
        'opportunity_tree': block2_result.get('opportunity_tree', {}),
        'states': block2_result.get('states', []),
        'trade_states': block2_result.get('trade_states', {}),
        'feature_ranking': block2_result.get('feature_ranking', []),
        'insights': block2_result.get('insights', []),
        'total_trades': block2_result.get('total_trades', 0),
        'outcome_stats': block2_result.get('outcome_stats', {}),
        'danger_mode': active_danger_mode,
        'danger_mode_label': danger_mode_labels.get(active_danger_mode, active_danger_mode),
        'timeframes': config['timeframes'],
        # 新增：双模式完整数据
        'danger_trees': block2_result.get('danger_trees', {}),
        'mode_results': block2_result.get('mode_results', {}),
        'active_danger_mode': active_danger_mode,
    }

    if block2_result.get('error'):
        logger.info(f"  Block 2 双树: {block2_result['error']}")
    else:
        state_dist = {}
        for s in market_state.get('states', []):
            state_dist[s['id']] = s.get('stats', {}).get('count', 0)
        logger.info(f"  Block 2 双树完成: A={state_dist.get('A', 0)}, "
                    f"B={state_dist.get('B', 0)}, C={state_dist.get('C', 0)}, "
                    f"D={state_dist.get('D', 0)}")

    # ══ Block 3：交叉验证（Block 1 × Block 2 双树特征）══
    # 将双树 feature_importance 转换为 cross_validate_blocks 期望的格式
    cv_trees = {}
    danger_tree = block2_result.get('danger_tree', {})
    opportunity_tree = block2_result.get('opportunity_tree', {})
    if danger_tree.get('feature_importance'):
        cv_trees['danger'] = danger_tree
    if opportunity_tree.get('feature_importance'):
        cv_trees['opportunity'] = opportunity_tree

    block3 = cross_validate_blocks(
        correlation=correlation,
        combination_trees=cv_trees,
    )
    cv_summary = block3.get('summary', {})
    logger.info(f"  Block 3 交叉验证: {cv_summary.get('overlap_count', 0)} 重叠, "
                f"{cv_summary.get('block1_only_count', 0)} 仅B1, "
                f"{cv_summary.get('block2_only_count', 0)} 仅B2, "
                f"一致率={cv_summary.get('agreement_ratio', 0):.1%}")

    logger.info(f"回归分析完成: {strategy_name}"
                f"{' [' + selected_group + ']' if selected_group else ''}")

    result = {
        'analysis_groups': available_groups,
        'group_decision_counts': group_decision_counts,
        'selected_group': selected_group,
        'config': config,
        'correlation': correlation,
        'bucket_analyses': bucket_analyses,
        'insights': insights,
        'feature_meta': REGRESSION_FEATURES,
        'stats': stats,
        'reliability_diagnosis': reliability,
        'market_state': market_state,
        'cross_validation': block3,
        'matched_decisions': matched,  # 供按需分桶 API 使用
    }

    # 缓存完整结果供调仓页面读取
    sid = strategy_config.get('id')
    if sid is not None:
        _regression_result_cache[f"regression_{sid}"] = result
        # 持久化当前分析组的 ABCD 结果（累积式）
        group_label = selected_group or '全部'
        save_regression_abcd(sid, group_label, market_state)

    return result


# ════════════════════════════════════════
# 市场状态模式 — 双树非对称分类
# ════════════════════════════════════════

# 指标含义映射：用于自动生成状态描述
_INDICATOR_MEANING = {
    'rsi_14':              {'high': '超买/过热', 'low': '超卖/低估'},
    'adx_14':              {'high': '强趋势', 'low': '弱趋势/盘整'},
    'di_spread':           {'high': '多头强势', 'low': '空头强势'},
    'ema_trend_short':     {'high': '短期上行', 'low': '短期下行'},
    'ema_trend_long':      {'high': '长期偏多', 'low': '长期偏空'},
    'price_vs_ema50_pct':  {'high': '偏离均线过远', 'low': '回归均线'},
    'ema15_slope_pct':     {'high': 'EMA加速上行', 'low': 'EMA加速下行'},
    'ema50_slope_pct':     {'high': '中期趋势走强', 'low': '中期趋势走弱'},
    'rsi_roc':             {'high': 'RSI快速上升', 'low': 'RSI快速下降'},
    'adx_roc':             {'high': '趋势加速', 'low': '趋势减速'},
    'macd_hist_norm':      {'high': 'MACD柱放大', 'low': 'MACD柱缩小'},
    'macd_cross_dist':     {'high': '远离交叉', 'low': '接近交叉'},
    'consecutive_candles': {'high': '连续阳线', 'low': '连续阴线'},
    'atr_pct':             {'high': '高波动', 'low': '低波动'},
    'atr_roc_pct':         {'high': '波动急升', 'low': '波动萎缩'},
    'tr_ratio':            {'high': '异常大波幅', 'low': '正常波幅'},
    'boll_position':       {'high': '布林上轨', 'low': '布林下轨'},
    'volume_ratio':        {'high': '放量', 'low': '缩量'},
    'vol_price_divergence':{'high': '量价背离', 'low': '量价同步'},
    'obv_trend':           {'high': 'OBV走强', 'low': 'OBV走弱'},
    'btc_return_pct':      {'high': 'BTC上涨', 'low': 'BTC下跌'},
    'btc_correlation':     {'high': '与BTC同步', 'low': '与BTC脱钩'},
}


def _describe_condition(feature_key_with_tf: str, threshold: float, direction: str) -> str:
    """
    将决策树分裂条件转换为人类可读描述。
    feature_key_with_tf: 'rsi_14.4H' 格式
    direction: 'le' (≤) 或 'gt' (>)
    """
    parts = feature_key_with_tf.split('.')
    fk = parts[0] if parts else feature_key_with_tf
    tf = parts[1] if len(parts) > 1 else ''

    meta = REGRESSION_FEATURES.get(fk, {})
    label = meta.get('label', fk)
    if tf:
        label = f"{label}.{tf}"
    meaning = _INDICATOR_MEANING.get(fk, {})

    if direction == 'le':
        desc = meaning.get('low', '偏低')
        return f"{label} ≤ {threshold:.2f}（{desc}）"
    else:
        desc = meaning.get('high', '偏高')
        return f"{label} > {threshold:.2f}（{desc}）"


def _extract_tree_rules(tree, feature_names: list, feature_keys: list) -> list:
    """
    从 sklearn 决策树中提取人类可读规则。

    返回每个叶节点的规则:
    [
        {
            'leaf_id': int,
            'conditions': [{'feature': key, 'feature_label': str, 'op': 'le'|'gt', 'threshold': float, 'description': str}],
            'condition_text': '完整条件文本',
            'sample_count': int,
            'positive_rate': float,  # 正例比例
            'positive_count': int,
        },
        ...
    ]
    """
    tree_ = tree.tree_
    rules = []

    def recurse(node_id, path):
        if tree_.feature[node_id] < 0:
            # 叶节点
            sample_counts = tree_.value[node_id][0]
            total = int(sum(sample_counts))
            positive = int(sample_counts[1]) if len(sample_counts) > 1 else 0
            rate = positive / total * 100 if total > 0 else 0

            conditions = []
            for feat_idx, threshold, direction in path:
                fk = feature_keys[feat_idx]  # 'rsi_14.4H' 格式
                fl = feature_names[feat_idx]
                desc = _describe_condition(fk, float(threshold), direction)
                conditions.append({
                    'feature': fk,
                    'feature_label': fl,
                    'op': direction,
                    'threshold': round(float(threshold), 4),
                    'description': desc,
                })

            cond_text = ' AND '.join(c['description'] for c in conditions) if conditions else '所有交易'

            rules.append({
                'leaf_id': int(node_id),
                'conditions': conditions,
                'condition_text': cond_text,
                'sample_count': int(total),
                'positive_rate': round(float(rate), 1),
                'positive_count': int(positive),
            })
        else:
            feat_idx = tree_.feature[node_id]
            threshold = tree_.threshold[node_id]
            recurse(tree_.children_left[node_id], path + [(feat_idx, threshold, 'le')])
            recurse(tree_.children_right[node_id], path + [(feat_idx, threshold, 'gt')])

    recurse(0, [])
    return rules


def _fix_rule_stats(rules: list, leaf_ids: np.ndarray, y_true: np.ndarray):
    """
    修正决策树规则中的样本统计。
    class_weight='balanced' 会扭曲树内部的 value 数组，
    这里用实际的样本分配重新计算每个叶的真实样本数和正例率。
    """
    leaf_stats = defaultdict(lambda: [0, 0])  # {leaf_id: [positive, total]}
    for i in range(len(leaf_ids)):
        lid = int(leaf_ids[i])
        leaf_stats[lid][1] += 1
        if y_true[i] == 1:
            leaf_stats[lid][0] += 1

    for rule in rules:
        lid = rule['leaf_id']
        if lid in leaf_stats:
            pos, total = leaf_stats[lid]
            rule['sample_count'] = int(total)
            rule['positive_count'] = int(pos)
            rule['positive_rate'] = round(float(pos / total * 100), 1) if total > 0 else 0.0


def _build_analysis_group_map(strategy_config: dict) -> Dict[str, List[str]]:
    """
    从 sub_strategy_config 中提取分析组映射。

    支持两种分析组配置方式：
    1. 子策略级：sub_strategy_config 中每个子策略的 analysis_group 字段
    2. 策略级：default_analysis_group 字段（无子策略或单组策略适用）

    Returns
    -------
    dict
        {analysis_group_name: [sub_strategy_name, ...]}
        无分析组定义 → {'全部': []}
    """
    sub_cfg = strategy_config.get('sub_strategy_config', {})
    if not sub_cfg:
        # 无子策略时，检查策略级 default_analysis_group
        default_group = strategy_config.get('default_analysis_group')
        if default_group:
            return {default_group: []}
        return {'全部': []}

    group_map = defaultdict(list)
    has_groups = False
    for sub_name, sub_info in sub_cfg.items():
        ag = sub_info.get('analysis_group')
        if ag:
            group_map[ag].append(sub_name)
            has_groups = True
        else:
            group_map['全部'].append(sub_name)

    # 如果没有任何 analysis_group 定义，退化为单组
    if not has_groups:
        return {'全部': []}

    # 把没有 analysis_group 的子策略归入"全部"组（如果有的话）
    # 正常情况下不应该出现混合（部分有、部分没有），但做防御
    return dict(group_map)


def resolve_analysis_groups(strategy_config: dict) -> dict:
    """
    解析策略的分析组结构（公开接口）。

    Returns
    -------
    dict
        {
            'available_groups': list[str],   # 可用分析组名列表（有序）
            'group_map': dict,               # {组名: [子策略名, ...]}
            'has_groups': bool,              # 是否有分析组定义
        }
    """
    group_map = _build_analysis_group_map(strategy_config)

    # 无分析组：{'全部': []} → available=[], has_groups=False
    if len(group_map) == 1 and '全部' in group_map and not group_map['全部']:
        return {
            'available_groups': [],
            'group_map': {},
            'has_groups': False,
        }

    available = [k for k in group_map if k != '全部']
    # 如果只有 '全部' 组且有子策略列表，说明无 analysis_group 字段
    if not available and group_map.get('全部'):
        return {
            'available_groups': [],
            'group_map': {},
            'has_groups': False,
        }

    return {
        'available_groups': available,
        'group_map': group_map,
        'has_groups': True,
    }


def filter_group_decisions(
    matched_decisions: list,
    group_name: str,
    group_map: dict,
) -> list:
    """
    按分析组筛选决策。

    Parameters
    ----------
    matched_decisions : list
        Block 0 输出的带特征决策列表
    group_name : str or None
        分析组名。None 时返回全部
    group_map : dict
        resolve_analysis_groups() 返回的 group_map

    Returns
    -------
    list
        筛选后的决策列表
    """
    if not group_name or not group_map:
        return matched_decisions

    sub_list = group_map.get(group_name, [])
    if not sub_list:
        return matched_decisions

    sub_set = set(sub_list)
    return [d for d in matched_decisions if d.get('sub_strategy', '') in sub_set]


def build_group_config(
    group_decisions: list,
    base_config: dict,
    metrics: dict,
    strategy_config: dict,
    group_sub_strategies: list,
) -> dict:
    """
    从分析组决策重算配置（阈值独立于全局基线）。

    保留 base_config 的 timeframes, pair。
    重算 outcome_types 阈值和 core_type。

    Parameters
    ----------
    group_decisions : list
        该分析组的决策列表
    base_config : dict
        Block 0 的基线配置
    metrics : dict
        全局指标（用于 WR 推断等）
    strategy_config : dict
        策略配置
    group_sub_strategies : list
        该组包含的子策略名列表

    Returns
    -------
    dict
        组级配置
    """
    if not group_decisions:
        return base_config

    # 用组决策重算阈值
    group_cfg = build_analysis_config(
        group_decisions, metrics, strategy_config,
        sub_strategy_filter=group_sub_strategies,
    )

    # 保持 timeframes 和 pair 不变（这些是策略级的）
    group_cfg['timeframes'] = base_config['timeframes']
    group_cfg['pair'] = base_config['pair']

    return group_cfg


def relabel_outcome_types(decisions: list, group_config: dict) -> list:
    """
    用组级配置重新标注决策的 _outcome_labels。

    ⚠️ 创建每个决策的浅拷贝，绝不修改原始对象（保护 Block 0 缓存）。

    Parameters
    ----------
    decisions : list
        原始决策列表（来自 Block 0 缓存）
    group_config : dict
        组级配置（含组级 outcome_types 阈值）

    Returns
    -------
    list
        重新标注后的决策列表（新对象）
    """
    return label_outcome_types(decisions, group_config)


# ════════════════════════════════════════
# Block 2：逻辑组合回归（5 棵独立决策树）
# ════════════════════════════════════════

# 结果类型元信息（中文标签 + 最低样本数）
_OUTCOME_TYPE_META = {
    'big_loss':       {'label': '巨亏', 'min_samples': 5},
    'high_mae':       {'label': '高浮亏', 'min_samples': 5},
    'streak_start':   {'label': '连亏起始', 'min_samples': 5},
    'big_winner':     {'label': '大赢家', 'min_samples': 5},
    'winner_drought': {'label': '大赢家干旱', 'min_samples': 5},
}


def _build_feature_matrix(matched_decisions: list, feature_cols: list):
    """
    从匹配后的决策构建特征矩阵 X 和有效决策列表。

    Returns
    -------
    tuple: (X: np.ndarray, valid_decisions: list, feature_names: list, feature_keys: list)
           X 为空时返回 (None, [], [], [])
    """
    X_rows = []
    valid_decisions = []

    for d in matched_decisions:
        tf_features = d.get('_tf_features', {})
        if not tf_features:
            continue

        row = []
        has_data = False
        for fk, tf, col, _ in feature_cols:
            val = tf_features.get(tf, {}).get(col)
            row.append(val if val is not None else np.nan)
            if val is not None:
                has_data = True

        if not has_data:
            continue

        X_rows.append(row)
        valid_decisions.append(d)

    if len(X_rows) < 30:
        return None, valid_decisions, [], []

    X = np.array(X_rows)
    feature_names = [fc[3] for fc in feature_cols]
    feature_keys = [f"{fc[0]}.{fc[1]}" for fc in feature_cols]

    # NaN → 列中位数填充
    col_medians = np.nanmedian(X, axis=0)
    for j in range(X.shape[1]):
        mask = np.isnan(X[:, j])
        X[mask, j] = col_medians[j] if not np.isnan(col_medians[j]) else 0.0

    return X, valid_decisions, feature_names, feature_keys


def _train_single_outcome_tree(
    X: np.ndarray,
    y: np.ndarray,
    feature_names: list,
    feature_keys: list,
    outcome_type: str,
    group_label: str = '',
) -> dict:
    """
    训练单棵结果类型决策树。

    Returns
    -------
    dict  含 rules, accuracy, feature_importance, validation, positive_count/rate, skipped
    """
    from sklearn.tree import DecisionTreeClassifier

    positive_count = int(y.sum())
    min_samples = _OUTCOME_TYPE_META.get(outcome_type, {}).get('min_samples', 5)
    label = _OUTCOME_TYPE_META.get(outcome_type, {}).get('label', outcome_type)

    if positive_count < min_samples:
        logger.info(f"  [{group_label}] {label}树: 样本不足({positive_count}), 跳过")
        return {
            'skipped': True,
            'reason': f'样本不足({positive_count})，至少需要{min_samples}',
            'positive_count': positive_count,
            'positive_rate': round(float(positive_count / len(y) * 100), 1) if len(y) > 0 else 0,
            'rules': [],
            'accuracy': 0,
            'feature_importance': [],
        }

    tree_params = {
        'max_depth': 2,
        'min_samples_leaf': max(10, len(y) // 20),
        'class_weight': 'balanced',
        'random_state': 42,
    }

    dt = DecisionTreeClassifier(**tree_params)
    dt.fit(X, y)
    acc = round(dt.score(X, y) * 100, 1)

    # walk-forward 验证
    validation = None
    split = int(len(X) * 0.7)
    if split >= 30 and (len(X) - split) >= 10:
        y_tr, y_te = y[:split], y[split:]
        if y_tr.sum() >= 3 and y_te.sum() >= 1:
            dt_val = DecisionTreeClassifier(**tree_params)
            dt_val.fit(X[:split], y_tr)
            train_acc = round(dt_val.score(X[:split], y_tr) * 100, 1)
            test_acc = round(dt_val.score(X[split:], y_te) * 100, 1)
            overfit_gap = round(train_acc - test_acc, 1)
            validation = {
                'train_accuracy': train_acc, 'test_accuracy': test_acc,
                'overfit_gap': overfit_gap, 'is_reliable': overfit_gap <= 10.0,
                'train_size': split, 'test_size': len(X) - split,
            }

    # 提取规则
    rules = _extract_tree_rules(dt, feature_names, feature_keys)
    rules.sort(key=lambda r: -r['positive_rate'])

    # 修正 balanced 导致的统计偏差
    leaf_ids = dt.apply(X)
    _fix_rule_stats(rules, leaf_ids, y)

    # 特征重要性
    importances = dt.feature_importances_
    top_feats = sorted(
        [(feature_keys[i], feature_names[i], float(importances[i]))
         for i in range(len(importances)) if importances[i] > 0],
        key=lambda x: -x[2]
    )

    logger.info(f"  [{group_label}] {label}树: {positive_count}/{len(y)} "
                f"({positive_count/len(y)*100:.1f}%), acc={acc}%, "
                f"特征={[f[0] for f in top_feats[:3]]}")

    return {
        'skipped': False,
        'rules': rules,
        'accuracy': float(acc),
        'validation': validation,
        'feature_importance': [
            {'feature': f[0], 'label': f[1], 'importance': round(float(f[2]), 3)}
            for f in top_feats
        ],
        'used_features': [f[0] for f in top_feats],
        'positive_count': int(positive_count),
        'positive_rate': round(float(positive_count / len(y) * 100), 1),
    }


def _analyze_leaf_buckets(leaf_decisions: list, all_decisions: list, config: dict) -> dict:
    """
    分析一个叶节点内各结果类型的发生率 vs 全局基线。

    Returns
    -------
    dict  {outcome_type: {'rate': float, 'baseline': float, 'deviation': float, 'count': int}}
    """
    outcome_types = config.get('outcome_types', {})
    total_n = len(all_decisions)
    leaf_n = len(leaf_decisions)

    if leaf_n == 0 or total_n == 0:
        return {}

    result = {}
    for ot_key in outcome_types:
        # 全局基线
        base_count = sum(1 for d in all_decisions
                         if d.get('_outcome_labels', {}).get(ot_key, False))
        base_rate = base_count / total_n * 100

        # 叶节点内发生率
        leaf_count = sum(1 for d in leaf_decisions
                         if d.get('_outcome_labels', {}).get(ot_key, False))
        leaf_rate = leaf_count / leaf_n * 100

        # 偏差 = 叶节点发生率 / 基线发生率
        deviation = round(leaf_rate / base_rate, 2) if base_rate > 0 else None

        result[ot_key] = {
            'rate': round(leaf_rate, 1),
            'baseline': round(base_rate, 1),
            'deviation': deviation,
            'count': leaf_count,
        }

    return result


def train_outcome_trees(
    matched_decisions: list,
    config: dict,
    analysis_group: str = None,
    strategy_config: dict = None,
) -> dict:
    """
    Block 2：逻辑组合回归 — 每种结果类型训练独立决策树。

    Parameters
    ----------
    matched_decisions : list
        Block 0 输出的 matched_decisions（含 _tf_features, _outcome_labels）
    config : dict
        Block 0 输出的 config（含 outcome_types, timeframes）
    analysis_group : str, optional
        分析组名（None = 全部交易）
    strategy_config : dict, optional
        策略配置（用于获取分析组映射）

    Returns
    -------
    dict
        {
            'trees': {outcome_type: tree_result_dict, ...},
            'combination_matrix': [条件组合 × 结果类型偏差],
            'feature_cols': [(fk, tf, col, label), ...],
            'total_trades': int,
        }
    """
    group_label = analysis_group or '全部'
    logger.info(f"Block 2 开始: {group_label}")

    # ── 筛选分析组交易 ──
    if analysis_group and strategy_config:
        group_map = _build_analysis_group_map(strategy_config)
        sub_list = group_map.get(analysis_group, [])
        if sub_list:
            sub_set = set(sub_list)
            group_decisions = [d for d in matched_decisions
                               if d.get('sub_strategy', '') in sub_set]
        else:
            group_decisions = matched_decisions
    else:
        group_decisions = matched_decisions

    # ── 构建特征列 ──
    feature_cols = []
    for tf in config['timeframes']:
        for fk, fmeta in REGRESSION_FEATURES.items():
            col = fmeta['col']
            label = f"{fmeta['label']}.{tf}"
            feature_cols.append((fk, tf, col, label))

    # ── 构建特征矩阵 ──
    X, valid_decisions, feature_names, feature_keys = _build_feature_matrix(
        group_decisions, feature_cols
    )

    if X is None:
        logger.info(f"  [{group_label}] 样本不足(<30), Block 2 跳过")
        return {
            'trees': {ot: {'skipped': True, 'reason': f'总样本不足({len(valid_decisions)}笔)',
                           'rules': [], 'accuracy': 0, 'feature_importance': [],
                           'positive_count': 0, 'positive_rate': 0}
                      for ot in config.get('outcome_types', {})},
            'combination_matrix': [],
            'feature_cols': feature_cols,
            'total_trades': len(valid_decisions),
        }

    # ── 对每种结果类型独立训练 ──
    trees = {}
    for ot_key in config.get('outcome_types', {}):
        y = np.array([1 if d.get('_outcome_labels', {}).get(ot_key, False) else 0
                       for d in valid_decisions])
        tree_result = _train_single_outcome_tree(
            X, y, feature_names, feature_keys,
            outcome_type=ot_key, group_label=group_label,
        )
        trees[ot_key] = tree_result

    # ── 构建组合矩阵 ──
    combination_matrix = _build_combination_matrix(trees, valid_decisions, config)

    logger.info(f"Block 2 完成: {group_label}, "
                f"{sum(1 for t in trees.values() if not t.get('skipped'))} 棵树训练成功, "
                f"{len(combination_matrix)} 个组合条件")

    return {
        'trees': trees,
        'combination_matrix': combination_matrix,
        'feature_cols': feature_cols,
        'total_trades': len(valid_decisions),
    }


def _build_combination_matrix(trees: dict, valid_decisions: list, config: dict) -> list:
    """
    构建组合矩阵：Y=叶节点条件（跨树去重），X=结果类型，值=偏差。

    Returns
    -------
    list[dict]
        每个 dict: {
            'condition_text': str,
            'source_tree': str,  # 来源树（结果类型）
            'sample_count': int,
            'outcome_deviations': {outcome_type: deviation_float, ...},
        }
    """
    matrix = []
    seen_conditions = set()  # 用于去重

    for ot_key, tree_result in trees.items():
        if tree_result.get('skipped'):
            continue

        for rule in tree_result.get('rules', []):
            cond_text = rule.get('condition_text', '')
            if not cond_text or cond_text in seen_conditions:
                continue
            seen_conditions.add(cond_text)

            # 找出满足这个叶节点条件的交易
            leaf_decisions = _match_rule_decisions(rule, valid_decisions)
            if not leaf_decisions:
                continue

            # 计算该条件下所有结果类型的偏差
            deviations = _analyze_leaf_buckets(leaf_decisions, valid_decisions, config)

            matrix.append({
                'condition_text': cond_text,
                'source_tree': ot_key,
                'sample_count': len(leaf_decisions),
                'outcome_deviations': {
                    ok: dv.get('deviation') for ok, dv in deviations.items()
                },
            })

    # 按最大偏差排序（最有信息量的在前）
    def _max_deviation(item):
        devs = [abs(v - 1.0) for v in item['outcome_deviations'].values()
                if v is not None]
        return max(devs) if devs else 0

    matrix.sort(key=_max_deviation, reverse=True)
    return matrix


def _match_rule_decisions(rule: dict, decisions: list) -> list:
    """
    根据叶节点规则条件筛选满足的决策。

    Parameters
    ----------
    rule : dict
        含 conditions: [{'feature': 'rsi_14.4H', 'op': 'le'|'gt', 'threshold': float}]
    decisions : list
        有效决策列表（含 _tf_features）
    """
    matched = []
    conditions = rule.get('conditions', [])
    if not conditions:
        return decisions  # 无条件 = 全部匹配

    for d in decisions:
        tf_features = d.get('_tf_features', {})
        all_match = True
        for cond in conditions:
            feat_key = cond['feature']  # 'rsi_14.4H'
            parts = feat_key.split('.')
            fk = parts[0] if parts else feat_key
            tf = parts[1] if len(parts) > 1 else ''

            # 获取该特征的列名
            fmeta = REGRESSION_FEATURES.get(fk, {})
            col = fmeta.get('col', fk)

            val = tf_features.get(tf, {}).get(col)
            if val is None:
                all_match = False
                break

            threshold = cond['threshold']
            if cond['op'] == 'le':
                if val > threshold:
                    all_match = False
                    break
            else:  # 'gt'
                if val <= threshold:
                    all_match = False
                    break

        if all_match:
            matched.append(d)

    return matched


def _train_one_danger_tree(
    X, y_d, feature_names, feature_keys, tree_params, walk_forward_fn, group_label, mode_label,
):
    """训练单棵危险树，返回 (result_dict, predictions, leaf_ids, positive_count)。"""
    from sklearn.tree import DecisionTreeClassifier

    danger_count = int(y_d.sum())
    logger.info(f"  [{group_label}] {mode_label} 危险样本: {danger_count}/{len(y_d)} "
                f"({danger_count / len(y_d) * 100:.1f}%)")

    empty_result = {'rules': [], 'accuracy': 0, 'feature_importance': [], 'used_features': []}
    if danger_count < 5:
        return empty_result, np.zeros(len(X)), np.zeros(len(X), dtype=int), danger_count

    dt = DecisionTreeClassifier(**tree_params)
    dt.fit(X, y_d)
    acc = round(dt.score(X, y_d) * 100, 1)
    validation = walk_forward_fn(X, y_d, tree_params)
    if validation:
        logger.info(f"  [{group_label}] {mode_label} 危险树验证: "
                    f"训练={validation['train_accuracy']}%, "
                    f"测试={validation['test_accuracy']}%, "
                    f"差距={validation['overfit_gap']}%, "
                    f"可靠={'✅' if validation['is_reliable'] else '⚠️'}")

    rules = _extract_tree_rules(dt, feature_names, feature_keys)
    rules.sort(key=lambda r: -r['positive_rate'])
    importances = dt.feature_importances_
    top_feats = sorted(
        [(feature_keys[i], feature_names[i], float(importances[i]))
         for i in range(len(importances)) if importances[i] > 0],
        key=lambda x: -x[2],
    )
    pred = dt.predict(X)
    leaf = dt.apply(X)
    _fix_rule_stats(rules, leaf, y_d)

    result = {
        'rules': rules,
        'accuracy': float(acc),
        'validation': validation,
        'feature_importance': [
            {'feature': f[0], 'label': f[1], 'importance': round(float(f[2]), 3)}
            for f in top_feats
        ],
        'used_features': [f[0] for f in top_feats],
        'positive_count': int(danger_count),
        'positive_rate': round(float(danger_count / len(y_d) * 100), 1),
    }
    return result, pred, leaf, danger_count


def _compute_abcd(
    valid_decisions, danger_pred, danger_leaf, opp_pred,
    y_d, danger_count, danger_result, opportunity_result,
    feature_names, feature_keys,
):
    """
    用一棵危险树的预测 + 机会树的预测，计算 ABCD 四档状态。
    返回 (states_info, trade_states)。
    """
    trade_states = {}
    state_trades = {'D': [], 'C': [], 'A': [], 'B': []}
    state_danger_actual = {'D': 0, 'C': 0, 'A': 0, 'B': 0}  # 每档实际巨亏笔数

    # ── C/D 分裂逻辑 ──
    worst_leaf = None
    if danger_count >= 5:
        leaf_actual_rates = {}
        for i in range(len(valid_decisions)):
            if int(danger_pred[i]) == 1:
                lid = int(danger_leaf[i])
                if lid not in leaf_actual_rates:
                    leaf_actual_rates[lid] = [0, 0]
                leaf_actual_rates[lid][1] += 1
                if y_d[i] == 1:
                    leaf_actual_rates[lid][0] += 1

        worst_rate = -1
        for lid, (dc, tc) in leaf_actual_rates.items():
            rate = dc / tc if tc > 0 else 0
            if rate > worst_rate:
                worst_rate = rate
                worst_leaf = lid

    # ── 逐笔分配 ──
    for i, d in enumerate(valid_decisions):
        did = d.get('decision_id', i)
        is_pred_danger = int(danger_pred[i]) == 1
        is_pred_opp = int(opp_pred[i]) == 1

        if is_pred_danger:
            lid = int(danger_leaf[i])
            state = 'D' if lid == worst_leaf else 'C'
        elif is_pred_opp:
            state = 'A'
        else:
            state = 'B'

        trade_states[str(did)] = state
        state_trades[state].append(d)
        if y_d[i] == 1:
            state_danger_actual[state] += 1

    # ── 统计每个状态的表现 ──
    states_info = []
    state_meta = {
        'D': {'name': '极度恐惧', 'color': '#dc2626', 'emoji': '🔴', 'default_position': 50},
        'C': {'name': '恐惧', 'color': '#f59e0b', 'emoji': '🟡', 'default_position': 80},
        'B': {'name': '一般', 'color': '#3b82f6', 'emoji': '🔵', 'default_position': 100},
        'A': {'name': '理想', 'color': '#10b981', 'emoji': '🟢', 'default_position': 130},
    }

    for state_id in ['A', 'B', 'C', 'D']:
        trades = state_trades[state_id]
        count = len(trades)
        if count == 0:
            states_info.append({
                'id': state_id,
                **state_meta[state_id],
                'rule_source': 'danger' if state_id in ('C', 'D') else 'opportunity' if state_id == 'A' else 'default',
                'conditions': [],
                'condition_text': '无匹配交易',
                'stats': {'count': 0, 'win_rate': 0, 'avg_pnl': 0, 'total_pnl': 0, 'actual_danger_count': 0},
            })
            continue

        wins = sum(1 for t in trades if t.get('is_win', False))
        pnls = [t.get('pnl_pct_capital', 0) or 0 for t in trades]
        avg_pnl = float(np.mean(pnls)) if pnls else 0

        rule = None
        if state_id in ('D', 'C') and danger_count >= 5:
            if state_id == 'D' and worst_leaf is not None:
                rule = next((r for r in danger_result.get('rules', [])
                             if r['leaf_id'] == worst_leaf), None)
            elif state_id == 'C':
                other_rules = [r for r in danger_result.get('rules', [])
                               if r['leaf_id'] != worst_leaf and r['sample_count'] > 0]
                rule = max(other_rules, key=lambda r: r['sample_count']) if other_rules else None
        elif state_id == 'A':
            opp_rules = opportunity_result.get('rules', [])
            pos_rules = [r for r in opp_rules if r['positive_rate'] > 10]
            rule = pos_rules[0] if pos_rules else None

        states_info.append({
            'id': state_id,
            **state_meta[state_id],
            'rule_source': 'danger' if state_id in ('C', 'D') else 'opportunity' if state_id == 'A' else 'default',
            'conditions': rule['conditions'] if rule else [],
            'condition_text': rule['condition_text'] if rule else '其他所有交易',
            'stats': {
                'count': int(count),
                'win_rate': round(float(wins / count * 100), 1) if count else 0,
                'avg_pnl': round(float(avg_pnl), 3),
                'total_pnl': round(float(sum(pnls)), 2),
                'actual_danger_count': int(state_danger_actual[state_id]),
            },
        })

    return states_info, trade_states


def _train_group_trees(
    group_decisions: list,
    feature_cols: list,
    active_danger_mode: str = 'big_loss',
    lock_features: list = None,
    group_label: str = '',
) -> dict:
    """
    对一组交易训练 3 棵树（2 棵危险树 + 1 棵机会树），返回双模式 ABCD 状态分配。

    两棵危险树始终都训练：
    - big_loss 模式：big_loss | high_mae | streak_start
    - streak 模式：仅 streak_start
    ABCD 预计算两份，active_danger_mode 决定哪份作为主输出（向后兼容字段）。

    Parameters
    ----------
    group_decisions : list
        已经过标注和特征匹配的交易列表（含 _tf_features, _outcome_labels）
    feature_cols : list
        [(feature_key, timeframe, col_name, display_label), ...]
    active_danger_mode : str
        当前激活的危险模式（'big_loss' 或 'streak'），决定主输出用哪棵树
    lock_features : list, optional
        锁定指标列表
    group_label : str
        日志标签

    Returns
    -------
    dict  含 danger_tree, danger_trees, opportunity_tree, states, trade_states,
          mode_results, active_danger_mode, feature_ranking, insights 等
          或 {'error': '...'} 表示该组样本不足
    """
    from sklearn.tree import DecisionTreeClassifier

    # ── 构建特征矩阵（复用 _build_feature_matrix）──
    X, valid_decisions, feature_names, feature_keys = _build_feature_matrix(
        group_decisions, feature_cols
    )

    if X is None:
        return {
            'error': f'样本不足（{len(valid_decisions)}笔），至少需要30笔',
            'total_trades': len(valid_decisions),
            'trade_states': {},
        }

    # ── 构建标签向量（仅遍历 valid_decisions）──
    y_big_loss = []
    y_streak = []
    y_opportunity = []
    for d in valid_decisions:
        labels = d.get('_outcome_labels', {})
        is_bl = labels.get('big_loss', False) or \
                labels.get('high_mae', False) or \
                labels.get('streak_start', False)
        y_big_loss.append(1 if is_bl else 0)
        y_streak.append(1 if labels.get('streak_start', False) else 0)
        y_opportunity.append(1 if labels.get('big_winner', False) else 0)

    y_bl = np.array(y_big_loss)
    y_sk = np.array(y_streak)
    y_o = np.array(y_opportunity)

    # 锁定特征
    if lock_features:
        lock_set = set(lock_features)
        lock_mask = [i for i, fk in enumerate(feature_keys) if fk in lock_set]
        if lock_mask:
            X = X[:, lock_mask]
            feature_names = [feature_names[i] for i in lock_mask]
            feature_keys = [feature_keys[i] for i in lock_mask]

    # walk-forward 验证辅助函数
    def _walk_forward_validate(X_data, y_data, tp, train_ratio=0.7):
        split = int(len(X_data) * train_ratio)
        if split < 30 or (len(X_data) - split) < 10:
            return None
        X_tr, X_te = X_data[:split], X_data[split:]
        y_tr, y_te = y_data[:split], y_data[split:]
        if y_tr.sum() < 3 or y_te.sum() < 1:
            return None
        dt_val = DecisionTreeClassifier(**tp)
        dt_val.fit(X_tr, y_tr)
        train_acc = round(dt_val.score(X_tr, y_tr) * 100, 1)
        test_acc = round(dt_val.score(X_te, y_te) * 100, 1)
        overfit_gap = round(train_acc - test_acc, 1)
        return {
            'train_accuracy': train_acc, 'test_accuracy': test_acc,
            'overfit_gap': overfit_gap, 'is_reliable': overfit_gap <= 10.0,
            'train_size': split, 'test_size': len(X_data) - split,
        }

    tree_params = {
        'max_depth': 2,
        'min_samples_leaf': max(10, len(X) // 20),
        'class_weight': 'balanced',
        'random_state': 42,
    }

    # ══ 训练 2 棵危险树 ══
    danger_modes = {
        'big_loss': y_bl,
        'streak': y_sk,
    }
    danger_trees = {}
    danger_preds = {}
    danger_leafs = {}
    danger_counts = {}

    for mode, y_d in danger_modes.items():
        result, pred, leaf, cnt = _train_one_danger_tree(
            X, y_d, feature_names, feature_keys, tree_params,
            _walk_forward_validate, group_label, mode,
        )
        danger_trees[mode] = result
        danger_preds[mode] = pred
        danger_leafs[mode] = leaf
        danger_counts[mode] = cnt

    # ══ 训练机会树（只有 1 棵，与危险模式无关）══
    opportunity_count = int(y_o.sum())
    logger.info(f"  [{group_label}] 机会样本: {opportunity_count}/{len(y_o)} "
                f"({opportunity_count / len(y_o) * 100:.1f}%)")

    opportunity_result = {'rules': [], 'accuracy': 0, 'feature_importance': [], 'used_features': []}
    if opportunity_count >= 3:
        dt_opp = DecisionTreeClassifier(**tree_params)
        dt_opp.fit(X, y_o)
        opp_acc = round(dt_opp.score(X, y_o) * 100, 1)
        opp_validation = _walk_forward_validate(X, y_o, tree_params)
        if opp_validation:
            logger.info(f"  [{group_label}] 机会树验证: 训练={opp_validation['train_accuracy']}%, "
                        f"测试={opp_validation['test_accuracy']}%, "
                        f"差距={opp_validation['overfit_gap']}%, "
                        f"可靠={'✅' if opp_validation['is_reliable'] else '⚠️'}")

        opp_rules = _extract_tree_rules(dt_opp, feature_names, feature_keys)
        opp_rules.sort(key=lambda r: -r['positive_rate'])
        importances = dt_opp.feature_importances_
        top_feats = sorted(
            [(feature_keys[i], feature_names[i], float(importances[i]))
             for i in range(len(importances)) if importances[i] > 0],
            key=lambda x: -x[2],
        )
        opportunity_result = {
            'rules': opp_rules,
            'accuracy': float(opp_acc),
            'validation': opp_validation,
            'feature_importance': [
                {'feature': f[0], 'label': f[1], 'importance': round(float(f[2]), 3)}
                for f in top_feats
            ],
            'used_features': [f[0] for f in top_feats],
            'positive_count': int(opportunity_count),
            'positive_rate': round(float(opportunity_count / len(y_o) * 100), 1),
        }
        opp_pred = dt_opp.predict(X)
        opp_leaf = dt_opp.apply(X)
        _fix_rule_stats(opp_rules, opp_leaf, y_o)
    else:
        opp_pred = np.zeros(len(X))

    # ══ 对每种危险模式计算 ABCD ══
    mode_results = {}
    for mode in ('big_loss', 'streak'):
        y_d = danger_modes[mode]
        states_info, ts = _compute_abcd(
            valid_decisions, danger_preds[mode], danger_leafs[mode], opp_pred,
            y_d, danger_counts[mode], danger_trees[mode], opportunity_result,
            feature_names, feature_keys,
        )
        danger_labels = {
            str(d.get('decision_id', '')): bool(y_d[i] == 1)
            for i, d in enumerate(valid_decisions)
        }
        mode_results[mode] = {
            'states': states_info,
            'trade_states': ts,
            'danger_labels': danger_labels,
        }
        dist = {s['id']: s['stats']['count'] for s in states_info}
        logger.info(f"  [{group_label}] {mode} ABCD: A={dist.get('A', 0)}, B={dist.get('B', 0)}, "
                    f"C={dist.get('C', 0)}, D={dist.get('D', 0)}")

    # ── active mode 的数据作为主输出 ──
    if active_danger_mode not in mode_results:
        active_danger_mode = 'big_loss'
    active = mode_results[active_danger_mode]
    active_danger_result = danger_trees[active_danger_mode]

    # ── 综合特征排名（用 active 模式的危险树 + 机会树）──
    all_importance = {}
    for item in active_danger_result.get('feature_importance', []):
        key = item['feature']
        all_importance[key] = all_importance.get(key, 0) + item['importance']
    for item in opportunity_result.get('feature_importance', []):
        key = item['feature']
        all_importance[key] = all_importance.get(key, 0) + item['importance']

    feature_ranking = sorted(
        [{'feature': k, 'label': feature_names[feature_keys.index(k)] if k in feature_keys else k,
          'importance': round(v, 3)}
         for k, v in all_importance.items()],
        key=lambda x: -x['importance'],
    )

    # ── 语义重叠洞察（用 active 模式）──
    insights = []
    state_stats_map = {s['id']: s['stats'] for s in active['states']}
    _a_stats = state_stats_map.get('A', {})
    _b_stats = state_stats_map.get('B', {})
    _d_stats = state_stats_map.get('D', {})

    if (_a_stats.get('count', 0) == 0
            and _d_stats.get('count', 0) > 0
            and _b_stats.get('count', 0) > 0
            and _d_stats.get('avg_pnl', 0) > _b_stats.get('avg_pnl', 0)):
        insights.append({
            'type': 'semantic_overlap',
            'severity': 'warning',
            'title': '机会-风险环境重叠',
            'text': ('该分析组的机会环境与风险环境高度重叠，不存在低风险高收益的独立区间。'
                     '调仓时应关注风险承受能力而非环境选择。'),
            'evidence': {
                'a_count': _a_stats.get('count', 0),
                'd_count': _d_stats.get('count', 0),
                'd_avg_pnl': _d_stats.get('avg_pnl', 0),
                'd_win_rate': _d_stats.get('win_rate', 0),
                'b_avg_pnl': _b_stats.get('avg_pnl', 0),
            },
        })

    return {
        # 向后兼容字段（active 模式）
        'danger_tree': active_danger_result,
        'opportunity_tree': opportunity_result,
        'states': active['states'],
        'trade_states': active['trade_states'],
        'feature_ranking': feature_ranking,
        'insights': insights,
        'total_trades': int(len(valid_decisions)),
        'outcome_stats': {
            'danger_count': int(danger_counts[active_danger_mode]),
            'danger_rate': round(float(danger_counts[active_danger_mode] / len(y_bl) * 100), 1) if len(y_bl) > 0 else 0,
            'opportunity_count': int(opportunity_count),
            'opportunity_rate': round(float(opportunity_count / len(y_o) * 100), 1) if len(y_o) > 0 else 0,
        },
        # 新增：双模式完整数据
        'danger_trees': danger_trees,
        'mode_results': mode_results,
        'active_danger_mode': active_danger_mode,
    }


