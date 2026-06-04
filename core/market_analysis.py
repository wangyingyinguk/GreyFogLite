"""加密货币市场历史分析模块 —— 按月记录 BTC 及大盘主要状态"""

# 市场阶段定义
PHASE_BULL = 'bull'           # 牛市上涨
PHASE_BEAR = 'bear'           # 熊市下跌
PHASE_CONSOLIDATION = 'consolidation'  # 横盘震荡
PHASE_RECOVERY = 'recovery'   # 底部修复 / 反弹
PHASE_EUPHORIA = 'euphoria'   # 疯牛 / 极端乐观
PHASE_CRASH = 'crash'         # 暴跌 / 恐慌

PHASE_META = {
    PHASE_BULL:          {'label': '牛市', 'color': '#059669', 'icon': '📈', 'bg': '#05966910'},
    PHASE_BEAR:          {'label': '熊市', 'color': '#dc2626', 'icon': '📉', 'bg': '#dc262610'},
    PHASE_CONSOLIDATION: {'label': '震荡', 'color': '#d97706', 'icon': '↔️', 'bg': '#d9770610'},
    PHASE_RECOVERY:      {'label': '修复', 'color': '#3b82f6', 'icon': '🔄', 'bg': '#3b82f610'},
    PHASE_EUPHORIA:      {'label': '疯牛', 'color': '#7c3aed', 'icon': '🚀', 'bg': '#7c3aed10'},
    PHASE_CRASH:         {'label': '暴跌', 'color': '#be123c', 'icon': '💥', 'bg': '#be123c10'},
}


def get_market_history():
    """返回完整的月度市场历史数据列表（2018-01 至 2026-02）。"""
    return list(MONTHLY_DATA)


def get_market_summary():
    """返回市场阶段统计摘要。"""
    phase_counts = {}
    for d in MONTHLY_DATA:
        p = d['phase']
        phase_counts[p] = phase_counts.get(p, 0) + 1

    return {
        'total_months': len(MONTHLY_DATA),
        'phase_counts': phase_counts,
        'date_range': f"{MONTHLY_DATA[0]['month']} ~ {MONTHLY_DATA[-1]['month']}",
    }


# ============================== 月度数据（2018-01 ~ 2026-02）==============================
# btc_open / btc_close: 月初/月末 BTC 大致价格 (USD)
# btc_change_pct: 月涨跌幅 (%)
# phase: 市场阶段
# events: 关键事件
# summary: 月度小结

MONTHLY_DATA = [
    # ==================== 2018 ====================
    {
        'month': '2018-01', 'btc_open': 14000, 'btc_close': 10200, 'btc_change_pct': -27.1,
        'phase': PHASE_CRASH,
        'events': ['2017 年底 BTC 创 20000 高点后暴跌', '韩国加密监管传闻', 'Coincheck 被盗 5.3 亿美元 NEM'],
        'summary': '2017 牛市泡沫破裂，BTC 从 14000 暴跌至 10000 以下。全球监管收紧信号频出。'
    },
    {
        'month': '2018-02', 'btc_open': 10200, 'btc_close': 10500, 'btc_change_pct': 2.9,
        'phase': PHASE_RECOVERY,
        'events': ['BTC 一度跌至 6000 后反弹至 11000', '市场尝试修复', '各国监管态度分化'],
        'summary': '月初暴跌至 6000 后出现 V 型反弹，市场试图在 10000-11000 稳住。'
    },
    {
        'month': '2018-03', 'btc_open': 10500, 'btc_close': 7000, 'btc_change_pct': -33.3,
        'phase': PHASE_BEAR,
        'events': ['Google、Twitter 禁止加密广告', 'Mt.Gox 信托人抛售 BTC', 'SEC 对 ICO 加强审查'],
        'summary': 'BTC 持续下跌。谷歌禁加密广告 + Mt.Gox 信托人大量抛售造成恐慌。'
    },
    {
        'month': '2018-04', 'btc_open': 7000, 'btc_close': 9200, 'btc_change_pct': 31.4,
        'phase': PHASE_RECOVERY,
        'events': ['超跌反弹', '空头挤压', 'BTC 从 6500 低点回升'],
        'summary': '超跌后技术反弹，BTC 从 7000 拉升至 9200。但仍处于下降趋势中。'
    },
    {
        'month': '2018-05', 'btc_open': 9200, 'btc_close': 7500, 'btc_change_pct': -18.5,
        'phase': PHASE_BEAR,
        'events': ['反弹乏力', 'SEC 调查 BTC 价格操纵', '市场持续失血'],
        'summary': '4 月反弹未能延续，BTC 重新进入下行通道。市场情绪低迷。'
    },
    {
        'month': '2018-06', 'btc_open': 7500, 'btc_close': 6400, 'btc_change_pct': -14.7,
        'phase': PHASE_BEAR,
        'events': ['韩国交易所 Bithumb 被盗', 'EOS 主网上线', '市场缺乏利好'],
        'summary': 'BTC 持续下跌，市场信心严重不足。ICO 退潮，项目大量归零。'
    },
    {
        'month': '2018-07', 'btc_open': 6400, 'btc_close': 7700, 'btc_change_pct': 20.3,
        'phase': PHASE_RECOVERY,
        'events': ['BlackRock 研究加密投资', 'SEC 考虑 BTC ETF', '短暂乐观情绪'],
        'summary': 'BTC ETF 传闻带来希望，BTC 反弹至 8500 后回落至 7700。'
    },
    {
        'month': '2018-08', 'btc_open': 7700, 'btc_close': 7000, 'btc_change_pct': -9.1,
        'phase': PHASE_BEAR,
        'events': ['SEC 拒绝多个 BTC ETF 申请', '市场希望落空', 'ETH 从年初高点跌超 80%'],
        'summary': 'SEC 连续拒绝 ETF 申请，市场希望破灭。山寨币全面崩溃。'
    },
    {
        'month': '2018-09', 'btc_open': 7000, 'btc_close': 6600, 'btc_change_pct': -5.7,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 在 6000-7000 区间窄幅震荡', '波动率历史低位', '市场冷清'],
        'summary': 'BTC 在 6000-7000 之间极窄震荡。市场交投清淡，如同一潭死水。'
    },
    {
        'month': '2018-10', 'btc_open': 6600, 'btc_close': 6300, 'btc_change_pct': -4.5,
        'phase': PHASE_CONSOLIDATION,
        'events': ['Tether (USDT) 一度脱锚至 0.85', '市场恐慌但 BTC 相对稳定', '波动率继续创低'],
        'summary': '暴风雨前的宁静。USDT 脱锚引发小恐慌，但 BTC 勉强守住 6000。'
    },
    {
        'month': '2018-11', 'btc_open': 6300, 'btc_close': 4000, 'btc_change_pct': -36.5,
        'phase': PHASE_CRASH,
        'events': ['BCH 硬分叉大战（BCH ABC vs BSV）', 'BTC 跌破 6000 关键支撑', '恐慌性抛售', '全年最惨月份'],
        'summary': '灾难性崩盘！BCH 内战引发全市场恐慌，BTC 跌破长期支撑位 6000 后一路暴跌至 4000。'
    },
    {
        'month': '2018-12', 'btc_open': 4000, 'btc_close': 3700, 'btc_change_pct': -7.5,
        'phase': PHASE_BEAR,
        'events': ['BTC 最低触及 3100', '加密寒冬深处', '矿机按废铁价出售', '行业大量裁员'],
        'summary': 'BTC 最低跌至 3100，加密寒冬最深处。全年跌幅超 70%，行业哀鸿遍野。'
    },

    # ==================== 2019 ====================
    {
        'month': '2019-01', 'btc_open': 3700, 'btc_close': 3400, 'btc_change_pct': -8.1,
        'phase': PHASE_BEAR,
        'events': ['熊市延续', '交易所频出安全事件', 'Ethereum Constantinople 升级推迟'],
        'summary': 'BTC 在 3400-3700 低位徘徊。市场毫无起色，寒冬仍在继续。'
    },
    {
        'month': '2019-02', 'btc_open': 3400, 'btc_close': 3800, 'btc_change_pct': 11.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 小幅反弹', 'JP Morgan 推出 JPM Coin', 'Facebook 布局加密'],
        'summary': 'BTC 出现企稳迹象。传统金融巨头开始布局加密领域（JP Morgan、Facebook）。'
    },
    {
        'month': '2019-03', 'btc_open': 3800, 'btc_close': 4100, 'btc_change_pct': 7.9,
        'phase': PHASE_RECOVERY,
        'events': ['BTC 缓慢回升', 'IEO（交易所初始发行）兴起', '市场出现复苏信号'],
        'summary': 'BTC 从底部缓慢复苏至 4100。IEO 热潮取代 ICO，为市场注入新活力。'
    },
    {
        'month': '2019-04', 'btc_open': 4100, 'btc_close': 5300, 'btc_change_pct': 29.3,
        'phase': PHASE_BULL,
        'events': ['BTC 突破 5000 重要心理关口', '空头被大量挤压', '市场情绪明显回暖'],
        'summary': '关键突破！BTC 突破 5000 引发空头挤压，市场信心开始恢复。'
    },
    {
        'month': '2019-05', 'btc_open': 5300, 'btc_close': 8600, 'btc_change_pct': 62.3,
        'phase': PHASE_BULL,
        'events': ['中美贸易战升级推动避险需求', 'BTC 连续突破 6000-8000', '币安被盗 7000 BTC'],
        'summary': 'BTC 单月暴涨超 60%！中美贸易摩擦带来避险叙事，散户 FOMO 情绪爆发。'
    },
    {
        'month': '2019-06', 'btc_open': 8600, 'btc_close': 10800, 'btc_change_pct': 25.6,
        'phase': PHASE_EUPHORIA,
        'events': ['Facebook 发布 Libra 白皮书', 'BTC 冲至 13800', '全球监管关注加密'],
        'summary': 'Facebook 的 Libra 计划引爆全球关注，BTC 一度冲至 13800。但月末回调至 10800。'
    },
    {
        'month': '2019-07', 'btc_open': 10800, 'btc_close': 10500, 'btc_change_pct': -2.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['美国国会就 Libra 展开听证', '特朗普首次公开批评 BTC', 'BTC 在 10000 附近震荡'],
        'summary': 'BTC 高位震荡整理。Libra 引发的监管讨论持续，特朗普首次在推特上抨击加密货币。'
    },
    {
        'month': '2019-08', 'btc_open': 10500, 'btc_close': 9600, 'btc_change_pct': -8.6,
        'phase': PHASE_CONSOLIDATION,
        'events': ['Bakkt BTC 期货即将上线', '中美贸易战持续', '市场观望情绪浓厚'],
        'summary': 'BTC 从 12000 缓慢回落至 9600。市场对 Bakkt 期货期望很高但落地前保持观望。'
    },
    {
        'month': '2019-09', 'btc_open': 9600, 'btc_close': 8300, 'btc_change_pct': -13.5,
        'phase': PHASE_BEAR,
        'events': ['Bakkt 上线表现不及预期', 'BTC 跌破 10000 后加速下跌', '算力持续创新高'],
        'summary': 'Bakkt 期货上线后表现令市场失望，BTC 跌破 10000 关键位后加速下行。'
    },
    {
        'month': '2019-10', 'btc_open': 8300, 'btc_close': 9200, 'btc_change_pct': 10.8,
        'phase': PHASE_BULL,
        'events': ['习近平发表区块链讲话', 'BTC 单日暴涨 40% 至 10000', '中国概念币暴涨'],
        'summary': '习近平"把区块链作为核心技术突破口"讲话引爆市场，BTC 单日暴涨 40%。'
    },
    {
        'month': '2019-11', 'btc_open': 9200, 'btc_close': 7500, 'btc_change_pct': -18.5,
        'phase': PHASE_BEAR,
        'events': ['中国概念炒作退潮', '中国打击虚拟货币交易', 'BTC 持续回落'],
        'summary': '中国"区块链不是炒币"定调后市场快速降温。BTC 从 9200 持续下跌至 7500。'
    },
    {
        'month': '2019-12', 'btc_open': 7500, 'btc_close': 7200, 'btc_change_pct': -4.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['年底盘整', '2019 全年 BTC 涨幅约 90%', '机构入场信号出现'],
        'summary': 'BTC 在 7000 附近收尾。尽管下半年回调明显，2019 全年从 3700 涨至 7200，涨幅约 90%。'
    },

    # ==================== 2020 ====================
    {
        'month': '2020-01', 'btc_open': 7200, 'btc_close': 9350, 'btc_change_pct': 29.9,
        'phase': PHASE_RECOVERY,
        'events': ['BTC 从 2019 年底 7200 反弹', '中美贸易协议签署带来乐观情绪'],
        'summary': '新年开门红，BTC 大幅反弹至 9300+，市场情绪回暖。'
    },
    {
        'month': '2020-02', 'btc_open': 9350, 'btc_close': 8600, 'btc_change_pct': -8.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['COVID-19 疫情扩散引发全球担忧', 'BTC 冲击 10500 后回落'],
        'summary': 'BTC 在 9000-10500 区间震荡，月末受疫情影响开始回落。'
    },
    {
        'month': '2020-03', 'btc_open': 8600, 'btc_close': 6400, 'btc_change_pct': -25.6,
        'phase': PHASE_CRASH,
        'events': ['3.12 黑色星期四：BTC 单日暴跌 40%+ 至 3800', 'COVID-19 全球大流行', '全球股市熔断', 'BitMEX 交易所宕机'],
        'summary': '加密货币历史性暴跌日。3月12日 BTC 从 7900 跌至 3800，流动性危机导致连环爆仓。月末反弹至 6400。'
    },
    {
        'month': '2020-04', 'btc_open': 6400, 'btc_close': 8700, 'btc_change_pct': 35.9,
        'phase': PHASE_RECOVERY,
        'events': ['全球央行大规模放水', '美联储无限量化宽松', '半减期预期升温'],
        'summary': '暴跌后 V 型反弹，央行放水 + 减半预期推动 BTC 快速修复至 8700。'
    },
    {
        'month': '2020-05', 'btc_open': 8700, 'btc_close': 9500, 'btc_change_pct': 9.2,
        'phase': PHASE_CONSOLIDATION,
        'events': ['5月11日第三次 BTC 减半（区块奖励从 12.5 降至 6.25 BTC）', '减半后未立即暴涨'],
        'summary': '历史性的第三次减半落地，市场预期兑现后进入震荡，BTC 在 8500-10000 区间运行。'
    },
    {
        'month': '2020-06', 'btc_open': 9500, 'btc_close': 9150, 'btc_change_pct': -3.7,
        'phase': PHASE_CONSOLIDATION,
        'events': ['DeFi Summer 拉开帷幕（Compound 推出流动性挖矿）', 'ETH 生态开始活跃'],
        'summary': 'BTC 横盘震荡，但 DeFi 赛道开始爆发，Compound 的 COMP 代币引发流动性挖矿热潮。'
    },
    {
        'month': '2020-07', 'btc_open': 9150, 'btc_close': 11350, 'btc_change_pct': 24.0,
        'phase': PHASE_BULL,
        'events': ['DeFi TVL 爆发式增长', 'YFI (Yearn Finance) 上线', 'BTC 突破 10000 关键阻力位'],
        'summary': 'BTC 突破长期盘整区间，DeFi 热潮全面爆发。市场信心显著提升。'
    },
    {
        'month': '2020-08', 'btc_open': 11350, 'btc_close': 11650, 'btc_change_pct': 2.6,
        'phase': PHASE_CONSOLIDATION,
        'events': ['SushiSwap 分叉 Uniswap 引发"吸血鬼攻击"', 'DeFi 概念币暴涨暴跌'],
        'summary': 'BTC 在 11000-12500 高位震荡，DeFi 代币投机狂热。'
    },
    {
        'month': '2020-09', 'btc_open': 11650, 'btc_close': 10800, 'btc_change_pct': -7.3,
        'phase': PHASE_CONSOLIDATION,
        'events': ['DeFi 代币大面积回调', '欧洲二次疫情爆发', 'Uniswap 空投 UNI 代币'],
        'summary': 'DeFi 热度降温，市场回调整理。Uniswap 空投 UNI 成为加密史上最著名的空投事件之一。'
    },
    {
        'month': '2020-10', 'btc_open': 10800, 'btc_close': 13800, 'btc_change_pct': 27.8,
        'phase': PHASE_BULL,
        'events': ['PayPal 宣布支持加密货币买卖', 'MicroStrategy 购入 BTC 作为公司储备', '机构入场信号明确'],
        'summary': '机构入场信号引爆市场！PayPal 支持加密支付 + MicroStrategy 大量购入，BTC 强势突破 13000。'
    },
    {
        'month': '2020-11', 'btc_open': 13800, 'btc_close': 19700, 'btc_change_pct': 42.8,
        'phase': PHASE_BULL,
        'events': ['BTC 接近 2017 年历史高点 20000', '灰度基金疯狂增持', 'CME BTC 期货持仓量创新高'],
        'summary': '强力上涨月，BTC 从 13800 直冲 19700，即将突破 2017 年历史高点，机构资金持续涌入。'
    },
    {
        'month': '2020-12', 'btc_open': 19700, 'btc_close': 29000, 'btc_change_pct': 47.2,
        'phase': PHASE_EUPHORIA,
        'events': ['BTC 突破 20000 历史新高', '月底涨至 29000', '机构 FOMO 情绪高涨', 'Ripple 被 SEC 起诉'],
        'summary': '历史性突破！BTC 打破 2017 年高点后一路狂飙至 29000，年底以狂欢收尾。'
    },

    # ==================== 2021 ====================
    {
        'month': '2021-01', 'btc_open': 29000, 'btc_close': 33100, 'btc_change_pct': 14.1,
        'phase': PHASE_BULL,
        'events': ['BTC 一度突破 42000', '灰度持续增持', 'GameStop 事件引发散户运动'],
        'summary': 'BTC 冲至 42000 后大幅回调至 33000，市场高波动。GameStop 事件间接提升了散户对去中心化金融的关注。'
    },
    {
        'month': '2021-02', 'btc_open': 33100, 'btc_close': 45200, 'btc_change_pct': 36.6,
        'phase': PHASE_EUPHORIA,
        'events': ['特斯拉宣布购入 15 亿美元 BTC', 'Coinbase 直接上市消息', 'BTC 市值突破 1 万亿美元'],
        'summary': '特斯拉入场引爆市场！BTC 市值历史首次突破万亿美元，主流认可度大幅提升。'
    },
    {
        'month': '2021-03', 'btc_open': 45200, 'btc_close': 58800, 'btc_change_pct': 30.1,
        'phase': PHASE_EUPHORIA,
        'events': ['NFT 热潮爆发（Beeple 作品拍出 6930 万美元）', 'BTC 逼近 60000', 'BSC 链上 DeFi 兴起'],
        'summary': 'NFT 与 DeFi 双轮驱动，BTC 逼近 60000 美元。Beeple NFT 拍卖创历史纪录。'
    },
    {
        'month': '2021-04', 'btc_open': 58800, 'btc_close': 57700, 'btc_change_pct': -1.9,
        'phase': PHASE_CONSOLIDATION,
        'events': ['Coinbase (COIN) 在纳斯达克上市', 'DOGE 暴涨（马斯克喊单）', 'BTC 创 64800 历史新高后回落', '土耳其央行禁止加密支付'],
        'summary': 'Coinbase 上市里程碑，BTC 创 64800 高点但未能守住。DOGE 成为散户狂欢焦点。'
    },
    {
        'month': '2021-05', 'btc_open': 57700, 'btc_close': 37300, 'btc_change_pct': -35.4,
        'phase': PHASE_CRASH,
        'events': ['5.19 大暴跌：BTC 从 43000 跌至 30000', '中国全面清退加密挖矿', '特斯拉暂停 BTC 支付', 'LUNA/UST 生态开始崛起'],
        'summary': '噩梦月份！中国禁矿 + 特斯拉反转，BTC 单月暴跌超 35%。5.19 当天全网爆仓超 80 亿美元。'
    },
    {
        'month': '2021-06', 'btc_open': 37300, 'btc_close': 35000, 'btc_change_pct': -6.2,
        'phase': PHASE_BEAR,
        'events': ['中国加大清退矿场力度', '萨尔瓦多宣布 BTC 为法定货币', 'BTC 一度跌至 28800'],
        'summary': '市场持续消化中国政策利空，BTC 在 28000-40000 区间震荡。萨尔瓦多的历史性法定货币声明成为亮点。'
    },
    {
        'month': '2021-07', 'btc_open': 35000, 'btc_close': 41500, 'btc_change_pct': 18.6,
        'phase': PHASE_RECOVERY,
        'events': ['The B Word 大会（马斯克、多西、伍德对话BTC）', 'Amazon 招聘加密人才', '空头回补引发反弹'],
        'summary': '月初触底 29000 后强力反弹。马斯克表态仍持有 BTC + Amazon 加密招聘信号带来买盘。'
    },
    {
        'month': '2021-08', 'btc_open': 41500, 'btc_close': 47100, 'btc_change_pct': 13.5,
        'phase': PHASE_BULL,
        'events': ['以太坊 EIP-1559（伦敦升级）上线', 'ETH 引入销毁机制', 'NFT 市场二次爆发（BAYC、CryptoPunks）'],
        'summary': 'ETH 伦敦升级成功，NFT 再度火爆，BTC 稳步上涨至 47000+。'
    },
    {
        'month': '2021-09', 'btc_open': 47100, 'btc_close': 43800, 'btc_change_pct': -7.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['萨尔瓦多正式采用 BTC 为法币', '中国宣布所有加密交易违法', 'Evergrande (恒大) 危机'],
        'summary': '萨尔瓦多 BTC 法币首日上线遇暴跌。中国发出最终禁令。恒大危机影响全球风险偏好。'
    },
    {
        'month': '2021-10', 'btc_open': 43800, 'btc_close': 61300, 'btc_change_pct': 39.9,
        'phase': PHASE_EUPHORIA,
        'events': ['ProShares BTC 期货 ETF (BITO) 获批上市', 'BTC 创新高 66900', 'Uptober 效应'],
        'summary': '美国首个 BTC 期货 ETF 历史性获批！BTC 创 66900 新高，市场再度进入亢奋状态。'
    },
    {
        'month': '2021-11', 'btc_open': 61300, 'btc_close': 57000, 'btc_change_pct': -7.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 创 69000 历史最高价', '加密货币总市值突破 3 万亿美元', 'Metaverse 概念爆发（Facebook 更名 Meta）'],
        'summary': 'BTC 创 69000 天价后开始回落。加密总市值达 3 万亿美元高峰。元宇宙概念带火相关代币。'
    },
    {
        'month': '2021-12', 'btc_open': 57000, 'btc_close': 46300, 'btc_change_pct': -18.8,
        'phase': PHASE_BEAR,
        'events': ['美联储鹰派转向暗示加息', 'Omicron 变种引发恐慌', 'BTC 闪崩至 42000', '杠杆清算加剧下跌'],
        'summary': 'BTC 从 11 月高点持续回落。美联储加息预期 + Omicron 恐慌压制市场，全年以阴影收尾。'
    },

    # ==================== 2022 ====================
    {
        'month': '2022-01', 'btc_open': 46300, 'btc_close': 38500, 'btc_change_pct': -16.8,
        'phase': PHASE_BEAR,
        'events': ['美联储加息预期加强', 'BTC 跌破 40000', '俄乌紧张局势升级', '加密市场 VC 仍然活跃'],
        'summary': '新年即遭重创，美联储鹰派信号 + 地缘紧张双重打压，BTC 跌破 40000 关口。'
    },
    {
        'month': '2022-02', 'btc_open': 38500, 'btc_close': 43200, 'btc_change_pct': 12.2,
        'phase': PHASE_RECOVERY,
        'events': ['俄罗斯入侵乌克兰（2.24）', '乌克兰接受加密货币捐赠', 'BTC 闪跌后反弹'],
        'summary': '俄乌战争爆发，加密市场先跌后涨。BTC 被部分资金视为"避险资产"短暂反弹。'
    },
    {
        'month': '2022-03', 'btc_open': 43200, 'btc_close': 45500, 'btc_change_pct': 5.3,
        'phase': PHASE_RECOVERY,
        'events': ['美联储首次加息 25bp', 'LUNA/UST 生态高速扩张', 'Axie Infinity 被盗 6.2 亿美元'],
        'summary': '美联储正式启动加息周期，但市场已定价。LUNA 生态看似蓬勃发展但风险正在累积。'
    },
    {
        'month': '2022-04', 'btc_open': 45500, 'btc_close': 38000, 'btc_change_pct': -16.5,
        'phase': PHASE_BEAR,
        'events': ['美联储暗示大幅加息', 'BTC 跌破 40000', '科技股全面下跌', 'LUNA/UST 压力初显'],
        'summary': '美联储激进加息预期打压风险资产，BTC 跌回 38000。加密市场与美股高度联动。'
    },
    {
        'month': '2022-05', 'btc_open': 38000, 'btc_close': 31800, 'btc_change_pct': -16.3,
        'phase': PHASE_CRASH,
        'events': ['LUNA/UST 崩盘——稳定币脱锚，400 亿美元灰飞烟灭', 'BTC 跌破 30000', '加密信贷危机开始蔓延', '美联储加息 50bp'],
        'summary': '历史性灾难月！LUNA/UST 死亡螺旋崩盘，加密市场蒸发数千亿美元。这是加密史上最大的系统性崩溃事件之一。'
    },
    {
        'month': '2022-06', 'btc_open': 31800, 'btc_close': 19900, 'btc_change_pct': -37.4,
        'phase': PHASE_CRASH,
        'events': ['Three Arrows Capital (3AC) 破产', 'Celsius 暂停提款', 'BTC 跌破 20000', '美联储加息 75bp'],
        'summary': '加密信贷危机全面爆发！3AC 破产、Celsius 冻结提款，恐慌蔓延。BTC 跌破 20000 心理关口。'
    },
    {
        'month': '2022-07', 'btc_open': 19900, 'btc_close': 23300, 'btc_change_pct': 17.1,
        'phase': PHASE_RECOVERY,
        'events': ['Voyager Digital 破产', '超跌反弹', '以太坊合并预期升温', '美联储再加息 75bp'],
        'summary': '尽管 Voyager 破产，市场在恐慌中出现超跌反弹。ETH 合并预期带动乐观情绪。'
    },
    {
        'month': '2022-08', 'btc_open': 23300, 'btc_close': 20000, 'btc_change_pct': -14.2,
        'phase': PHASE_BEAR,
        'events': ['ETH 合并日期确定', '美联储 Jackson Hole 鹰派讲话', 'BTC 反弹至 25000 后回落'],
        'summary': 'ETH 合并炒作推动短暂反弹，但鲍威尔 Jackson Hole 鹰派讲话打碎牛市幻想。'
    },
    {
        'month': '2022-09', 'btc_open': 20000, 'btc_close': 19400, 'btc_change_pct': -3.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['ETH 合并完成（PoW → PoS）', 'ETH "卖事实"下跌', '美联储加息 75bp', '美元指数创 20 年新高'],
        'summary': '以太坊合并历史性完成，但"卖事实"效应明显。BTC 在 19000-20000 窄幅横盘。'
    },
    {
        'month': '2022-10', 'btc_open': 19400, 'btc_close': 20500, 'btc_change_pct': 5.7,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 在 19000-20000 极窄区间横盘', '隐含波动率降至历史低位', '链上数据显示长期持有者在囤积'],
        'summary': '少见的"安静月"——BTC 波动率降至历史低位。暴风雨前的宁静。'
    },
    {
        'month': '2022-11', 'btc_open': 20500, 'btc_close': 17200, 'btc_change_pct': -16.1,
        'phase': PHASE_CRASH,
        'events': ['FTX 交易所崩盘——史上最大加密暴雷', 'Alameda Research 破产', 'SBF 被捕', 'BTC 跌至 15500', '行业信任危机'],
        'summary': '加密行业最黑暗的章节之一。全球第二大交易所 FTX 在数天内从辉煌走向破产，行业信心降至冰点。'
    },
    {
        'month': '2022-12', 'btc_open': 17200, 'btc_close': 16500, 'btc_change_pct': -4.1,
        'phase': PHASE_BEAR,
        'events': ['FTX 余波持续', '年度最糟糕表现', 'Genesis 暂停提款', '加密行业信心冰点'],
        'summary': 'FTX 余波笼罩市场，BTC 在 16000-17000 低位横盘。2022 年成为加密历史上最惨烈的年份之一。'
    },

    # ==================== 2023 ====================
    {
        'month': '2023-01', 'btc_open': 16500, 'btc_close': 23100, 'btc_change_pct': 40.0,
        'phase': PHASE_RECOVERY,
        'events': ['新年反弹行情启动', '空头挤压', '通胀数据降温', '加密市场自 FTX 底部修复'],
        'summary': '意外的强力开年！BTC 单月暴涨 40%，从 FTX 崩盘的废墟中重新站起。空头被大幅挤压。'
    },
    {
        'month': '2023-02', 'btc_open': 23100, 'btc_close': 23200, 'btc_change_pct': 0.4,
        'phase': PHASE_CONSOLIDATION,
        'events': ['SEC 加强监管行动', 'Kraken 被罚', 'BTC 冲击 25000 后回落', '美联储加息 25bp'],
        'summary': '1 月暴涨后进入消化期，BTC 在 22000-25000 窄幅震荡。SEC 监管阴云笼罩。'
    },
    {
        'month': '2023-03', 'btc_open': 23200, 'btc_close': 28500, 'btc_change_pct': 22.8,
        'phase': PHASE_BULL,
        'events': ['硅谷银行 (SVB) 破产', 'Signature Bank 关闭', 'USDC 短暂脱锚', 'BTC 被视为"反银行"资产大涨'],
        'summary': '美国银行业危机爆发！SVB 破产后 BTC 成为"去银行化"叙事受益者，反而大涨至 28500。'
    },
    {
        'month': '2023-04', 'btc_open': 28500, 'btc_close': 29200, 'btc_change_pct': 2.5,
        'phase': PHASE_CONSOLIDATION,
        'events': ['ETH 上海升级（开放质押提取）', 'BTC 逼近 30000', '监管担忧持续', 'Meme 币回潮（PEPE）'],
        'summary': 'ETH 上海升级顺利完成，质押提取未引发抛压。BTC 在 28000-30000 横盘，PEPE 热潮一时。'
    },
    {
        'month': '2023-05', 'btc_open': 29200, 'btc_close': 27200, 'btc_change_pct': -6.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['美国债务上限危机', 'BRC-20（BTC 链上代币）热潮', 'BTC 网络拥堵，手续费飙升'],
        'summary': 'BRC-20 Ordinals 铭文热潮导致 BTC 链上拥堵。宏观面受美国债务上限僵局影响。'
    },
    {
        'month': '2023-06', 'btc_open': 27200, 'btc_close': 30500, 'btc_change_pct': 12.1,
        'phase': PHASE_BULL,
        'events': ['贝莱德 (BlackRock) 申请 BTC 现货 ETF', '富达、景顺等巨头跟进', 'SEC 起诉 Binance 和 Coinbase'],
        'summary': '改变游戏规则的消息！贝莱德申请 BTC 现货 ETF，尽管 SEC 同时起诉两大交易所，但 ETF 利好压过一切。'
    },
    {
        'month': '2023-07', 'btc_open': 30500, 'btc_close': 29200, 'btc_change_pct': -4.3,
        'phase': PHASE_CONSOLIDATION,
        'events': ['Ripple vs SEC 部分胜诉', 'BTC 冲击 31800 后回落', '美联储加息 25bp（最后一次？）'],
        'summary': 'Ripple 案部分胜诉利好山寨币。BTC 在 ETF 预期中高位震荡，市场等待更多确定性。'
    },
    {
        'month': '2023-08', 'btc_open': 29200, 'btc_close': 26000, 'btc_change_pct': -11.0,
        'phase': PHASE_BEAR,
        'events': ['SpaceX 清仓 BTC', 'BTC 急跌至 25000', 'Grayscale 赢得 ETF 法律战', '但市场"卖事实"'],
        'summary': 'SpaceX 出售 BTC + 宏观收紧预期打压市场。Grayscale 虽赢法律战，但短期卖事实。'
    },
    {
        'month': '2023-09', 'btc_open': 26000, 'btc_close': 27000, 'btc_change_pct': 3.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 在 25000-27000 窄幅波动', '美联储暂停加息', '市场等待 ETF 审批结果'],
        'summary': '市场在"等待模式"中运行。美联储暂停加息带来一丝喘息，但方向不明。'
    },
    {
        'month': '2023-10', 'btc_open': 27000, 'btc_close': 34500, 'btc_change_pct': 27.8,
        'phase': PHASE_BULL,
        'events': ['ETF 审批乐观预期升温', '贝莱德 ETF 在 DTCC 上列出', '中东冲突未对加密市场造成持续冲击'],
        'summary': '强力 Uptober！ETF 审批预期 + 技术面突破共振，BTC 从 27000 飙升至 34500。'
    },
    {
        'month': '2023-11', 'btc_open': 34500, 'btc_close': 37700, 'btc_change_pct': 9.3,
        'phase': PHASE_BULL,
        'events': ['Binance 与 DOJ 和解，CZ 辞职认罚', 'ETF 倒计时', 'BTC 涨至 38000'],
        'summary': 'CZ 辞职虽是大事件但市场视为"利空出尽"。ETF 倒计时推动 BTC 持续上涨。'
    },
    {
        'month': '2023-12', 'btc_open': 37700, 'btc_close': 42200, 'btc_change_pct': 11.9,
        'phase': PHASE_BULL,
        'events': ['BTC 突破 44000', '机构入场明显加速', '铭文热潮卷土重来', 'ETF 审批进入最终阶段'],
        'summary': '强势收官年！BTC 从年初 16500 涨至 42000+，全年涨幅超 155%。ETF 获批只差临门一脚。'
    },

    # ==================== 2024 ====================
    {
        'month': '2024-01', 'btc_open': 42200, 'btc_close': 42600, 'btc_change_pct': 0.9,
        'phase': PHASE_CONSOLIDATION,
        'events': ['1月10日 BTC 现货 ETF 正式获批（11 只同时通过）', '灰度 GBTC 大量赎回', '"卖事实"回调至 38500 后反弹'],
        'summary': '历史性时刻！SEC 批准 11 只 BTC 现货 ETF。但市场"卖事实"先跌后涨，月末回到 42000。灰度赎回压力巨大。'
    },
    {
        'month': '2024-02', 'btc_open': 42600, 'btc_close': 61200, 'btc_change_pct': 43.7,
        'phase': PHASE_EUPHORIA,
        'events': ['BTC ETF 日净流入屡创新高', '灰度赎回压力消退', 'BTC 突破 50000、55000、60000', 'MicroStrategy 继续增持'],
        'summary': 'ETF 资金疯狂涌入！BTC 单月暴涨 43%，从 42000 火箭式拉升至 61000。ETF 效应远超预期。'
    },
    {
        'month': '2024-03', 'btc_open': 61200, 'btc_close': 71300, 'btc_change_pct': 16.5,
        'phase': PHASE_EUPHORIA,
        'events': ['BTC 创 73800 历史新高', 'ETF 累计净流入超 120 亿美元', 'ETH ETF 申请开始提交', '减半倒计时'],
        'summary': 'BTC 创下 73800 历史新高！ETF 资金持续强劲流入。减半前的亢奋情绪达到顶峰。'
    },
    {
        'month': '2024-04', 'btc_open': 71300, 'btc_close': 60600, 'btc_change_pct': -15.0,
        'phase': PHASE_CONSOLIDATION,
        'events': ['4月20日第四次 BTC 减半', '中东紧张局势（伊朗-以色列）', 'ETF 流入放缓', 'BTC 回调至 57000'],
        'summary': '减半落地后"卖事实"回调。中东地缘紧张加剧抛压，BTC 从 73000 高位回落至 60000 附近。'
    },
    {
        'month': '2024-05', 'btc_open': 60600, 'btc_close': 67500, 'btc_change_pct': 11.4,
        'phase': PHASE_BULL,
        'events': ['ETH 现货 ETF 意外获批', '市场情绪回暖', 'BTC ETF 资金流入恢复', 'Meme 币热潮（Solana 链）'],
        'summary': 'ETH 现货 ETF 意外获批成为最大利好，带动整个市场反弹。Solana 上的 Meme 币狂热。'
    },
    {
        'month': '2024-06', 'btc_open': 67500, 'btc_close': 62700, 'btc_change_pct': -7.1,
        'phase': PHASE_CONSOLIDATION,
        'events': ['德国政府抛售没收的 BTC（约 5 万枚）', 'Mt.Gox 赔付计划即将启动', '抛压预期笼罩市场'],
        'summary': '德国政府抛售 BTC + Mt.Gox 赔付即将到来的双重抛压预期，BTC 承压回落。'
    },
    {
        'month': '2024-07', 'btc_open': 62700, 'btc_close': 64600, 'btc_change_pct': 3.0,
        'phase': PHASE_RECOVERY,
        'events': ['德国政府抛售完毕', 'Mt.Gox 开始分批赔付', 'BTC 一度跌至 53000 后反弹', '特朗普在比特币大会发言'],
        'summary': 'BTC 在 53000 探底后反弹。德国抛售完毕 + 特朗普公开表态支持 BTC 带来买盘。'
    },
    {
        'month': '2024-08', 'btc_open': 64600, 'btc_close': 58900, 'btc_change_pct': -8.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['日元套利交易平仓引发全球大跌', 'BTC 闪跌至 49000', '美联储降息预期升温', 'ETH ETF 开始交易'],
        'summary': '8月初日本央行意外收紧引发全球套利交易平仓，BTC 闪崩至 49000。但降息预期带来支撑。'
    },
    {
        'month': '2024-09', 'btc_open': 58900, 'btc_close': 63400, 'btc_change_pct': 7.6,
        'phase': PHASE_RECOVERY,
        'events': ['美联储降息 50bp（首次降息）', 'BTC 反应偏正面', '全球风险偏好回升'],
        'summary': '美联储启动降息周期（50bp 大幅起步），BTC 受益于宽松预期企稳回升。'
    },
    {
        'month': '2024-10', 'btc_open': 63400, 'btc_close': 70300, 'btc_change_pct': 10.9,
        'phase': PHASE_BULL,
        'events': ['美国大选行情启动', '特朗普民调领先', '"特朗普交易"概念', 'BTC 逼近历史高点'],
        'summary': 'Uptober 再次应验！特朗普选情看好 + 加密友好政策预期推动 BTC 逼近历史高点。'
    },
    {
        'month': '2024-11', 'btc_open': 70300, 'btc_close': 96500, 'btc_change_pct': 37.3,
        'phase': PHASE_EUPHORIA,
        'events': ['特朗普赢得美国大选', 'BTC 突破 73000 / 80000 / 90000 / 逼近 100000', 'MicroStrategy 疯狂增持', '全球加密监管预期放松'],
        'summary': '特朗普胜选引爆加密货币！BTC 一路飞涨从 70000 至 96000，逼近 10 万美元大关。'
    },
    {
        'month': '2024-12', 'btc_open': 96500, 'btc_close': 93500, 'btc_change_pct': -3.1,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 突破 100000 美元大关', '最高触及 108000', '美联储降息但暗示放缓', '年末高位震荡获利了结'],
        'summary': 'BTC 历史性突破 10 万美元，最高 108000！但美联储暗示明年放缓降息，市场获利回吐。年末在 93000 附近收尾。'
    },

    # ==================== 2025 ====================
    {
        'month': '2025-01', 'btc_open': 93500, 'btc_close': 102400, 'btc_change_pct': 9.5,
        'phase': PHASE_BULL,
        'events': ['特朗普正式就任第47任总统', '签署加密友好行政令', '成立加密货币工作组',
                   'BTC 创 109000 新高', 'MicroStrategy 纳入纳斯达克100'],
        'summary': '特朗普就职后立即释放加密友好政策，BTC 创 109000 新高。美国从"打压"转向"拥抱"加密资产。'
    },
    {
        'month': '2025-02', 'btc_open': 102400, 'btc_close': 84300, 'btc_change_pct': -17.7,
        'phase': PHASE_BEAR,
        'events': ['特朗普关税政策引发全球市场动荡', 'Bybit 遭 14 亿美元黑客攻击（史上最大加密盗窃案）',
                   'BTC 从 10 万跌至 8 万区间', '美股科技股回调'],
        'summary': '特朗普关税战升级叠加 Bybit 史上最大黑客事件，BTC 从 10 万上方大幅回调至 8.4 万。市场恐惧情绪上升。'
    },
    {
        'month': '2025-03', 'btc_open': 84300, 'btc_close': 82500, 'btc_change_pct': -2.1,
        'phase': PHASE_CONSOLIDATION,
        'events': ['特朗普宣布建立"战略比特币储备"', '但仅使用没收资产、未用财政资金购买', '市场反应不及预期',
                   '关税不确定性持续', 'ETF 资金流入放缓'],
        'summary': '特朗普签署战略 BTC 储备行政令，但细节令市场失望（仅用没收资产）。BTC 在 80000-88000 区间震荡。'
    },
    {
        'month': '2025-04', 'btc_open': 82500, 'btc_close': 94200, 'btc_change_pct': 14.2,
        'phase': PHASE_BULL,
        'events': ['BTC 触及 74500 低点后强力反弹', '关税政策出现缓和信号', '美联储降息预期重燃',
                   'ETF 资金重新流入', 'BTC 重回 90000 上方'],
        'summary': 'BTC 在 4 月初触及 74500 年内低点后迎来强力反弹，月底重回 94000。关税缓和 + 降息预期双重提振。'
    },
    {
        'month': '2025-05', 'btc_open': 94200, 'btc_close': 103000, 'btc_change_pct': 9.3,
        'phase': PHASE_BULL,
        'events': ['BTC 重回 10 万美元上方', '中美贸易谈判出现积极信号', 'ETF 单月净流入创新高',
                   '机构持续增持', '链上活跃度回升'],
        'summary': 'BTC 稳步收复失地重回 10 万上方。中美贸易缓和 + ETF 资金强劲流入推动牛市回归。'
    },
    {
        'month': '2025-06', 'btc_open': 103000, 'btc_close': 107500, 'btc_change_pct': 4.4,
        'phase': PHASE_BULL,
        'events': ['BTC 创 111800 新历史高点', '稳定币市值创新高', 'DeFi TVL 复苏',
                   '主权基金入场传闻', '月末回调至 107000 附近'],
        'summary': 'BTC 创下 111800 历史新高！稳定币市值突破新高，DeFi 生态全面复苏。'
    },
    {
        'month': '2025-07', 'btc_open': 107500, 'btc_close': 103800, 'btc_change_pct': -3.4,
        'phase': PHASE_CONSOLIDATION,
        'events': ['Mt.Gox 最后一批赔付', '获利回吐压力', 'ETH ETF Staking 提案受关注',
                   'BTC 在 100000-110000 高位震荡'],
        'summary': 'BTC 在 10 万上方高位震荡整理。Mt.Gox 最后赔付 + 获利盘构成短期阻力。'
    },
    {
        'month': '2025-08', 'btc_open': 103800, 'btc_close': 97000, 'btc_change_pct': -6.5,
        'phase': PHASE_CONSOLIDATION,
        'events': ['夏季交易量低迷', '美联储暂停降息观望', '宏观数据喜忧参半', 'BTC 跌破 10 万'],
        'summary': '夏季流动性低迷，BTC 小幅回落至 10 万以下。市场等待美联储 9 月决议。'
    },
    {
        'month': '2025-09', 'btc_open': 97000, 'btc_close': 105000, 'btc_change_pct': 8.2,
        'phase': PHASE_BULL,
        'events': ['美联储降息 25bp', 'BTC 重回 10 万上方', '机构 Q4 布局启动', 'Solana ETF 申请受理'],
        'summary': '美联储如期降息，BTC 反弹重回 10 万上方。机构 Q4 布局 + Solana ETF 预期提振情绪。'
    },
    {
        'month': '2025-10', 'btc_open': 105000, 'btc_close': 108000, 'btc_change_pct': 2.9,
        'phase': PHASE_BULL,
        'events': ['加密总市值突破 4 万亿美元', 'BTC 接近历史高点', '链上鲸鱼持续增持',
                   '特朗普政府推动国会立法'],
        'summary': 'BTC 稳步推进至 108000 附近。加密总市值突破 4 万亿美元里程碑。'
    },
    {
        'month': '2025-11', 'btc_open': 108000, 'btc_close': 98500, 'btc_change_pct': -8.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['BTC 冲击 110000 失败后回调', '获利盘大量出货', '美国监管立法进展缓慢',
                   '市场出现山寨币分化'],
        'summary': '冲高未果后出现回调，获利盘涌出。市场在年底前进入调整期。'
    },
    {
        'month': '2025-12', 'btc_open': 98500, 'btc_close': 94800, 'btc_change_pct': -3.8,
        'phase': PHASE_CONSOLIDATION,
        'events': ['年末获利了结', '美联储 12 月会议偏鹰', 'BTC 在 92000-100000 震荡',
                   '2025 全年涨幅约 +12%'],
        'summary': 'BTC 年末在 95000 附近收尾。2025 全年表现平淡，从 93500 到 94800 仅微涨约 1.4%（经历了大幅波动）。'
    },

    # ==================== 2026 ====================
    {
        'month': '2026-01', 'btc_open': 94800, 'btc_close': 102000, 'btc_change_pct': 7.6,
        'phase': PHASE_RECOVERY,
        'events': ['新年资金入场', '特朗普政府第二年加密政策落地', 'BTC ETF 累计持有超 130 万枚 BTC',
                   '市场情绪回暖', 'Solana ETF 审批进展'],
        'summary': '2026 年开年 BTC 从 95000 反弹至 102000。ETF 持仓量持续创新高，政策面乐观。'
    },
    {
        'month': '2026-02', 'btc_open': 102000, 'btc_close': 84000, 'btc_change_pct': -17.6,
        'phase': PHASE_BEAR,
        'events': ['BTC 从 10 万上方回落至 84000', '宏观不确定性增加', '获利盘离场'],
        'summary': 'BTC 从 102000 回调至 84000 附近。市场进入调整阶段。'
    },
]


def get_btc_price_series():
    """
    返回 BTC 价格时间序列，用于资金曲线对比。
    每个月生成两个点：月初(open) 和月末(close)，以便前端线性插值。
    返回格式: [{'date': 'YYYY-MM-DD', 'price': float}, ...]
    """
    import calendar
    series = []
    for d in MONTHLY_DATA:
        year = int(d['month'][:4])
        month = int(d['month'][5:7])
        # 月初
        series.append({'date': f"{d['month']}-01", 'price': d['btc_open']})
        # 月末
        last_day = calendar.monthrange(year, month)[1]
        series.append({'date': f"{d['month']}-{last_day:02d}", 'price': d['btc_close']})
    return series


def get_yearly_summary():
    """返回按年汇总的市场数据。"""
    yearly = {}
    for d in MONTHLY_DATA:
        year = d['month'][:4]
        if year not in yearly:
            yearly[year] = {
                'year': year,
                'months': [],
                'btc_open': d['btc_open'],
                'btc_close': d['btc_close'],
                'phases': {},
                'key_events': [],
            }
        yearly[year]['months'].append(d)
        yearly[year]['btc_close'] = d['btc_close']
        p = d['phase']
        yearly[year]['phases'][p] = yearly[year]['phases'].get(p, 0) + 1

    result = []
    for year, data in sorted(yearly.items()):
        btc_return = round((data['btc_close'] - data['btc_open']) / data['btc_open'] * 100, 1)
        dominant_phase = max(data['phases'], key=data['phases'].get)
        result.append({
            'year': year,
            'btc_open': data['btc_open'],
            'btc_close': data['btc_close'],
            'btc_return_pct': btc_return,
            'month_count': len(data['months']),
            'dominant_phase': dominant_phase,
            'phases': data['phases'],
        })

    return result
