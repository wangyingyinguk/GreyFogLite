"""
灰雾数据契约 · 工具函数
========================
统一的交易对命名、时区转换工具。消除分散在各模块的重复实现。

数据契约（2026-03-15 确立）：
- 交易对内部格式：OKX 原生格式，如 BTC-USDT（不带 .P / -SWAP 后缀）
- 合约/现货：通过 market_type 字段区分（swap / spot）
- 时区标准：系统内部 UTC，入口转换（TV UTC+8 → UTC），出口转换（UTC → UTC+8 显示）
- 时间戳格式：毫秒精度 Unix epoch（UTC）
"""

from datetime import datetime, timezone, timedelta
from typing import Optional

# ════════════════════════════════════════
# 时区常量
# ════════════════════════════════════════

TZ_UTC = timezone.utc
TZ_CST = timezone(timedelta(hours=8))  # UTC+8 北京时间

# 数据时区映射：策略 data_timezone 字段值 → timezone 对象
DATA_TIMEZONES = {
    'UTC+8': timezone(timedelta(hours=8)),
    'UTC': timezone.utc,
    'UTC+9': timezone(timedelta(hours=9)),    # 东京/首尔
    'UTC-5': timezone(timedelta(hours=-5)),   # 纽约 EST
}


def get_data_tz(tz_label: str):
    """将策略的 data_timezone 字符串转为 timezone 对象。

    Args:
        tz_label: 如 'UTC+8', 'UTC' 等

    Returns:
        timezone 对象，无效输入回退到 UTC+8
    """
    return DATA_TIMEZONES.get(tz_label, TZ_CST)

# ════════════════════════════════════════
# 时间转换
# ════════════════════════════════════════

def dt_to_utc_ms(dt_val, source_tz=TZ_CST) -> int:
    """将 datetime / pd.Timestamp 转为 UTC 毫秒时间戳。

    对 naive datetime（无时区信息），显式假设其为 source_tz（默认 UTC+8）。
    这比依赖操作系统 TZ 环境变量可靠——部署到任何时区的服务器都能正确工作。

    Args:
        dt_val: datetime / pd.Timestamp / None
        source_tz: naive datetime 的假定源时区，默认 UTC+8

    Returns:
        UTC 毫秒时间戳（int），None 输入返回 0
    """
    if dt_val is None:
        return 0

    # pd.Timestamp → Python datetime（避免 pd.Timestamp.timestamp() 的 UTC 陷阱）
    if hasattr(dt_val, 'to_pydatetime'):
        dt_val = dt_val.to_pydatetime()

    # str → datetime
    if isinstance(dt_val, str):
        try:
            dt_val = datetime.strptime(str(dt_val)[:19], '%Y-%m-%d %H:%M:%S')
        except ValueError:
            try:
                dt_val = datetime.strptime(str(dt_val)[:10], '%Y-%m-%d')
            except ValueError:
                return 0

    if not hasattr(dt_val, 'timestamp'):
        return 0

    # naive datetime → 假定为 source_tz
    if isinstance(dt_val, datetime) and dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=source_tz)

    return int(dt_val.timestamp() * 1000)


def utc_ms_to_display(ts_ms: int, display_tz=TZ_CST, fmt: str = '%Y-%m-%d %H:%M') -> str:
    """将 UTC 毫秒时间戳转为人类可读的显示字符串。

    Args:
        ts_ms: UTC 毫秒时间戳
        display_tz: 显示时区，默认 UTC+8
        fmt: 日期格式

    Returns:
        格式化的日期字符串，无效输入返回空字符串
    """
    if not ts_ms:
        return ''
    try:
        dt = datetime.fromtimestamp(ts_ms / 1000, tz=TZ_UTC)
        return dt.astimezone(display_tz).strftime(fmt)
    except (ValueError, OSError):
        return ''


def utc_ms_to_date(ts_ms: int, display_tz=TZ_CST) -> str:
    """UTC 毫秒时间戳 → 日期字符串（YYYY-MM-DD）。"""
    return utc_ms_to_display(ts_ms, display_tz, fmt='%Y-%m-%d')


# ════════════════════════════════════════
# 交易对转换
# ════════════════════════════════════════

# 支持的交易对（OKX 格式）
SUPPORTED_PAIRS = ['BTC-USDT', 'ETH-USDT', 'XRP-USDT', 'DOGE-USDT']

# 支持的市场类型
MARKET_TYPES = ['swap', 'spot']


def pair_to_okx_inst_id(pair: str, market_type: str = 'swap') -> str:
    """将内部 pair + market_type 转为 OKX instId。

    Examples:
        pair_to_okx_inst_id('BTC-USDT', 'swap')  → 'BTC-USDT-SWAP'
        pair_to_okx_inst_id('BTC-USDT', 'spot')  → 'BTC-USDT'
    """
    if market_type == 'swap':
        return f"{pair}-SWAP"
    return pair


def legacy_symbol_to_pair(symbol: str) -> str:
    """将 TradingView 旧格式 symbol 转为内部 pair 格式。

    仅用于数据迁移。新代码不应使用此函数。

    Examples:
        'XRPUSDT.P' → 'XRP-USDT'
        'BTCUSDT'   → 'BTC-USDT'
        'ETHUSDT'   → 'ETH-USDT'
    """
    if not symbol:
        return 'BTC-USDT'
    s = symbol.upper().replace('.P', '').strip()
    for quote in ['USDT', 'BUSD', 'USDC', 'USD']:
        if s.endswith(quote):
            base = s[:-len(quote)]
            return f"{base}-USDT"  # 统一转为 USDT 计价
    return 'BTC-USDT'


def legacy_symbol_to_market_type(symbol: str) -> str:
    """从 TradingView 旧格式 symbol 推断市场类型。

    仅用于数据迁移。新代码不应使用此函数。

    Examples:
        'XRPUSDT.P' → 'swap'   （.P = perpetual = 永续合约）
        'BTCUSDT'   → 'spot'
    """
    if not symbol:
        return 'swap'
    return 'swap' if '.P' in symbol.upper() else 'spot'
