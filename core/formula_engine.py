"""
自定义公式引擎（条件表达式）
===========================
用户用「指标 + 时间周期 + 比较运算符 + 阈值」组合成布尔条件，
定义市场状态判定规则，用于 ABCD 综合模式。

示例：「DI差值(1H) < 6.5 且 RSI(14)(4H) < 60」

数据结构：
  {
    "formula_id": "f_3abc1234",
    "name": "弱势市场",
    "color": "#ef4444",
    "logic": "and",
    "conditions": [
      {"indicator": "di_spread", "timeframe": "1H", "operator": "<", "value": 6.5},
      {"indicator": "rsi_14",    "timeframe": "4H", "operator": "<", "value": 60}
    ],
    "created_at": "2026-03-29 10:00:00"
  }

求值入参: tf_snapshot = {timeframe: {indicator: value}}
  例如 {'1H': {'di_spread': 5.0}, '4H': {'rsi_14': 50.0}}
求值结果: True / False / None
"""

import json
import logging
import os
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from config import FORMULAS_FILE, REGRESSION_ABCD_DIR
from core.indicator_engine import REGRESSION_FEATURES

log = logging.getLogger('greyfog.formula_engine')

# 支持的比较运算符
VALID_OPERATORS = {'>', '<', '>=', '<=', '==', '!='}
# 支持的逻辑运算符
VALID_LOGIC = {'and', 'or'}
# 全局可选时间周期（覆盖所有策略类型）
VALID_TIMEFRAMES = ['1H', '4H', '1D', '1W']


# ════════════════════════════════════════════════════════════
# 持久化
# ════════════════════════════════════════════════════════════

def _load() -> List[dict]:
    if not os.path.exists(FORMULAS_FILE):
        return []
    try:
        with open(FORMULAS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        log.warning('读取 formulas.json 失败: %s', e)
        return []


def _save(formulas: List[dict]) -> None:
    tmp = FORMULAS_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(formulas, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FORMULAS_FILE)


# ════════════════════════════════════════════════════════════
# 验证
# ════════════════════════════════════════════════════════════

def _validate_conditions(conditions: List[dict]) -> None:
    """校验条件列表的结构和合法性"""
    if not conditions:
        raise ValueError('至少需要一个条件')

    valid_indicators = set(REGRESSION_FEATURES.keys())

    for i, cond in enumerate(conditions):
        ind = cond.get('indicator', '')
        if ind not in valid_indicators:
            raise ValueError(f'条件 {i+1}: 无效指标 "{ind}"')

        tf = cond.get('timeframe', '')
        if tf not in VALID_TIMEFRAMES:
            raise ValueError(f'条件 {i+1}: 无效时间周期 "{tf}"（支持: {", ".join(VALID_TIMEFRAMES)}）')

        op = cond.get('operator', '')
        if op not in VALID_OPERATORS:
            raise ValueError(f'条件 {i+1}: 无效运算符 "{op}"')

        try:
            float(cond['value'])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f'条件 {i+1}: 阈值必须是数字')


def _check_name_unique(name: str, exclude_id: Optional[str], formulas: List[dict]) -> None:
    for f in formulas:
        if f['name'] == name and f['formula_id'] != exclude_id:
            raise ValueError(f'公式名称已存在: {name}')


# ════════════════════════════════════════════════════════════
# CRUD
# ════════════════════════════════════════════════════════════

def get_all_formulas() -> List[dict]:
    """返回所有公式（带 REGRESSION_FEATURES label 元信息）"""
    formulas = _load()
    meta = {k: v['label'] for k, v in REGRESSION_FEATURES.items()}
    for f in formulas:
        for cond in f.get('conditions', []):
            cond['label'] = meta.get(cond.get('indicator', ''), cond.get('indicator', ''))
    return formulas


def create_formula(name: str, logic: str, conditions: List[dict],
                   color: str = '#6366f1') -> dict:
    """创建新条件公式"""
    name = name.strip()
    if not name:
        raise ValueError('公式名称不能为空')
    if logic not in VALID_LOGIC:
        raise ValueError(f'无效逻辑运算符: {logic}（支持: and, or）')
    _validate_conditions(conditions)

    formulas = _load()
    _check_name_unique(name, None, formulas)

    formula = {
        'formula_id': f'f_{uuid.uuid4().hex[:8]}',
        'name': name,
        'color': color,
        'logic': logic,
        'conditions': [
            {
                'indicator': c['indicator'],
                'timeframe': c['timeframe'],
                'operator': c['operator'],
                'value': float(c['value']),
            }
            for c in conditions
        ],
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    formulas.append(formula)
    _save(formulas)
    log.info('创建公式: id=%s name=%s conditions=%d',
             formula['formula_id'], name, len(conditions))
    return formula


def update_formula(formula_id: str, name: str, logic: str,
                   conditions: List[dict], color: str) -> dict:
    """更新已有公式"""
    name = name.strip()
    if not name:
        raise ValueError('公式名称不能为空')
    if logic not in VALID_LOGIC:
        raise ValueError(f'无效逻辑运算符: {logic}')
    _validate_conditions(conditions)

    formulas = _load()
    _check_name_unique(name, formula_id, formulas)

    for i, f in enumerate(formulas):
        if f['formula_id'] == formula_id:
            formulas[i] = {
                **f,
                'name': name,
                'color': color,
                'logic': logic,
                'conditions': [
                    {
                        'indicator': c['indicator'],
                        'timeframe': c['timeframe'],
                        'operator': c['operator'],
                        'value': float(c['value']),
                    }
                    for c in conditions
                ],
                'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            _save(formulas)
            log.info('更新公式: id=%s name=%s', formula_id, name)
            return formulas[i]

    raise ValueError(f'公式不存在: {formula_id}')


def delete_formula(formula_id: str) -> None:
    """删除公式（有引用时拒绝）"""
    usages = find_formula_usages(formula_id)
    if usages:
        raise ValueError(f'公式被以下配置引用，请先移除后再删除: {", ".join(usages)}')

    formulas = _load()
    new_list = [f for f in formulas if f['formula_id'] != formula_id]
    if len(new_list) == len(formulas):
        raise ValueError(f'公式不存在: {formula_id}')
    _save(new_list)
    log.info('删除公式: id=%s', formula_id)


# ════════════════════════════════════════════════════════════
# 求值
# ════════════════════════════════════════════════════════════

def _compare(actual: float, operator: str, threshold: float) -> bool:
    """单条件比较"""
    if operator == '>':
        return actual > threshold
    elif operator == '<':
        return actual < threshold
    elif operator == '>=':
        return actual >= threshold
    elif operator == '<=':
        return actual <= threshold
    elif operator == '==':
        return actual == threshold
    elif operator == '!=':
        return actual != threshold
    return False


def evaluate_formula(formula: dict,
                     tf_snapshot: Dict[str, Dict[str, Optional[float]]]) -> Optional[bool]:
    """
    根据交易决策的多时间周期指标快照，判断条件公式是否满足。

    tf_snapshot: {timeframe: {indicator_id: float_or_None}}
      例如 {'1H': {'di_spread': 5.0}, '4H': {'rsi_14': 50.0}}
    返回 True / False / None
    """
    results = []
    for cond in formula.get('conditions', []):
        tf = cond['timeframe']
        ind = cond['indicator']
        tf_data = tf_snapshot.get(tf, {})
        val = tf_data.get(ind)
        if val is None:
            results.append(False)
            continue
        results.append(_compare(float(val), cond['operator'], float(cond['value'])))

    if not results:
        return None

    logic = formula.get('logic', 'and')
    if logic == 'and':
        return all(results)
    elif logic == 'or':
        return any(results)
    return None


def format_formula_expression(formula: dict) -> str:
    """将公式格式化为人类可读的表达式字符串。
    例如: 「DI差值(1H) < 6.5 且 RSI(14)(4H) < 60」
    """
    meta = {k: v['label'] for k, v in REGRESSION_FEATURES.items()}
    logic_str = ' 且 ' if formula.get('logic', 'and') == 'and' else ' 或 '
    parts = []
    for cond in formula.get('conditions', []):
        label = meta.get(cond['indicator'], cond['indicator'])
        tf = cond.get('timeframe', '')
        parts.append(f'{label}({tf}) {cond["operator"]} {cond["value"]}')
    return logic_str.join(parts)


# ════════════════════════════════════════════════════════════
# 引用检查
# ════════════════════════════════════════════════════════════

def find_formula_usages(formula_id: str) -> List[str]:
    """扫描 regression_abcd/*.json，返回引用该公式的文件名列表"""
    import glob
    target = f'formula:{formula_id}'
    usages = []
    for filepath in glob.glob(os.path.join(REGRESSION_ABCD_DIR, '*.json')):
        try:
            with open(filepath, encoding='utf-8') as f:
                content = f.read()
            if target in content:
                usages.append(os.path.basename(filepath))
        except OSError:
            pass
    return usages
