"""
调仓交易清单 CRUD + 对比工具
============================
管理调仓方案的创建/加载/删除/应用，以及原始 vs 调仓后的指标对比。

消费者:
    - blueprints/rebalance.py  → list/load/delete/apply/compare
    - core/group_rebalance.py  → apply_rebalance_to_decisions
"""

import os
import json
import copy
import logging
from typing import List, Optional

from config import REBALANCED_DIR

log = logging.getLogger('greyfog.regime_trade_analyzer')


# ════════════════════════════════════════════════════════════════
# 调仓交易清单：生成 / 加载 / 应用
# ════════════════════════════════════════════════════════════════

def list_rebalanced(strategy_id: int) -> List[dict]:
    """列出某策略的所有调仓方案（按创建时间倒序）。

    同时匹配两种文件前缀：
    - rb_{strategy_id}_  → 旧9场景方案 (mode='scenario')
    - ms_{strategy_id}_  → A/B/C/D 市场状态方案 (mode='market_state')
    """
    result = []
    if not os.path.isdir(REBALANCED_DIR):
        return result
    prefixes = {
        f'rb_{strategy_id}_': 'scenario',
        f'ms_{strategy_id}_': 'market_state',
    }
    for fname in os.listdir(REBALANCED_DIR):
        if not fname.endswith('.json'):
            continue
        matched_mode = None
        for pfx, mode in prefixes.items():
            if fname.startswith(pfx):
                matched_mode = mode
                break
        if matched_mode is None:
            continue
        fpath = os.path.join(REBALANCED_DIR, fname)
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                meta = json.load(f)
            item = {
                'id': meta['id'],
                'mode': meta.get('mode', matched_mode),
                'custom_name': meta.get('custom_name', ''),
                'created_at': meta.get('created_at', ''),
                'total_decisions': meta.get('total_decisions', 0),
            }
            # 旧方案字段兼容
            if matched_mode == 'scenario':
                item['profile_key'] = meta.get('profile_key', '')
                item['profile_label'] = meta.get('profile_label', '')
                item['matched_decisions'] = meta.get('matched_decisions', 0)
            # A/B/C/D 方案字段
            else:
                item['matched_count'] = meta.get('matched_count', 0)
                item['state_distribution'] = meta.get('state_distribution', {})
                item['state_positions'] = meta.get('state_positions', {})
            result.append(item)
        except Exception:
            log.warning('调仓方案加载失败: %s', fname, exc_info=True)
    result.sort(key=lambda x: x['created_at'], reverse=True)
    return result


def load_rebalanced(rb_id: str) -> Optional[dict]:
    """加载一份调仓清单的完整数据。"""
    fpath = os.path.join(REBALANCED_DIR, f'{rb_id}.json')
    if not os.path.exists(fpath):
        return None
    with open(fpath, 'r', encoding='utf-8') as f:
        return json.load(f)


def delete_rebalanced(rb_id: str) -> bool:
    """删除一份调仓清单。"""
    fpath = os.path.join(REBALANCED_DIR, f'{rb_id}.json')
    if os.path.exists(fpath):
        os.remove(fpath)
        return True
    return False


def apply_rebalance_to_decisions(decisions: List[dict], adjustments: dict) -> List[dict]:
    """
    将调仓系数应用到交易决策列表。

    返回调整后的决策副本（total_pnl_usdt / total_adv_usdt 按仓位比例缩放，
    清除信号资金池使 calculate_metrics 重新构建资金曲线）。
    """
    adjusted = []
    for d in decisions:
        dc = copy.copy(d)
        adj = adjustments.get(str(d['decision_id']), {})
        multiplier = adj.get('position_pct', 100) / 100.0

        dc['total_pnl_usdt'] = round(d['total_pnl_usdt'] * multiplier, 2)
        dc['total_adv_usdt'] = round(d['total_adv_usdt'] * multiplier, 2)
        dc['capital_before'] = None
        dc['capital_after'] = None
        dc['is_win'] = dc['total_pnl_usdt'] > 0
        dc['_position_pct'] = adj.get('position_pct', 100)
        dc['_scenario'] = adj.get('scenario', 'unmatched')
        adjusted.append(dc)
    return adjusted


def compute_comparison(original_metrics: dict, rebalanced_metrics: dict) -> dict:
    """
    计算原始 vs 调仓后的对比数据。
    """
    def _safe_num(v):
        if v is None:
            return 0.0
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    def _delta(key, fmt='pct'):
        o = _safe_num(original_metrics.get(key))
        r = _safe_num(rebalanced_metrics.get(key))
        diff = r - o
        if fmt == 'pct' and o != 0:
            pct_change = diff / abs(o) * 100
        else:
            pct_change = 0
        return {'original': round(o, 4), 'rebalanced': round(r, 4), 'diff': round(diff, 2), 'pct_change': round(pct_change, 1)}

    return {
        'total_pnl': _delta('total_pnl'),
        'total_return_pct': _delta('total_return_pct'),
        'win_rate': _delta('win_rate'),
        'profit_loss_ratio': _delta('profit_loss_ratio'),
        'expected_value': _delta('expected_value'),
        'max_drawdown_pct': _delta('max_drawdown_pct'),
        'max_floating_loss_pct': _delta('max_floating_loss_pct'),
        'sharpe_ratio': _delta('sharpe_ratio'),
        'calmar_ratio': _delta('calmar_ratio'),
        'max_single_loss_pct': _delta('max_single_loss_pct'),
        'avg_pnl_pct': _delta('avg_pnl_pct'),
    }
