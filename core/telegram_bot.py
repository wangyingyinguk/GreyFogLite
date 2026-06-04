"""Telegram Bot 推送模块 —— 每日市场状态通知"""

import os
import logging
import requests
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler

log = logging.getLogger(__name__)

# ======================== 代理配置（复用 okx_kline 同款） ========================

_proxy_host = os.environ.get("PROXY_HOST", "127.0.0.1")
_proxy_port = os.environ.get("PROXY_PORT", "7890")
PROXIES = {
    "http": f"http://{_proxy_host}:{_proxy_port}",
    "https": f"http://{_proxy_host}:{_proxy_port}",
}


# ======================== Telegram API ========================

def send_telegram_message(bot_token, chat_id, text, parse_mode='HTML'):
    """发送 Telegram 消息（先代理再直连）"""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {'chat_id': chat_id, 'text': text, 'parse_mode': parse_mode}

    # 尝试1: 走代理
    try:
        resp = requests.post(url, json=payload, proxies=PROXIES, timeout=15)
        data = resp.json()
        if data.get('ok'):
            return {'success': True, 'error': ''}
        return {'success': False, 'error': data.get('description', '未知错误')}
    except Exception:
        pass

    # 尝试2: 直连
    try:
        resp = requests.post(url, json=payload, timeout=15)
        data = resp.json()
        if data.get('ok'):
            return {'success': True, 'error': ''}
        return {'success': False, 'error': data.get('description', '未知错误')}
    except Exception as e:
        return {'success': False, 'error': f'网络错误: {e}'}


def test_connection(bot_token, chat_id):
    """发送测试消息验证配置"""
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"✅ <b>灰雾 Telegram 推送测试成功</b>\n\n连接时间: {now}\n\n配置正确，可以启用每日推送。"
    return send_telegram_message(bot_token, chat_id, text)


# ======================== 消息组装 ========================

def compose_market_report():
    """
    组装每日市场状态简报。
    数据源：
      1. okx_kline.fetch_24h_ticker() — 主流币种 24h 行情
    """
    from core.okx_kline import fetch_24h_ticker, DEFAULT_PAIRS

    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    lines = [
        '<b>灰雾 · 每日市场简报</b>',
        f'<i>{now}</i>',
        '',
    ]

    # ---- 第一部分：主流币种 24h 行情 ----
    lines.append('📊 <b>主流币种 24h 行情</b>')
    lines.append('━━━━━━━━━━━━━━━━━━')

    for pair in DEFAULT_PAIRS:
        try:
            ticker = fetch_24h_ticker(pair)
        except Exception:
            continue
        if not ticker.get('success'):
            continue

        symbol = pair.replace('-', '/')
        price = ticker['last']
        pct = ticker['changePct24h']
        arrow = '📈' if pct >= 0 else '📉'
        sign = '+' if pct >= 0 else ''

        # 自适应小数位
        if price >= 1000:
            price_str = f'${price:,.0f}'
        elif price >= 1:
            price_str = f'${price:,.2f}'
        else:
            price_str = f'${price:.4f}'

        lines.append(f'{arrow} <b>{symbol}</b>  {price_str}  ({sign}{pct}%)')

    lines.append('')
    lines.append('<i>—— 灰雾 Trading Analysis Platform</i>')

    return '\n'.join(lines)


# ======================== 定时调度 ========================

_scheduler = None
_JOB_ID = 'daily_market_push'


def init_scheduler():
    """初始化定时调度器（仅调用一次），从 settings 读取配置。"""
    global _scheduler
    if _scheduler is not None:
        return

    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.start()

    from core.data_io import load_settings
    settings = load_settings()
    tg = settings.get('telegram', {})

    if tg.get('enabled') and tg.get('bot_token') and tg.get('chat_id'):
        push_time = tg.get('push_time', '08:00')
        _schedule_daily_job(push_time)
        log.info(f'[TG] 定时推送已启用，每天 {push_time} 推送')


def _schedule_daily_job(push_time_str):
    """设置或更新每日 cron 任务。"""
    global _scheduler
    if not _scheduler:
        return

    try:
        hour, minute = map(int, push_time_str.split(':'))
    except (ValueError, AttributeError):
        hour, minute = 8, 0

    # 移除已有任务
    if _scheduler.get_job(_JOB_ID):
        _scheduler.remove_job(_JOB_ID)

    _scheduler.add_job(
        _daily_push_job,
        'cron',
        hour=hour,
        minute=minute,
        id=_JOB_ID,
        replace_existing=True,
    )


def reschedule_push(push_time_str):
    """用户保存设置后调用，更新/移除定时任务。"""
    from core.data_io import load_settings
    settings = load_settings()
    tg = settings.get('telegram', {})

    if tg.get('enabled') and tg.get('bot_token') and tg.get('chat_id'):
        _schedule_daily_job(push_time_str)
        log.info(f'[TG] 定时推送已更新: {push_time_str}')
    else:
        # 未启用或配置不全，移除任务
        if _scheduler and _scheduler.get_job(_JOB_ID):
            _scheduler.remove_job(_JOB_ID)
            log.info('[TG] 定时推送已停用')


def _daily_push_job():
    """定时任务执行体：组装并发送市场简报。"""
    from core.data_io import load_settings
    settings = load_settings()
    tg = settings.get('telegram', {})

    if not tg.get('enabled'):
        return

    bot_token = tg.get('bot_token', '')
    chat_id = tg.get('chat_id', '')
    if not bot_token or not chat_id:
        return

    try:
        text = compose_market_report()
        result = send_telegram_message(bot_token, chat_id, text)
        if result['success']:
            log.info('[TG] 每日市场简报推送成功')
        else:
            log.warning(f'[TG] 推送失败: {result["error"]}')
    except Exception as e:
        log.error(f'[TG] 推送异常: {e}')


def trigger_manual_push():
    """手动触发推送（从 API 调用）。"""
    from core.data_io import load_settings
    settings = load_settings()
    tg = settings.get('telegram', {})

    bot_token = tg.get('bot_token', '')
    chat_id = tg.get('chat_id', '')

    if not bot_token or not chat_id:
        return {'success': False, 'error': '请先配置 Bot Token 和 Chat ID'}

    try:
        text = compose_market_report()
        return send_telegram_message(bot_token, chat_id, text)
    except Exception as e:
        return {'success': False, 'error': f'组装消息失败: {e}'}
