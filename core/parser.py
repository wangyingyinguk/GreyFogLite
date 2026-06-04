"""交易清单解析器 —— 解析 TradingView 导出的 Excel 交易清单"""

import pandas as pd
import re


# TradingView 交易清单列名映射（中文/英文 → 英文内部名）
# 同一内部名可有多个来源列名（兼容 TV 不同版本导出）
COLUMN_MAPPING = {
    '交易 #': 'trade_id',
    '类型': 'type',
    '日期和时间': 'datetime',
    '信号': 'signal',
    '价格 USDT': 'price',
    # 仓位大小 —— 旧版中文 + 新版英文
    '仓位大小（数量）': 'quantity',
    'Size (qty)': 'quantity',
    '仓位大小（价值）': 'value',
    'Size (value)': 'value',
    # 净损益
    '净损益 USDT': 'pnl_usdt',
    '净损益 %': 'pnl_pct',
    # Excursion —— 旧版英文 + 新版中文
    'Favorable excursion USDT': 'fav_excursion_usdt',
    '有利波动 USDT': 'fav_excursion_usdt',
    'Favorable excursion %': 'fav_excursion_pct',
    '有利波动 %': 'fav_excursion_pct',
    'Adverse excursion USDT': 'adv_excursion_usdt',
    '不利波动 USDT': 'adv_excursion_usdt',
    'Adverse excursion %': 'adv_excursion_pct',
    '不利波动 %': 'adv_excursion_pct',
    # 累计 P&L
    '累计P&L USDT': 'cum_pnl_usdt',
    '累计P&L %': 'cum_pnl_pct',
}

# 类型值映射（标准内部值）
TYPE_ENTRY = '多头进场'
TYPE_EXIT = '多头出场'
TYPE_SHORT_ENTRY = '空头进场'
TYPE_SHORT_EXIT = '空头出场'

# TradingView 不同语言版本的类型值 → 标准内部值
TYPE_VALUE_MAPPING = {
    # 中文版
    '多头进场': TYPE_ENTRY,
    '多头出场': TYPE_EXIT,
    '空头进场': '空头进场',
    '空头出场': '空头出场',
    # 英文版 (TradingView 新版导出)
    'Entry long':  TYPE_ENTRY,
    'Exit long':   TYPE_EXIT,
    'entry long':  TYPE_ENTRY,
    'exit long':   TYPE_EXIT,
    'Entry short': '空头进场',
    'Exit short':  '空头出场',
    'entry short': '空头进场',
    'exit short':  '空头出场',
}


def parse_trade_list(file_path):
    """
    解析 TradingView 导出的交易清单 Excel 文件。
    返回标准化后的 DataFrame。
    
    TradingView 导出的 xlsx 可能包含多个 Sheet：
      - 表现、交易分析、风险调整后的表现、交易清单、属性
    本函数会自动定位"交易清单"Sheet；如果没有，则依次寻找
    包含 '交易 #' 列的 Sheet。
    """
    xls = pd.ExcelFile(file_path, engine='openpyxl')

    # 优先查找名为"交易清单"的 Sheet
    target_sheet = None
    for name in xls.sheet_names:
        if name.strip() == '交易清单':
            target_sheet = name
            break

    # 如果没找到，回退：找包含 '交易 #' 列的 Sheet
    if target_sheet is None:
        for name in xls.sheet_names:
            tmp = pd.read_excel(xls, sheet_name=name, nrows=2)
            if '交易 #' in tmp.columns:
                target_sheet = name
                break

    # 最终兜底：读第一个 Sheet
    if target_sheet is None:
        target_sheet = xls.sheet_names[0]

    df = pd.read_excel(xls, sheet_name=target_sheet)

    # 列名映射
    rename_map = {}
    for cn, en in COLUMN_MAPPING.items():
        if cn in df.columns:
            rename_map[cn] = en
    df.rename(columns=rename_map, inplace=True)

    # 解析日期
    if 'datetime' in df.columns:
        df['datetime'] = pd.to_datetime(df['datetime'])

    # 确保 trade_id 为整数
    if 'trade_id' in df.columns:
        df['trade_id'] = df['trade_id'].astype(int)

    # 标准化类型列：兼容中英文 TradingView 导出
    if 'type' in df.columns:
        df['type'] = df['type'].map(lambda v: TYPE_VALUE_MAPPING.get(str(v).strip(), str(v).strip()) if pd.notna(v) else v)

    # 数值列确保为 float
    float_cols = [
        'price', 'quantity', 'value', 'pnl_usdt', 'pnl_pct',
        'fav_excursion_usdt', 'fav_excursion_pct',
        'adv_excursion_usdt', 'adv_excursion_pct',
        'cum_pnl_usdt', 'cum_pnl_pct',
    ]
    for col in float_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    return df


def extract_capital_from_signal(signal_str):
    """从进场信号中提取资金池数值（# 后面的数字）"""
    if pd.isna(signal_str):
        return None
    match = re.search(r'#([\d.]+)', str(signal_str))
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            return None
    return None


def extract_drawdown_from_signal(signal_str):
    """从出场信号中提取最大浮亏（@ 后面的数字，自动转负）"""
    if pd.isna(signal_str):
        return None
    match = re.search(r'@([-]?[\d.]+)(%)?', str(signal_str))
    if match:
        try:
            value = float(match.group(1))
            return -abs(value) if value > 0 else value
        except ValueError:
            return None
    return None


def extract_strategy_name_from_signal(signal_str):
    """从信号中提取子策略名称"""
    if pd.isna(signal_str):
        return None
    signal = str(signal_str)
    # 进场信号格式示例: "策略1_0.948#1001.68", "策略3#1000.00", "补仓1_策略1"
    # 出场信号格式示例: "平仓_衰减@0.02%", "平仓_ATR@1.01%"
    match = re.search(r'(策略\d+)', signal)
    if match:
        return match.group(1)
    return None


def get_trade_summary(df):
    """获取交易清单基本摘要（兼容 TV 和 simple 格式）"""
    # simple 格式：无 type 列，每行就是一笔完整交易
    if 'type' not in df.columns:
        trade_count = len(df)
        summary = {
            'total_rows': trade_count,
            'entry_count': trade_count,
            'exit_count': trade_count,
        }
        # simple 格式用 entry_time / exit_time
        time_col = 'exit_time' if 'exit_time' in df.columns else 'entry_time'
        if time_col in df.columns and len(df) > 0:
            all_times = pd.concat([df['entry_time'], df['exit_time']]).dropna() if 'entry_time' in df.columns and 'exit_time' in df.columns else df[time_col].dropna()
            if len(all_times) > 0:
                summary['date_range_start'] = all_times.min().strftime('%Y-%m-%d')
                summary['date_range_end'] = all_times.max().strftime('%Y-%m-%d')
        return summary

    # TV 格式：原有逻辑（多头 + 空头）
    long_entries = df[df['type'] == TYPE_ENTRY]
    long_exits = df[df['type'] == TYPE_EXIT]
    short_entries = df[df['type'] == TYPE_SHORT_ENTRY]
    short_exits = df[df['type'] == TYPE_SHORT_EXIT]

    summary = {
        'total_rows': len(df),
        'entry_count': len(long_entries) + len(short_entries),
        'exit_count': len(long_exits) + len(short_exits),
    }

    if 'datetime' in df.columns and len(df) > 0:
        summary['date_range_start'] = df['datetime'].min().strftime('%Y-%m-%d')
        summary['date_range_end'] = df['datetime'].max().strftime('%Y-%m-%d')

    return summary


# ============================== AFML / Simple 格式解析 ==============================

# Simple 格式列映射（已闭合的逐笔交易）
SIMPLE_COLUMN_MAPPING = {
    '#': 'trade_id',
    'Dir': 'direction',
    'Entry Price': 'entry_price',
    'Close Price': 'exit_price',
    'PnL ($)': 'raw_pnl_usdt',
    'PnL (%)': 'pnl_pct',
    'Exit Reason': 'exit_reason',
    'Bet%': 'bet_pct',
    'Entry Time': 'entry_time',
    'Close Time': 'exit_time',
}


def detect_trade_format(file_path):
    """
    检测交易清单文件格式。

    Returns: 'tradingview' | 'simple' | 'binance'
    """
    # 币安合约仓位历史：前 15 行内含"代币名称"/"币种名称"/"币对"
    try:
        df_peek = pd.read_excel(file_path, header=None, nrows=15, engine='openpyxl')
        for i in range(len(df_peek)):
            row_str = ' '.join(str(v) for v in df_peek.iloc[i] if pd.notna(v))
            if any(kw in row_str for kw in ('代币名称', '币种名称', '币对')):
                return 'binance'
    except Exception:
        pass

    try:
        df_peek = pd.read_excel(file_path, header=None, nrows=1, engine='openpyxl')
        first_cell = str(df_peek.iloc[0, 0]) if not df_peek.empty else ''
        if 'AFML' in first_cell or 'Backtest Summary' in first_cell:
            return 'simple'
    except Exception:
        pass

    # 回退检测：看是否包含 TV 的标准列名（遍历所有 sheet）
    try:
        xls = pd.ExcelFile(file_path, engine='openpyxl')
        for name in xls.sheet_names:
            tmp = pd.read_excel(xls, sheet_name=name, nrows=2)
            if '交易 #' in tmp.columns or 'Trade #' in tmp.columns:
                return 'tradingview'
    except Exception:
        pass

    return 'simple'


def parse_afml_trade_list(file_path):
    """
    解析 AFML / Simple 格式的交易清单。

    文件结构：前 N 行为摘要区，之后是列头 + 交易数据。
    自动检测列头行（包含 '#' 和 'Dir' 的行）。

    返回标准化后的 DataFrame，每行一笔已闭合交易。
    """
    # 读取全部数据（无 header），自动检测列头行
    df_raw = pd.read_excel(file_path, header=None, engine='openpyxl')

    header_row = None
    for i in range(min(30, len(df_raw))):
        row_values = [str(v).strip() for v in df_raw.iloc[i].tolist() if pd.notna(v)]
        if '#' in row_values and 'Dir' in row_values:
            header_row = i
            break

    if header_row is None:
        raise ValueError('无法在文件中找到交易数据列头（需包含 # 和 Dir 列）')

    # 以检测到的行作为 header 重新读取
    df = pd.read_excel(file_path, header=header_row, engine='openpyxl')

    # 列名映射
    rename_map = {}
    for orig, internal in SIMPLE_COLUMN_MAPPING.items():
        if orig in df.columns:
            rename_map[orig] = internal
    df.rename(columns=rename_map, inplace=True)

    # 过滤无效行（trade_id 不是数字的行）
    if 'trade_id' in df.columns:
        df = df[pd.to_numeric(df['trade_id'], errors='coerce').notna()].copy()
        df['trade_id'] = df['trade_id'].astype(int)

    # 日期解析（去掉时区信息，与 TV 格式统一为 tz-naive）
    for col in ['entry_time', 'exit_time']:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], utc=True).dt.tz_convert(None)

    # 数值列
    float_cols = ['entry_price', 'exit_price', 'raw_pnl_usdt', 'pnl_pct', 'bet_pct']
    for col in float_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    # 方向标准化
    if 'direction' in df.columns:
        df['direction'] = df['direction'].str.upper().str.strip()

    df.reset_index(drop=True, inplace=True)
    return df


# ============================== 币安合约仓位历史解析 ==============================

# 币安列头关键词 → 内部名（按位置匹配，兼容不同导出版本）
_BINANCE_HEADER_KEYWORDS = ('代币名称', '币种名称', '币对')

# 币安列名映射
BINANCE_COLUMN_MAPPING = {
    '持仓方向': 'direction',
    '入场价格': 'entry_price',
    '平均收盘价': 'exit_price',
    '已平仓量': 'quantity',
    '结算盈亏': 'total_pnl_usdt',
    '状态': 'status',
}


def parse_binance_position_history(file_path):
    """
    解析币安合约仓位历史 Excel 导出文件。

    文件结构：前 N 行为元信息（用户 ID、周期等），之后是列头 + 交易数据。
    自动检测列头行（包含"代币名称"/"币种名称"/"币对"的行）。
    数据默认按时间倒序排列，本函数翻转为正序。
    时间为 UTC+8（文件头标注），解析后转 UTC。

    返回标准化后的 DataFrame，每行一笔已平仓交易。
    列：trade_id, direction, entry_price, exit_price, quantity,
        total_pnl_usdt, entry_time, exit_time
    """
    df_raw = pd.read_excel(file_path, header=None, engine='openpyxl')

    # 自动检测列头行
    header_row = None
    for i in range(min(20, len(df_raw))):
        row_values = [str(v).strip() for v in df_raw.iloc[i] if pd.notna(v)]
        row_str = ' '.join(row_values)
        if any(kw in row_str for kw in _BINANCE_HEADER_KEYWORDS):
            header_row = i
            break

    if header_row is None:
        raise ValueError('无法在文件中找到币安仓位历史列头（需包含"代币名称"等列）')

    # 以检测到的行作为 header 重新读取
    df = pd.read_excel(file_path, header=header_row, engine='openpyxl')

    # 列名可能包含斜杠变体（如"代币名称/币种名称/币对"），取第一段
    col_renames = {}
    for col in df.columns:
        clean = str(col).split('/')[0].strip()
        if clean in BINANCE_COLUMN_MAPPING:
            col_renames[col] = BINANCE_COLUMN_MAPPING[clean]
        elif any(kw in str(col) for kw in _BINANCE_HEADER_KEYWORDS):
            col_renames[col] = 'symbol'
    df.rename(columns=col_renames, inplace=True)

    # 币安导出列头有合并情况：开仓/平仓时间可能跨两列，用位置匹配
    # 找到"已打开"和"已关闭"列的位置
    orig_headers = pd.read_excel(file_path, header=None, nrows=header_row + 1, engine='openpyxl')
    header_vals = [str(v).strip() if pd.notna(v) else '' for v in orig_headers.iloc[header_row]]

    open_col_idx = None
    close_col_idx = None
    for ci, val in enumerate(header_vals):
        if '已打开' in val or 'Open' in val:
            open_col_idx = ci
        elif '已关闭' in val or 'Close' in val:
            if close_col_idx is None:  # 取第一个匹配
                close_col_idx = ci

    # 组装时间列（可能跨相邻列拼接日期+时间）
    if open_col_idx is not None:
        df['_open_raw'] = df.iloc[:, open_col_idx].astype(str)
        # 检查相邻列是否是时间部分
        if open_col_idx + 1 < len(df.columns):
            next_val = df.iloc[:, open_col_idx + 1].astype(str)
            if next_val.str.contains(r'\d{2}:\d{2}', na=False).any():
                df['_open_raw'] = df['_open_raw'] + ' ' + next_val
    if close_col_idx is not None:
        df['_close_raw'] = df.iloc[:, close_col_idx].astype(str)
        if close_col_idx + 1 < len(df.columns):
            next_val = df.iloc[:, close_col_idx + 1].astype(str)
            if next_val.str.contains(r'\d{2}:\d{2}', na=False).any():
                df['_close_raw'] = df['_close_raw'] + ' ' + next_val

    # 过滤：只保留已平仓记录
    if 'status' in df.columns:
        df = df[df['status'].astype(str).str.strip().str.lower() == 'closed'].copy()
    # 兜底：过滤空行（entry_price 不是数字的）
    if 'entry_price' in df.columns:
        df = df[pd.to_numeric(df['entry_price'], errors='coerce').notna()].copy()

    # 翻转为时间正序
    df = df.iloc[::-1].reset_index(drop=True)

    # 数值列转 float
    for col in ['entry_price', 'exit_price', 'quantity', 'total_pnl_usdt']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    # 方向标准化
    if 'direction' in df.columns:
        df['direction'] = df['direction'].str.strip().str.upper()

    # 时间解析（UTC+8 → UTC）
    from datetime import timezone, timedelta as td
    tz_utc8 = timezone(td(hours=8))

    for src, dst in [('_open_raw', 'entry_time'), ('_close_raw', 'exit_time')]:
        if src in df.columns:
            # 尝试多种格式
            parsed = pd.to_datetime(df[src], format='%y-%m-%d %H:%M:%S', errors='coerce')
            if parsed.isna().all():
                parsed = pd.to_datetime(df[src], errors='coerce')
            # 本地化为 UTC+8 后转 UTC
            df[dst] = parsed.dt.tz_localize(tz_utc8).dt.tz_convert('UTC')

    # 分配 trade_id
    df['trade_id'] = range(1, len(df) + 1)

    # 只保留需要的列
    keep_cols = ['trade_id', 'direction', 'entry_price', 'exit_price',
                 'quantity', 'total_pnl_usdt', 'entry_time', 'exit_time']
    keep_cols = [c for c in keep_cols if c in df.columns]
    df = df[keep_cols].copy()
    df.reset_index(drop=True, inplace=True)

    return df
