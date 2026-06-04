"""K线数据本地缓存 —— SQLite 存储，支持增量更新

表结构:
    klines:     (pair, timeframe, ts, open, high, low, close, vol, vol_ccy)
    sync_meta:  (pair, timeframe, latest_ts, earliest_ts, candle_count, updated_at)

用法:
    from core.kline_cache import init_db, sync_all, query_candles, get_cache_stats

    init_db()                           # 建表
    sync_all()                          # 全量/增量同步（后台线程）
    data = query_candles('BTC-USDT', '1H', limit=1000)  # 查询
"""

import sqlite3
import os
import time
import logging
import threading
from datetime import datetime

from config import DATA_DIR

log = logging.getLogger('greyfog.kline_cache')

DB_PATH = os.path.join(DATA_DIR, 'kline_cache.db')

# ======================== 缓存配置 ========================

CACHE_PAIRS = ['BTC-USDT', 'ETH-USDT', 'XRP-USDT', 'DOGE-USDT']
CACHE_TIMEFRAMES = ['5m', '15m', '1H', '4H', '1D', '1W', '1M']
CACHE_START_DATE = '2019-01-01'

# ======================== 同步状态（线程安全） ========================

_sync_lock = threading.Lock()
_sync_status = {
    'running': False,
    'progress': 0,          # 0-100
    'current_pair': '',
    'current_tf': '',
    'message': '',
    'total_saved': 0,
    'started_at': None,
    'finished_at': None,
    'error': None,
}


def _update_status(**kwargs):
    with _sync_lock:
        _sync_status.update(kwargs)


def get_sync_status():
    """获取当前同步状态（线程安全）"""
    with _sync_lock:
        return dict(_sync_status)


# ======================== 数据库操作 ========================

def _get_conn():
    """获取 SQLite 连接"""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    """初始化数据库表和索引"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = _get_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS klines (
            pair      TEXT    NOT NULL,
            timeframe TEXT    NOT NULL,
            ts        INTEGER NOT NULL,
            open      REAL    NOT NULL,
            high      REAL    NOT NULL,
            low       REAL    NOT NULL,
            close     REAL    NOT NULL,
            vol       REAL    NOT NULL,
            vol_ccy   REAL    NOT NULL,
            PRIMARY KEY (pair, timeframe, ts)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sync_meta (
            pair         TEXT NOT NULL,
            timeframe    TEXT NOT NULL,
            latest_ts    INTEGER,
            earliest_ts  INTEGER,
            candle_count INTEGER DEFAULT 0,
            updated_at   TEXT,
            PRIMARY KEY (pair, timeframe)
        )
    """)
    # Funding rate 缓存表（每 8h 一个值）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS funding_rates (
            pair          TEXT    NOT NULL,
            ts            INTEGER NOT NULL,
            funding_rate  REAL    NOT NULL,
            PRIMARY KEY (pair, ts)
        )
    """)
    conn.commit()
    conn.close()


def save_candles(pair, timeframe, candles):
    """批量保存 K 线（INSERT OR REPLACE），返回保存数量"""
    if not candles:
        return 0

    conn = _get_conn()
    conn.executemany(
        """INSERT OR REPLACE INTO klines
           (pair, timeframe, ts, open, high, low, close, vol, vol_ccy)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [(pair, timeframe,
          c['ts'], c['open'], c['high'], c['low'], c['close'],
          c['vol'], c['vol_ccy']) for c in candles]
    )

    # 更新 sync_meta
    row = conn.execute(
        "SELECT COUNT(*), MAX(ts), MIN(ts) FROM klines WHERE pair=? AND timeframe=?",
        (pair, timeframe)
    ).fetchone()
    conn.execute(
        """INSERT OR REPLACE INTO sync_meta
           (pair, timeframe, latest_ts, earliest_ts, candle_count, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (pair, timeframe, row[1], row[2], row[0], datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    return len(candles)


def query_candles(pair, timeframe, start_ts=None, end_ts=None, limit=None):
    """
    查询缓存的 K 线数据。

    Args:
        pair:      交易对 (e.g. 'BTC-USDT')
        timeframe: 时间框架 (e.g. '1H')
        start_ts:  起始时间戳(ms)，可选
        end_ts:    结束时间戳(ms)，可选
        limit:     返回数量上限（取最新的 N 根），可选

    Returns:
        list of dict, 按 ts 升序排列
    """
    init_db()
    conn = _get_conn()

    if limit and not start_ts and not end_ts:
        # 取最新的 N 根：先倒序取 limit 条，再正序返回
        sql = ("SELECT ts, open, high, low, close, vol, vol_ccy "
               "FROM klines WHERE pair=? AND timeframe=? "
               "ORDER BY ts DESC LIMIT ?")
        rows = conn.execute(sql, (pair, timeframe, limit)).fetchall()
        rows = list(reversed(rows))
    else:
        sql = ("SELECT ts, open, high, low, close, vol, vol_ccy "
               "FROM klines WHERE pair=? AND timeframe=?")
        params = [pair, timeframe]
        if start_ts:
            sql += " AND ts >= ?"
            params.append(start_ts)
        if end_ts:
            sql += " AND ts <= ?"
            params.append(end_ts)
        sql += " ORDER BY ts ASC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        rows = conn.execute(sql, params).fetchall()

    conn.close()

    return [
        {'ts': r[0], 'open': r[1], 'high': r[2], 'low': r[3],
         'close': r[4], 'vol': r[5], 'vol_ccy': r[6]}
        for r in rows
    ]


def get_meta(pair, timeframe):
    """获取某个 pair/tf 的缓存元信息"""
    init_db()
    conn = _get_conn()
    row = conn.execute(
        "SELECT latest_ts, earliest_ts, candle_count, updated_at "
        "FROM sync_meta WHERE pair=? AND timeframe=?",
        (pair, timeframe)
    ).fetchone()
    conn.close()
    if not row:
        return None
    return {
        'latest_ts': row[0],
        'earliest_ts': row[1],
        'count': row[2],
        'updated_at': row[3],
    }


def get_cache_stats():
    """获取所有 pair/tf 缓存统计"""
    init_db()
    conn = _get_conn()
    rows = conn.execute(
        "SELECT pair, timeframe, latest_ts, earliest_ts, candle_count, updated_at "
        "FROM sync_meta ORDER BY pair, timeframe"
    ).fetchall()
    conn.close()

    stats = []
    for r in rows:
        stats.append({
            'pair': r[0],
            'timeframe': r[1],
            'latest_ts': r[2],
            'earliest_ts': r[3],
            'count': r[4],
            'updated_at': r[5],
            'latest_date': (datetime.utcfromtimestamp(r[2] / 1000).strftime('%Y-%m-%d %H:%M')
                           if r[2] else None),
            'earliest_date': (datetime.utcfromtimestamp(r[3] / 1000).strftime('%Y-%m-%d %H:%M')
                             if r[3] else None),
        })
    return stats


# ======================== 辅助查询 ========================

def get_latest_prices(pairs=None):
    """获取各币种最新价格和日涨跌幅（从缓存读取，极快）"""
    pairs = pairs or CACHE_PAIRS
    init_db()
    conn = _get_conn()
    result = {}
    for pair in pairs:
        # 依次尝试 1D → 4H → 1H 时间框架
        for tf in ['1D', '4H', '1H']:
            rows = conn.execute(
                "SELECT ts, open, close FROM klines "
                "WHERE pair=? AND timeframe=? ORDER BY ts DESC LIMIT 2",
                (pair, tf)
            ).fetchall()
            if rows:
                price = rows[0][2]
                change = 0
                if len(rows) >= 2:
                    change = (rows[0][2] - rows[1][2]) / rows[1][2] * 100
                result[pair] = {
                    'price': price,
                    'change': round(change, 2),
                    'ts': rows[0][0],
                }
                break
    conn.close()
    return result


def query_candles_before(pair, timeframe, before_ts, limit):
    """获取某时间戳之前最新的 N 根K线（用于日期范围不足时回填）"""
    init_db()
    conn = _get_conn()
    rows = conn.execute(
        "SELECT ts, open, high, low, close, vol, vol_ccy FROM klines "
        "WHERE pair=? AND timeframe=? AND ts < ? ORDER BY ts DESC LIMIT ?",
        (pair, timeframe, before_ts, limit)
    ).fetchall()
    conn.close()
    return [
        {'ts': r[0], 'open': r[1], 'high': r[2], 'low': r[3],
         'close': r[4], 'vol': r[5], 'vol_ccy': r[6]}
        for r in reversed(rows)
    ]


def query_candles_after(pair, timeframe, after_ts, limit):
    """获取某时间戳之后最早的 N 根K线（用于滚动加载）"""
    init_db()
    conn = _get_conn()
    rows = conn.execute(
        "SELECT ts, open, high, low, close, vol, vol_ccy FROM klines "
        "WHERE pair=? AND timeframe=? AND ts > ? ORDER BY ts ASC LIMIT ?",
        (pair, timeframe, after_ts, limit)
    ).fetchall()
    conn.close()
    return [
        {'ts': r[0], 'open': r[1], 'high': r[2], 'low': r[3],
         'close': r[4], 'vol': r[5], 'vol_ccy': r[6]}
        for r in rows
    ]


_TF_MS = {
    '5m': 300_000, '15m': 900_000, '30m': 1_800_000,
    '1H': 3_600_000, '2H': 7_200_000, '4H': 14_400_000,
    '1D': 86_400_000, '1W': 604_800_000, '1M': 2_592_000_000,
}


def is_stale(pair, timeframe):
    """判断缓存是否过期（超过 2 个周期未更新）"""
    meta = get_meta(pair, timeframe)
    if not meta or not meta['latest_ts']:
        return True
    interval = _TF_MS.get(timeframe, 3_600_000)
    now_ts = int(time.time() * 1000)
    return (now_ts - meta['latest_ts']) > interval * 2


def quick_refresh(pair, timeframe):
    """快速增量刷新 —— 只拉取缓存之后的新K线"""
    from core.okx_kline import fetch_kline

    meta = get_meta(pair, timeframe)
    if not meta or not meta['latest_ts']:
        return 0

    try:
        result = fetch_kline(inst_id=pair, bar=timeframe, limit=300)
        if result.get('success') and result.get('data'):
            new_candles = [c for c in result['data'] if c['ts'] > meta['latest_ts']]
            if new_candles:
                return save_candles(pair, timeframe, new_candles)
    except Exception:
        log.debug('quick_refresh 失败: %s/%s', pair, timeframe, exc_info=True)
    return 0


# ======================== 同步引擎 ========================

def _sync_one(pair, tf, start_ts):
    """
    同步单个 pair/tf 组合。
    策略：
      1) 查看已有缓存的最新/最早时间戳
      2) 增量更新：从 latest_ts 到当前
      3) 回填：从 earliest_ts 到 start_ts（分块执行，每月一批保存）
    """
    from core.okx_kline import fetch_historical_range

    meta = get_meta(pair, tf)
    saved = 0
    now_ts = int(time.time() * 1000)

    # 30天为一个块（毫秒）
    CHUNK_MS = 30 * 24 * 3600 * 1000

    if meta and meta['latest_ts'] and meta['earliest_ts']:
        # ---- 增量更新（从缓存最新 → 现在）----
        gap_new = now_ts - meta['latest_ts']
        if gap_new > 0:
            _update_status(message=f'{pair} {tf}: 增量更新...')
            new_candles = fetch_historical_range(
                pair, tf,
                start_ts=meta['latest_ts'],
                end_ts=now_ts,
            )
            if new_candles:
                saved += save_candles(pair, tf, new_candles)

        # ---- 分块回填（从缓存最早 → 目标起点）----
        if meta['earliest_ts'] > start_ts:
            chunk_end = meta['earliest_ts']
            while chunk_end > start_ts:
                chunk_start = max(start_ts, chunk_end - CHUNK_MS)
                dt_label = datetime.fromtimestamp(chunk_start/1000).strftime("%Y-%m")
                _update_status(message=f'{pair} {tf}: 回填 {dt_label} (+{saved})')
                chunk_candles = fetch_historical_range(
                    pair, tf,
                    start_ts=chunk_start,
                    end_ts=chunk_end,
                )
                if chunk_candles:
                    n = save_candles(pair, tf, chunk_candles)
                    saved += n
                    _update_status(total_saved=saved)
                chunk_end = chunk_start
    else:
        # ---- 全量拉取（也分块）----
        chunk_end = now_ts
        while chunk_end > start_ts:
            chunk_start = max(start_ts, chunk_end - CHUNK_MS)
            dt_label = datetime.fromtimestamp(chunk_start/1000).strftime("%Y-%m")
            _update_status(message=f'{pair} {tf}: 拉取 {dt_label} (+{saved})')
            chunk_candles = fetch_historical_range(
                pair, tf,
                start_ts=chunk_start,
                end_ts=chunk_end,
            )
            if chunk_candles:
                n = save_candles(pair, tf, chunk_candles)
                saved += n
                _update_status(total_saved=saved)
            chunk_end = chunk_start

    return saved


def sync_all(pairs=None, timeframes=None, start_date=None):
    """
    同步所有配置的 K 线到本地缓存。
    首次全量约 6-8 分钟，后续增量很快。
    """
    pairs = pairs or CACHE_PAIRS
    timeframes = timeframes or CACHE_TIMEFRAMES
    start_date = start_date or CACHE_START_DATE
    start_ts = int(datetime.strptime(start_date, '%Y-%m-%d').timestamp() * 1000)

    init_db()

    total_tasks = len(pairs) * len(timeframes)
    current_task = 0
    total_saved = 0

    _update_status(
        running=True, progress=0,
        current_pair='', current_tf='',
        message='开始同步...',
        total_saved=0,
        started_at=datetime.now().isoformat(),
        finished_at=None, error=None,
    )

    try:
        for pair in pairs:
            for tf in timeframes:
                current_task += 1
                pct = int((current_task - 1) / total_tasks * 100)
                _update_status(
                    progress=pct,
                    current_pair=pair,
                    current_tf=tf,
                    message=f'同步 {pair} {tf} ({current_task}/{total_tasks})',
                )

                n = _sync_one(pair, tf, start_ts)
                total_saved += n

                _update_status(
                    total_saved=total_saved,
                    message=f'{pair} {tf}: +{n} 根K线',
                )

        _update_status(
            running=False, progress=100,
            message=f'同步完成，共保存 {total_saved} 根K线',
            total_saved=total_saved,
            finished_at=datetime.now().isoformat(),
        )

    except Exception as e:
        _update_status(
            running=False,
            message=f'同步出错: {str(e)}',
            error=str(e),
            finished_at=datetime.now().isoformat(),
        )
        log.exception('K线同步出错')


_sync_thread = None


def start_sync(pairs=None, timeframes=None, start_date=None):
    """在后台线程启动同步，避免阻塞 Flask 请求"""
    global _sync_thread

    status = get_sync_status()
    if status['running']:
        return False, '同步任务正在进行中'

    _sync_thread = threading.Thread(
        target=sync_all,
        kwargs={'pairs': pairs, 'timeframes': timeframes, 'start_date': start_date},
        daemon=True,
    )
    _sync_thread.start()
    return True, '同步已启动'


# ======================== Funding Rate 缓存 ========================

def save_funding_rates(pair, records):
    """批量保存 funding rate（INSERT OR REPLACE），返回保存数量"""
    if not records:
        return 0
    init_db()
    conn = _get_conn()
    conn.executemany(
        """INSERT OR REPLACE INTO funding_rates (pair, ts, funding_rate)
           VALUES (?, ?, ?)""",
        [(pair, r['ts'], r['funding_rate']) for r in records]
    )
    conn.commit()
    conn.close()
    return len(records)


def query_funding_rates(pair, start_ts=None, end_ts=None):
    """
    查询缓存的 funding rate。

    Returns:
        list of { ts, funding_rate }，按 ts 升序
    """
    init_db()
    conn = _get_conn()
    sql = "SELECT ts, funding_rate FROM funding_rates WHERE pair=?"
    params = [pair]
    if start_ts:
        sql += " AND ts >= ?"
        params.append(start_ts)
    if end_ts:
        sql += " AND ts <= ?"
        params.append(end_ts)
    sql += " ORDER BY ts ASC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [{'ts': r[0], 'funding_rate': r[1]} for r in rows]


def get_funding_rate_meta(pair):
    """获取 funding rate 缓存元信息"""
    init_db()
    conn = _get_conn()
    row = conn.execute(
        "SELECT COUNT(*), MAX(ts), MIN(ts) FROM funding_rates WHERE pair=?",
        (pair,)
    ).fetchone()
    conn.close()
    if not row or row[0] == 0:
        return None
    return {
        'count': row[0],
        'latest_ts': row[1],
        'earliest_ts': row[2],
    }


def sync_funding_rates(pair, start_ts=None):
    """
    增量同步 funding rate：从缓存最新时间戳到当前。

    Args:
        pair:     交易对（如 'BTC-USDT'）
        start_ts: 回填起点(ms)，默认 2020-01-01
    """
    from core.okx_kline import fetch_funding_rate_extended

    meta = get_funding_rate_meta(pair)
    if meta and meta['latest_ts']:
        # 增量：从最新记录之后开始
        fetch_start = meta['latest_ts']
    else:
        # 首次：从指定起点开始
        fetch_start = start_ts or int(datetime(2020, 1, 1).timestamp() * 1000)

    now_ms = int(time.time() * 1000)
    records = fetch_funding_rate_extended(
        inst_id=pair,
        start_ts=fetch_start,
        end_ts=now_ms,
    )

    if records:
        saved = save_funding_rates(pair, records)
        return saved
    return 0
