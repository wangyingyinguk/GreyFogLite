"""灰雾 — 全局设置 + Telegram 推送 Blueprint"""

import logging
import re

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify

log = logging.getLogger('greyfog.bp.settings')
from core.data_io import load_settings, save_settings
from core.telegram_bot import (
    reschedule_push as tg_reschedule,
    trigger_manual_push as tg_manual_push,
    test_connection as tg_test_connection,
)

bp = Blueprint('settings', __name__)


# ============================== 全局设置 ==============================

@bp.route('/settings', methods=['GET', 'POST'])
def settings_page():
    settings = load_settings()
    # 确保 market_adapt_thresholds 存在默认值
    if 'market_adapt_thresholds' not in settings:
        settings['market_adapt_thresholds'] = {
            'bad_trade_drawdown_sigma': 1.5,
            'extreme_drawdown_sigma': 2.5,
            'bad_streak_min': 3,
            'extreme_streak_min': 5,
        }
    if request.method == 'POST':
        try:
            wr = float(request.form.get('wr_threshold', 50))
            plr = float(request.form.get('plr_threshold', 1.5))
            wr = max(10, min(90, wr))
            plr = max(0.3, min(10, plr))
            settings['profile_thresholds'] = {
                'win_rate': round(wr, 1),
                'profit_loss_ratio': round(plr, 2),
            }

            # 市场适应性阈值
            bd_sigma = float(request.form.get('bad_drawdown_sigma', 1.5))
            ex_sigma = float(request.form.get('extreme_drawdown_sigma', 2.5))
            bad_streak = int(request.form.get('bad_streak_min', 3))
            ex_streak = int(request.form.get('extreme_streak_min', 5))
            bd_sigma = max(0.5, min(4.0, bd_sigma))
            ex_sigma = max(1.0, min(5.0, ex_sigma))
            bad_streak = max(2, min(10, bad_streak))
            ex_streak = max(3, min(15, ex_streak))
            settings['market_adapt_thresholds'] = {
                'bad_trade_drawdown_sigma': round(bd_sigma, 1),
                'extreme_drawdown_sigma': round(ex_sigma, 1),
                'bad_streak_min': bad_streak,
                'extreme_streak_min': ex_streak,
            }

            save_settings(settings)
            flash('设置已保存', 'success')
        except (ValueError, TypeError):
            flash('输入格式错误', 'error')
        return redirect(url_for('settings.settings_page'))
    return render_template('settings.html', settings=settings)


# ============================== Telegram 推送 API ==============================

@bp.route('/api/telegram/test', methods=['POST'])
def api_telegram_test():
    """测试 Telegram Bot 连通性"""
    data = request.get_json(force=True)
    bot_token = data.get('bot_token', '').strip()
    chat_id = data.get('chat_id', '').strip()
    if not bot_token or not chat_id:
        return jsonify({'success': False, 'error': '请填写 Bot Token 和 Chat ID'})
    return jsonify(tg_test_connection(bot_token, chat_id))


@bp.route('/api/telegram/push', methods=['POST'])
def api_telegram_push():
    """手动触发一次市场状态推送"""
    return jsonify(tg_manual_push())


@bp.route('/api/telegram/settings', methods=['POST'])
def api_telegram_save():
    """保存 Telegram 推送设置"""
    data = request.get_json(force=True)
    settings = load_settings()

    enabled = bool(data.get('enabled', False))
    bot_token = data.get('bot_token', '').strip()
    chat_id = data.get('chat_id', '').strip()
    push_time = data.get('push_time', '08:00').strip()

    if not re.match(r'^\d{2}:\d{2}$', push_time):
        push_time = '08:00'

    settings['telegram'] = {
        'enabled': enabled,
        'bot_token': bot_token,
        'chat_id': chat_id,
        'push_time': push_time,
    }
    save_settings(settings)
    tg_reschedule(push_time)

    return jsonify({'success': True, 'message': '设置已保存'})
