"""数据读写抽象层 —— 当前使用 JSON 文件存储，未来可切换为数据库"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import STRATEGIES_FILE, GROUPS_FILE, SETTINGS_FILE


# ============================== 策略 CRUD ==============================

def load_strategies():
    """读取所有策略"""
    if not os.path.exists(STRATEGIES_FILE):
        return []
    with open(STRATEGIES_FILE, 'r', encoding='utf-8') as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return []


def save_strategies(strategies):
    """保存所有策略"""
    with open(STRATEGIES_FILE, 'w', encoding='utf-8') as f:
        json.dump(strategies, f, ensure_ascii=False, indent=2)


def add_strategy(strategy_data):
    """新增策略，自动分配 ID"""
    strategies = load_strategies()
    max_id = max([s.get('id', 0) for s in strategies], default=0)
    strategy_data['id'] = max_id + 1
    strategies.append(strategy_data)
    save_strategies(strategies)
    return strategy_data


def get_strategy(strategy_id):
    """根据 ID 获取单个策略"""
    strategies = load_strategies()
    for s in strategies:
        if s['id'] == strategy_id:
            return s
    return None


def update_strategy(strategy_id, updates):
    """更新策略数据"""
    strategies = load_strategies()
    for s in strategies:
        if s['id'] == strategy_id:
            s.update(updates)
            break
    save_strategies(strategies)


def delete_strategy(strategy_id):
    """根据 ID 删除策略"""
    strategies = load_strategies()
    strategies = [s for s in strategies if s['id'] != strategy_id]
    save_strategies(strategies)


# ============================== 策略组 CRUD ==============================

def load_groups():
    """读取所有策略组"""
    if not os.path.exists(GROUPS_FILE):
        return []
    with open(GROUPS_FILE, 'r', encoding='utf-8') as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return []


def save_groups(groups):
    """保存所有策略组"""
    with open(GROUPS_FILE, 'w', encoding='utf-8') as f:
        json.dump(groups, f, ensure_ascii=False, indent=2)


def add_group(group_data):
    """新增策略组，自动分配 ID"""
    groups = load_groups()
    max_id = max([g.get('id', 0) for g in groups], default=0)
    group_data['id'] = max_id + 1
    groups.append(group_data)
    save_groups(groups)
    return group_data


def get_group(group_id):
    """根据 ID 获取单个策略组"""
    groups = load_groups()
    for g in groups:
        if g['id'] == group_id:
            return g
    return None


def delete_group(group_id):
    """根据 ID 删除策略组"""
    groups = load_groups()
    groups = [g for g in groups if g['id'] != group_id]
    save_groups(groups)


def update_group(group_id, updates):
    """更新策略组数据"""
    groups = load_groups()
    for g in groups:
        if g['id'] == group_id:
            g.update(updates)
            break
    save_groups(groups)


# ============================== 全局设置 ==============================

# 默认设置 —— 包含策略画像阈值
DEFAULT_SETTINGS = {
    'profile_thresholds': {
        'win_rate': 50.0,       # 胜率分界线 (%)
        'profit_loss_ratio': 1.5,  # 盈亏比分界线
    },
    'telegram': {
        'enabled': False,
        'bot_token': '',
        'chat_id': '',
        'push_time': '08:00',
    },
}


def load_settings():
    """读取全局设置，不存在则返回默认值"""
    if not os.path.exists(SETTINGS_FILE):
        return dict(DEFAULT_SETTINGS)
    with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
        try:
            saved = json.load(f)
        except json.JSONDecodeError:
            return dict(DEFAULT_SETTINGS)
    # 补全缺失的键
    merged = dict(DEFAULT_SETTINGS)
    for k, v in saved.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = {**merged[k], **v}
        else:
            merged[k] = v
    return merged


def save_settings(settings):
    """保存全局设置"""
    with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
