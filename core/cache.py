"""内存缓存 —— 缓存解析后的 DataFrame、决策列表和组合摘要，避免重复计算

性能影响最大的两个操作：
1. Excel 解析（openpyxl）：2MB 文件约需 1-2 秒
2. 决策识别（identify_decisions）：大量 groupby + 遍历，约需 200-500ms

三层缓存策略：
- L1: DataFrame 缓存（Excel → pandas DataFrame）
- L2: Decisions 缓存（DataFrame → 交易决策列表）
- L3: 首页摘要缓存（group_summaries，避免每次请求重算 group_metrics）

缓存键 = (文件路径, 文件修改时间)，文件更新后自动失效。
"""

import os
import time
import hashlib
import json
import logging

log = logging.getLogger('greyfog.cache')

_df_cache = {}         # (filepath, mtime) -> DataFrame
_decisions_cache = {}  # (filepath, mtime) -> list[decision]
_profile_cache = {}    # (filepath, mtime, settings_hash, manual_type) -> profile dict
_summary_cache = {}    # fingerprint_str -> { 'data': ..., 'ts': ... }


def _key(filepath):
    """生成缓存键"""
    try:
        mtime = os.path.getmtime(filepath)
        return (filepath, mtime)
    except OSError:
        return None


def cached_parse(filepath):
    """带缓存的 Excel 解析。文件未改动时直接返回缓存结果。"""
    from core.parser import parse_trade_list

    k = _key(filepath)
    if k and k in _df_cache:
        log.info('DataFrame 命中: %s', os.path.basename(filepath))
        return _df_cache[k]

    t0 = time.time()
    df = parse_trade_list(filepath)
    elapsed = time.time() - t0

    if k:
        _df_cache[k] = df
    log.info('DataFrame 解析: %s (%.3fs)', os.path.basename(filepath), elapsed)
    return df


def cached_decisions(filepath):
    """带缓存的决策识别。依赖 cached_parse，双层缓存。"""
    from core.metrics import identify_decisions

    k = _key(filepath)
    if k and k in _decisions_cache:
        log.info('Decisions 命中: %s', os.path.basename(filepath))
        return _decisions_cache[k]

    t0 = time.time()
    df = cached_parse(filepath)
    decisions = identify_decisions(df)
    elapsed = time.time() - t0

    if k:
        _decisions_cache[k] = decisions
    log.info('Decisions 计算: %s (%.3fs, %d条)', os.path.basename(filepath), elapsed, len(decisions))
    return decisions


# ============================== L3: 策略画像缓存 ==============================

def cached_profile(filepath, strategy, settings=None):
    """带缓存的策略画像生成。

    单一数据源：策略画像只在这里计算一次，strategy_detail 和 group_detail 共用。
    缓存键 = (文件路径, 文件mtime, 设置hash, 手动类型)，任一变更自动失效。
    """
    from core.metrics import calculate_metrics
    from core.strategy_profile import generate_strategy_profile

    k = _key(filepath)
    if not k:
        return None

    manual_type = strategy.get('strategy_type', '')
    settings_hash = hashlib.md5(
        json.dumps(
            {k_: settings.get(k_) for k_ in ('profile_thresholds', 'market_adapt_thresholds')}
            if settings else {},
            sort_keys=True, default=str
        ).encode()
    ).hexdigest()[:8]
    cache_key = (*k, settings_hash, manual_type)

    if cache_key in _profile_cache:
        log.info('Profile 命中: %s', os.path.basename(filepath))
        return _profile_cache[cache_key]

    t0 = time.time()
    decisions = cached_decisions(filepath)
    if not decisions:
        return None

    metrics = calculate_metrics(
        decisions, strategy['initial_capital'], strategy.get('leverage', 1)
    )
    if not metrics:
        return None

    profile = generate_strategy_profile(
        metrics,
        thresholds=settings.get('profile_thresholds') if settings else None,
        market_adapt_cfg=settings.get('market_adapt_thresholds') if settings else None,
        manual_type=manual_type,
        decisions=decisions,
    )

    elapsed = time.time() - t0
    if profile:
        _profile_cache[cache_key] = profile
        log.info('Profile 计算: %s (%.3fs)', os.path.basename(filepath), elapsed)
    return profile


# ============================== L4: 首页摘要缓存 ==============================

def _compute_fingerprint(strategies, groups, trade_lists_dir):
    """根据 strategies.json / groups.json 的内容 + 所有 trade_list 文件的 mtime 生成指纹。
    任何数据文件变动都会使指纹改变，从而触发重算。"""
    parts = []
    # strategies 和 groups 的 JSON 内容摘要
    parts.append(json.dumps([s.get('id') for s in strategies], sort_keys=True))
    parts.append(json.dumps([g.get('id') for g in groups], sort_keys=True))
    for g in groups:
        # 包含配比、方案等信息
        parts.append(str(g.get('saved_allocations', {})))
        parts.append(str(g.get('saved_total_capital', '')))
        parts.append(str(g.get('final_plan_id', '')))
        parts.append(str(g.get('total_capital', '')))
        parts.append(str(g.get('strategy_ids', [])))
    # 所有 trade_list 文件的 mtime
    for s in strategies:
        fp = os.path.join(trade_lists_dir, s.get('trade_list_file', ''))
        try:
            parts.append(f"{fp}:{os.path.getmtime(fp):.6f}")
        except OSError:
            parts.append(f"{fp}:missing")
    raw = '|'.join(parts)
    return hashlib.md5(raw.encode()).hexdigest()


def get_cached_group_summaries(strategies, groups, trade_lists_dir, compute_fn):
    """获取首页 group_summaries 的缓存结果。

    compute_fn: callable() -> dict  实际计算函数（在缓存 miss 时调用）
    """
    fp = _compute_fingerprint(strategies, groups, trade_lists_dir)

    if fp in _summary_cache:
        log.info('首页摘要命中 (fingerprint=%s...)', fp[:8])
        return _summary_cache[fp]

    t0 = time.time()
    result = compute_fn()
    elapsed = time.time() - t0

    _summary_cache.clear()  # 只保留最新的一份
    _summary_cache[fp] = result
    log.info('首页摘要计算: %.3fs (fingerprint=%s...)', elapsed, fp[:8])
    return result


# ============================== 预热 ==============================

def warmup(trade_lists_dir, strategies):
    """服务启动时预热缓存：提前解析所有 Excel 文件和决策列表。"""
    t0 = time.time()
    count = 0
    for s in strategies:
        fp = os.path.join(trade_lists_dir, s.get('trade_list_file', ''))
        if os.path.isfile(fp):
            cached_decisions(fp)  # 会自动触发 cached_parse
            count += 1
    elapsed = time.time() - t0
    log.info('★ 预热完成: %d 个文件, 耗时 %.1fs', count, elapsed)


# ============================== 清除 ==============================

def invalidate(filepath=None):
    """清除缓存。filepath=None 时清除全部缓存。"""
    if filepath is None:
        _df_cache.clear()
        _decisions_cache.clear()
        _profile_cache.clear()
        _summary_cache.clear()
    else:
        for cache in (_df_cache, _decisions_cache, _profile_cache):
            to_del = [k for k in cache if k[0] == filepath]
            for k in to_del:
                del cache[k]
        _summary_cache.clear()  # 任何文件变动都使摘要失效
