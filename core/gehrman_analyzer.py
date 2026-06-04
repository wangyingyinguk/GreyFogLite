"""
格尔曼深度分析器 — Block 4
=========================================

接收回归分析 Block 1~3 的结果 + 策略认知文本，
组装结构化 prompt 发送给 Claude API，返回格尔曼视角的深度分析。

结果缓存到 data/gehrman_analyses/ 目录，避免重复 API 调用。
"""

import os
import json
import hashlib
import logging
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger('greyfog.gehrman_analyzer')

# ════════════════════════════════════════
# 配置
# ════════════════════════════════════════

CACHE_DIR = Path(__file__).parent.parent / 'data' / 'gehrman_analyses'
MODEL = 'claude-sonnet-4-20250514'
MAX_TOKENS = 4096
TIMEOUT = 60  # 秒

# 策略 Skill 文件路径（相对于项目根目录）
_SKILL_BASE = Path(__file__).parent.parent / '.claude' / 'skills' / 'strategy'

# 策略名 → Skill 目录名的映射
_STRATEGY_SKILL_MAP = {
    '值夜者': '值夜者',
    '冒险家': '冒险家',
    '大富翁': '大富翁',
    '魔法师': '魔法师',
    '破晓': '破晓',
}


# ════════════════════════════════════════
# 缓存管理
# ════════════════════════════════════════

def _ensure_cache_dir():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _compute_analysis_hash(strategy_id: int, analysis_data: dict,
                           analysis_group: str = None) -> str:
    """基于策略 ID + 分析组 + 分析数据核心指纹生成缓存 key。"""
    stats = analysis_data.get('stats', {})
    cv_summary = analysis_data.get('cross_validation', {}).get('summary', {})
    raw = (
        f"{strategy_id}"
        f"|{analysis_group or ''}"
        f"|{stats.get('total_decisions', 0)}"
        f"|{stats.get('significant_count', 0)}"
        f"|{cv_summary.get('overlap_count', 0)}"
        f"|{cv_summary.get('block1_only_count', 0)}"
        f"|{cv_summary.get('block2_only_count', 0)}"
    )
    return hashlib.md5(raw.encode()).hexdigest()[:12]


def _cache_path(strategy_id: int, analysis_hash: str) -> Path:
    return CACHE_DIR / f"gehrman_{strategy_id}_{analysis_hash}.json"


def _compare_overrides(cached_overrides: dict, current_overrides: dict) -> list:
    """比对缓存中的阈值快照与当前阈值，返回差异列表。"""
    diffs = []
    all_keys = set(list(cached_overrides.keys()) + list(current_overrides.keys()))
    for k in sorted(all_keys):
        cached_val = cached_overrides.get(k, {})
        current_val = current_overrides.get(k, {})
        c_thresh = cached_val.get('threshold')
        n_thresh = current_val.get('threshold')
        if c_thresh != n_thresh:
            diffs.append({
                'category': k,
                'cached': c_thresh,
                'current': n_thresh,
            })
    return diffs


def load_cached_analysis(strategy_id: int, analysis_data: dict,
                         analysis_group: str = None,
                         outcome_overrides: dict = None,
                         danger_mode: str = None) -> Optional[dict]:
    """尝试加载缓存的格尔曼分析结果。

    优先精确 hash 匹配；未命中时按 strategy_id + analysis_group + danger_mode 模糊匹配最新缓存。
    模糊匹配命中时，比对阈值快照并标记差异（threshold_mismatch）。
    """
    current_overrides = outcome_overrides or {}

    # 精确匹配
    h = _compute_analysis_hash(strategy_id, analysis_data, analysis_group)
    path = _cache_path(strategy_id, h)
    if path.exists():
        try:
            with open(path, 'r', encoding='utf-8') as f:
                cached = json.load(f)
            # 精确匹配也要检查 danger_mode 是否一致
            cached_mode = cached.get('meta', {}).get('danger_mode', '')
            if danger_mode and cached_mode and cached_mode != danger_mode:
                pass  # mode 不匹配，跳过精确匹配，进入模糊匹配
            else:
                logger.info(f"格尔曼分析缓存命中(精确): {path.name}")
                cached_overrides = cached.get('meta', {}).get('outcome_overrides', {})
                diffs = _compare_overrides(cached_overrides, current_overrides)
                if diffs:
                    cached['threshold_mismatch'] = {
                        'message': '当前阈值与分析时不同，结论的数字依据可能有偏差，环境归因方向仍有效',
                        'diffs': diffs,
                    }
                    logger.info(f"阈值差异: {len(diffs)} 项不一致")
                return cached
        except (json.JSONDecodeError, IOError):
            logger.warning(f"缓存文件损坏，将重新分析: {path.name}")

    # 模糊匹配：按 strategy_id + analysis_group + danger_mode 筛选最新缓存
    _ensure_cache_dir()
    prefix = f"gehrman_{strategy_id}_"
    candidates = []
    for p in CACHE_DIR.glob(f"{prefix}*.json"):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if data.get('analysis_group', '') != (analysis_group or ''):
                continue
            cached_mode = data.get('meta', {}).get('danger_mode', '')
            if danger_mode and cached_mode and cached_mode != danger_mode:
                continue
            candidates.append((data.get('created_at', ''), data, p.name))
        except (json.JSONDecodeError, IOError):
            pass
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        result = candidates[0][1]
        logger.info(f"格尔曼分析缓存命中(模糊): {candidates[0][2]}")

        # 比对阈值差异
        cached_overrides = result.get('meta', {}).get('outcome_overrides', {})
        diffs = _compare_overrides(cached_overrides, current_overrides)
        if diffs:
            result['threshold_mismatch'] = {
                'message': '当前阈值与分析时不同，结论的数字依据可能有偏差，环境归因方向仍有效',
                'diffs': diffs,
            }
            logger.info(f"阈值差异: {len(diffs)} 项不一致")
        return result

    return None


def save_analysis_cache(strategy_id: int, analysis_data: dict, result: dict,
                        analysis_group: str = None):
    """保存格尔曼分析结果到缓存。"""
    _ensure_cache_dir()
    h = _compute_analysis_hash(strategy_id, analysis_data, analysis_group)
    path = _cache_path(strategy_id, h)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        logger.info(f"格尔曼分析已缓存: {path.name}")
    except IOError as e:
        logger.error(f"缓存写入失败: {e}")


def load_cached_analysis_by_strategy(
    strategy_id: int,
    analysis_group: str = None,
    outcome_overrides: dict = None,
    danger_mode: str = None,
) -> Optional[dict]:
    """按策略 ID + 分析组 + 避险模式加载最新缓存（不需要 analysis_data）。

    离线模式专用：前端只需通过策略 ID 读取已有分析结果，
    不再需要先运行 Block 0-3 获取 analysis_data 来计算精确 hash。
    """
    _ensure_cache_dir()
    current_overrides = outcome_overrides or {}
    prefix = f"gehrman_{strategy_id}_"

    # 两轮匹配：先精确（analysis_group + danger_mode），再放宽（仅 analysis_group）
    exact_candidates = []
    group_candidates = []
    for p in CACHE_DIR.glob(f"{prefix}*.json"):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if data.get('analysis_group', '') != (analysis_group or ''):
                continue
            entry = (data.get('created_at', ''), data, p.name)
            group_candidates.append(entry)
            cached_mode = data.get('meta', {}).get('danger_mode', '')
            if not danger_mode or not cached_mode or cached_mode == danger_mode:
                exact_candidates.append(entry)
        except (json.JSONDecodeError, IOError):
            pass

    # 优先精确匹配，否则放宽 danger_mode（离线模式下分析是手动做的，mode 可能不同）
    candidates = exact_candidates or group_candidates
    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    result = candidates[0][1]
    match_type = '精确' if exact_candidates else '放宽danger_mode'
    logger.info(f"格尔曼分析缓存命中(离线模式/{match_type}): {candidates[0][2]}")

    # 比对阈值差异
    cached_overrides = result.get('meta', {}).get('outcome_overrides', {})
    diffs = _compare_overrides(cached_overrides, current_overrides)
    if diffs:
        result['threshold_mismatch'] = {
            'message': '当前阈值与分析时不同，结论的数字依据可能有偏差，环境归因方向仍有效',
            'diffs': diffs,
        }
        logger.info(f"阈值差异: {len(diffs)} 项不一致")
    return result


def save_analysis_direct(strategy_id: int, result: dict,
                         analysis_group: str = None) -> str:
    """全链路分析模式专用写入接口。

    格尔曼在 session 中完成分析后直接调用，不需要传 analysis_data 计算 hash。
    文件名使用时间戳，load_cached_analysis_by_strategy() 会按 created_at 取最新。

    Parameters
    ----------
    strategy_id : int
    result : dict
        格尔曼产出的分析结果，须包含 analysis、strategy_name 等字段
    analysis_group : str, optional

    Returns
    -------
    str  写入的文件路径
    """
    _ensure_cache_dir()
    ts = time.strftime('%Y%m%d_%H%M%S')
    path = CACHE_DIR / f'gehrman_{strategy_id}_{ts}.json'
    result.setdefault('strategy_id', strategy_id)
    result.setdefault('analysis_group', analysis_group or '')
    result.setdefault('created_at', time.strftime('%Y-%m-%d %H:%M:%S'))
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    logger.info(f'格尔曼分析已保存(全链路模式): {path.name}')
    return str(path)


def list_cached_analyses(strategy_id: int) -> list:
    """列出某策略的所有缓存分析。"""
    _ensure_cache_dir()
    results = []
    prefix = f"gehrman_{strategy_id}_"
    for p in CACHE_DIR.glob(f"{prefix}*.json"):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            results.append({
                'file': p.name,
                'created_at': data.get('created_at', ''),
                'strategy_name': data.get('strategy_name', ''),
            })
        except (json.JSONDecodeError, IOError):
            pass
    results.sort(key=lambda x: x.get('created_at', ''), reverse=True)
    return results


# ════════════════════════════════════════
# 策略认知文本加载
# ════════════════════════════════════════

def _load_strategy_skill(strategy_name: str) -> str:
    """加载策略 Skill 文件内容（截取关键段落，控制 token 量）。"""
    skill_dir = _STRATEGY_SKILL_MAP.get(strategy_name)
    if not skill_dir:
        return f"（策略 '{strategy_name}' 无 Skill 文件）"

    skill_path = _SKILL_BASE / skill_dir / 'SKILL.md'
    if not skill_path.exists():
        return f"（Skill 文件不存在: {skill_path}）"

    try:
        content = skill_path.read_text(encoding='utf-8')
        # 截取前 3000 字符（约 1500 token），避免超长
        if len(content) > 3000:
            content = content[:3000] + '\n...(截断)'
        return content
    except IOError:
        return f"（读取 Skill 文件失败）"


# ════════════════════════════════════════
# Prompt 构建
# ════════════════════════════════════════

def _build_analysis_prompt(
    strategy_config: dict,
    analysis_data: dict,
    strategy_skill: str,
) -> str:
    """构建发给 Claude 的结构化分析 prompt。"""
    strategy_name = strategy_config.get('name', '?')
    strategy_type = strategy_config.get('strategy_type', '?')
    pair = strategy_config.get('pair', '?')
    timeframe = strategy_config.get('timeframe', '?')
    leverage = strategy_config.get('leverage', 1)

    stats = analysis_data.get('stats', {})
    outcome_stats = stats.get('outcome_stats', {})

    # Block 1: 显著相关性 top 10
    sig_cells = analysis_data.get('correlation', {}).get('significant_cells', [])[:10]
    sig_text = ""
    for i, cell in enumerate(sig_cells, 1):
        fdr_tag = "✓FDR" if cell.get('fdr_passed') else "×FDR"
        sig_text += (f"  {i}. {cell.get('feature_label', '?')}.{cell.get('timeframe', '?')} "
                     f"ρ={cell.get('corr', 0):.3f} (p={cell.get('p_value', 1):.4f}, {fdr_tag})\n")
    if not sig_text:
        sig_text = "  （无显著相关性）\n"

    # Block 2: 双树 ABCD 市场状态摘要
    ms = analysis_data.get('market_state', {})
    tree_text = ""
    if ms:
        danger_mode = ms.get('danger_mode', 'big_loss')
        mode_label = '连续亏损模式' if danger_mode == 'streak' else '单笔巨亏模式'
        tree_text += f"  危险模式: {mode_label}\n"

        dt = ms.get('danger_tree', {})
        if dt.get('used_features'):
            fi_text = ', '.join(f"{f['label']}({f['importance']:.2f})" for f in (dt.get('feature_importance') or [])[:3])
            val_tag = ''
            if dt.get('validation'):
                v = dt['validation']
                val_tag = f", 样本外{v.get('test_accuracy', '?')}%{'(可靠)' if v.get('is_reliable') else '(过拟合风险)'}"
            tree_text += f"  避险树: 准确率{dt.get('accuracy', 0)}%{val_tag}, 正例{dt.get('positive_count', 0)}笔({dt.get('positive_rate', 0)}%), 重要特征=[{fi_text}]\n"
        else:
            tree_text += "  避险树: 样本不足，未训练\n"

        ot = ms.get('opportunity_tree', {})
        if ot.get('used_features'):
            fi_text = ', '.join(f"{f['label']}({f['importance']:.2f})" for f in (ot.get('feature_importance') or [])[:3])
            val_tag = ''
            if ot.get('validation'):
                v = ot['validation']
                val_tag = f", 样本外{v.get('test_accuracy', '?')}%{'(可靠)' if v.get('is_reliable') else '(过拟合风险)'}"
            tree_text += f"  机会树: 准确率{ot.get('accuracy', 0)}%{val_tag}, 正例{ot.get('positive_count', 0)}笔({ot.get('positive_rate', 0)}%), 重要特征=[{fi_text}]\n"
        else:
            tree_text += "  机会树: 样本不足，未训练\n"

        # ABCD 各档统计
        for state in ms.get('states', []):
            s = state.get('stats', {})
            tree_text += f"  {state['id']}({state['name']}): {s.get('count', 0)}笔, 胜率{s.get('win_rate', 0)}%, 均PnL{s.get('avg_pnl', 0):+.2f}%\n"
    if not tree_text:
        tree_text = "  （无市场状态结果）\n"

    # Block 3: 交叉验证摘要
    cv = analysis_data.get('cross_validation', {})
    cv_summary = cv.get('summary', {})
    overlap = cv.get('overlap', [])
    overlap_text = ', '.join(o['feature_label'] for o in overlap[:5])
    if not overlap_text:
        overlap_text = '无'

    # 结果类型统计
    outcome_text = ""
    for ot_key, ot_stat in outcome_stats.items():
        outcome_text += f"  {ot_stat.get('label', ot_key)}: {ot_stat.get('count', 0)}笔 ({ot_stat.get('rate', 0)}%)\n"

    prompt = f"""你是格尔曼·斯帕罗，一位程序化交易策略的实战策略专家。你的分析原则：
- 先看风险，再看收益
- 数据纪律绝对化：不美化亏损，不对模糊信号过度解读
- 区分事实和推测，推测必须标注
- 可解释性优先于预测准确率

请基于以下回归分析数据，对策略进行深度分析。

## 策略基本信息
- 名称: {strategy_name}
- 类型: {strategy_type}
- 交易对: {pair}
- 时间框架: {timeframe}
- 杠杆: {leverage}x
- 总决策数: {stats.get('total_decisions', 0)}

## 结果类型分布
{outcome_text}

## Block 1: 单指标相关性（Spearman，top 10 显著）
{sig_text}

## Block 2: 市场状态分析（双树非对称分类 · ABCD 四档）
{tree_text}

## Block 3: 交叉验证
- 重叠特征: {cv_summary.get('overlap_count', 0)} 个 — {overlap_text}
- 仅 Block 1: {cv_summary.get('block1_only_count', 0)} 个
- 仅 Block 2: {cv_summary.get('block2_only_count', 0)} 个
- 一致率: {cv_summary.get('agreement_ratio', 0):.1%}

## 策略认知背景
{strategy_skill}

---

## 分析要求

回归分析的目的是**策略体检**——归因环境脆弱性，不是预测交易结果。
你的任务是回答：这个策略在什么环境下脆弱，在什么环境下强壮？数据是否支持我们对它的既有认知？

分析精度原则：
- 精确到"可行动"，拒绝"伪精确"——样本量通常几十到几百笔，只能可靠识别大模式
- 区分高置信结论（样本充足+交叉验证一致）和低置信假设（待更多数据验证）
- 如果 Block 1 和 Block 2 讲的不是同一个故事，必须指出矛盾而非强行统一

思考框架（四层递进，每层都要体现在输出中）：
1. **数据事实层**：Block 1/2/3 各自说了什么？
2. **模式识别层**：这些信号是否指向同一个市场结构？有没有"数据说有但逻辑讲不通"的虚假信号？
3. **策略认知层**：与策略认知背景中记载的赚钱逻辑/已知脆弱性是否一致？不一致时，是认知偏差还是数据不够？
4. **行动建议层**：需要调整什么、监控什么、继续观察什么？

请输出结构化分析，严格使用以下 JSON 格式（中文回答）：

```json
{{
  "risk_assessment": {{
    "level": "low/medium/high/critical",
    "summary": "一句话风险评估",
    "details": ["风险点1", "风险点2", ...]
  }},
  "key_findings": [
    {{
      "type": "pattern/anomaly/concern/opportunity",
      "confidence": "high/medium/low",
      "description": "发现描述",
      "evidence": "数据依据（引用具体数值）",
      "recommendation": "建议（必须是可执行的动作，不是泛泛建议）"
    }}
  ],
  "environment_profile": {{
    "favorable": "策略偏好的市场环境描述（用 ABCD 状态语言 + 具体指标区间）",
    "hostile": "策略厌恶的市场环境描述（同上）",
    "interpretation": "环境偏好的结构性解释——为什么这个策略在这种环境下强/弱"
  }},
  "cognition_check": {{
    "aligned": ["与策略已知认知一致的发现1", ...],
    "contradicted": ["与策略已知认知矛盾的发现1（附数据依据）", ...],
    "new_insight": ["数据揭示的、策略认知中未记录的新发现1", ...]
  }},
  "cross_validation_insight": "Block 1 与 Block 2 一致性分析：哪些发现被双重验证（可信度高），哪些只有单一来源（需审慎对待），有无矛盾信号",
  "overall_assessment": "整体评估（2-3 句话）",
  "follow_up_hypotheses": [
    {{
      "hypothesis": "可验证的具体假设（含指标名+阈值+预期行为）",
      "verification": "如何验证（需要什么数据/在什么条件下观察）"
    }}
  ],
  "data_sufficiency": {{
    "sample_size_assessment": "当前样本量是否足够支撑以上结论",
    "high_confidence_conclusions": ["样本充足+交叉验证一致的结论"],
    "low_confidence_flags": ["样本不足或单一来源、标注为待验证的结论"]
  }}
}}
```

只输出 JSON，不要其他文字。"""

    return prompt


# ════════════════════════════════════════
# Claude API 调用
# ════════════════════════════════════════

def _get_anthropic_client():
    """创建 Anthropic 客户端（支持代理）。"""
    import anthropic

    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY 环境变量未设置")

    proxy_host = os.environ.get('PROXY_HOST', '127.0.0.1')
    proxy_port = os.environ.get('PROXY_PORT', '7890')

    import httpx
    http_client = httpx.Client(
        proxy=f"http://{proxy_host}:{proxy_port}",
        timeout=TIMEOUT,
    )

    return anthropic.Anthropic(
        api_key=api_key,
        http_client=http_client,
    )


def _call_claude_api(prompt: str) -> str:
    """调用 Claude API 并返回响应文本。"""
    client = _get_anthropic_client()

    logger.info(f"调用 Claude API ({MODEL})...")
    start = time.time()

    message = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        messages=[
            {"role": "user", "content": prompt}
        ],
    )

    elapsed = time.time() - start
    logger.info(f"Claude API 响应完成 ({elapsed:.1f}s)")

    # 提取文本内容
    text = ""
    for block in message.content:
        if hasattr(block, 'text'):
            text += block.text
    return text


def _parse_analysis_response(response_text: str) -> dict:
    """解析 Claude 返回的 JSON 格式分析结果。"""
    text = response_text.strip()

    # 尝试提取 JSON 块（可能被 ```json ... ``` 包裹）
    if '```json' in text:
        start = text.index('```json') + 7
        end = text.index('```', start)
        text = text[start:end].strip()
    elif '```' in text:
        start = text.index('```') + 3
        end = text.index('```', start)
        text = text[start:end].strip()

    try:
        result = json.loads(text)
        return result
    except json.JSONDecodeError as e:
        logger.error(f"JSON 解析失败: {e}")
        return {
            'parse_error': True,
            'raw_response': response_text[:2000],
            'error': str(e),
        }


# ════════════════════════════════════════
# 主入口（已切换为离线模式）
# ════════════════════════════════════════
# 格尔曼分析已改为离线模式：格尔曼在 session 中完成分析后手动存储 JSON，
# 前端通过 load_cached_analysis_by_strategy() 读取。
# 以下 run_gehrman_analysis() 保留供未来参考，但不再被路由调用。

def run_gehrman_analysis(
    strategy_config: dict,
    analysis_data: dict,
    force_refresh: bool = False,
    analysis_group: str = None,
    outcome_overrides: dict = None,
    danger_mode: str = None,
) -> dict:
    """
    [已废弃] 运行格尔曼深度分析（原 API 调用模式）。

    离线模式下不再被调用。格尔曼分析现在由格尔曼在 session 中完成后
    存储到 data/gehrman_analyses/ 目录，前端通过
    load_cached_analysis_by_strategy() 读取。

    Parameters
    ----------
    strategy_config : dict
        策略配置（来自 strategies.json）
    analysis_data : dict
        run_regression_analysis() 的完整返回值
    force_refresh : bool
        强制刷新（忽略缓存）
    analysis_group : str, optional
        分析组名（不同组生成独立缓存）
    outcome_overrides : dict, optional
        当前前端阈值配置（用于缓存阈值比对）
    danger_mode : str, optional
        避险树训练模式（big_loss / streak），用于区分同一分析组的不同模式缓存

    Returns
    -------
    dict  含 analysis（分析结果）+ meta（元数据）
    """
    strategy_id = strategy_config.get('id', 0)
    strategy_name = strategy_config.get('name', '?')

    # 检查缓存（含分析组信息 + 阈值比对 + 避险模式）
    if not force_refresh:
        cached = load_cached_analysis(
            strategy_id, analysis_data, analysis_group,
            outcome_overrides, danger_mode,
        )
        if cached:
            return cached

    logger.info(f"开始格尔曼深度分析: {strategy_name}")

    # 加载策略 Skill 文本
    skill_text = _load_strategy_skill(strategy_name)

    # 构建 prompt
    prompt = _build_analysis_prompt(strategy_config, analysis_data, skill_text)

    # 调用 Claude API（离线模式下不再执行）
    try:
        response_text = _call_claude_api(prompt)
    except Exception as e:
        logger.error(f"Claude API 调用失败: {e}")
        return {
            'error': True,
            'error_message': str(e),
            'strategy_id': strategy_id,
            'strategy_name': strategy_name,
        }

    # 解析响应
    analysis = _parse_analysis_response(response_text)

    result = {
        'strategy_id': strategy_id,
        'strategy_name': strategy_name,
        'analysis': analysis,
        'meta': {
            'model': MODEL,
            'prompt_length': len(prompt),
            'response_length': len(response_text),
        },
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }

    # 缓存结果（含分析组信息）
    save_analysis_cache(strategy_id, analysis_data, result, analysis_group)

    logger.info(f"格尔曼深度分析完成: {strategy_name}")
    return result
