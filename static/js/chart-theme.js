/**
 * 灰雾 · 图表主题工具
 *
 * 从 CSS 变量读取颜色，为 ECharts 提供统一的主题配置。
 * 所有图表页面共享，主题切换时自动刷新。
 */

var GreyfogChart = (function() {
    'use strict';

    // ---- 从 CSS 变量读取值 ----
    function cssVar(name) {
        return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    }

    // ---- 生成当前主题的图表配色 ----
    function getTheme() {
        var isDark = (document.documentElement.getAttribute('data-theme') || 'light') === 'dark';
        return {
            isDark: isDark,

            // 调色板
            palette: [
                cssVar('--chart-1'), cssVar('--chart-2'), cssVar('--chart-3'),
                cssVar('--chart-4'), cssVar('--chart-5'), cssVar('--chart-6')
            ],

            // 语义色
            up:       cssVar('--chart-up'),
            down:     cssVar('--chart-down'),
            profit:   cssVar('--profit'),
            loss:     cssVar('--loss'),
            warning:  cssVar('--warning'),
            accent:   cssVar('--accent'),
            line:     cssVar('--chart-line'),

            // 图表基础
            textColor:     cssVar('--chart-text'),
            axisColor:     cssVar('--chart-axis'),
            gridColor:     cssVar('--chart-grid'),
            tooltipBg:     cssVar('--chart-tooltip-bg'),
            tooltipBorder: cssVar('--chart-tooltip-border'),
            bgColor:       'transparent',

            // 背景/表面
            cardBg:    cssVar('--bg-card'),
            surfaceBg: cssVar('--bg-surface'),
            border:    cssVar('--border'),

            // 策略类型色
            typeMeanReversion:  cssVar('--type-mean-reversion'),
            typeTrendFollowing: cssVar('--type-trend-following'),
            typeHybrid:         cssVar('--type-hybrid'),

            // 等宽字体
            fontMono: cssVar('--font-mono') || "'JetBrains Mono', 'SF Mono', 'Menlo', monospace"
        };
    }

    // ---- 常用 ECharts 配置片段 ----

    // tooltip 通用样式
    function tooltipStyle(t) {
        t = t || getTheme();
        return {
            backgroundColor: t.tooltipBg,
            borderColor: t.tooltipBorder,
            borderWidth: 1,
            textStyle: { color: t.isDark ? '#d1d5db' : '#1a1a2e', fontSize: 12 }
        };
    }

    // axis 通用样式
    function axisStyle(t) {
        t = t || getTheme();
        return {
            axisLine:  { lineStyle: { color: t.gridColor } },
            axisTick:  { lineStyle: { color: t.gridColor } },
            axisLabel: { color: t.axisColor, fontSize: 11 },
            splitLine: { lineStyle: { color: t.gridColor, type: 'dashed' } }
        };
    }

    // 涨跌配色（K 线 / 柱状图）
    function upDownColors(t) {
        t = t || getTheme();
        return { up: t.up, down: t.down };
    }

    // 为 value 返回涨跌色
    function valueColor(val, t) {
        t = t || getTheme();
        if (val > 0) return t.up;
        if (val < 0) return t.down;
        return t.textColor;
    }

    // 策略类型 → 颜色
    function strategyTypeColor(type, t) {
        t = t || getTheme();
        var map = {
            'mean_reversion':  t.typeMeanReversion,
            'trend_following': t.typeTrendFollowing,
            'hybrid':          t.typeHybrid
        };
        return map[type] || t.accent;
    }

    // 生成 alpha 变体：hex → rgba
    function alpha(hex, a) {
        if (!hex || hex.charAt(0) !== '#') return hex;
        var r = parseInt(hex.slice(1,3), 16);
        var g = parseInt(hex.slice(3,5), 16);
        var b = parseInt(hex.slice(5,7), 16);
        return 'rgba(' + r + ',' + g + ',' + b + ',' + a + ')';
    }

    // ---- 主题切换回调管理 ----
    var _callbacks = [];

    function onThemeChange(callback) {
        _callbacks.push(callback);
    }

    // 监听 base.html 发出的 themeChanged 事件
    window.addEventListener('themeChanged', function() {
        var t = getTheme();
        for (var i = 0; i < _callbacks.length; i++) {
            try { _callbacks[i](t); } catch(e) { console.warn('[chart-theme] callback error:', e); }
        }
    });

    // ---- Public API ----
    return {
        getTheme:          getTheme,
        tooltipStyle:      tooltipStyle,
        axisStyle:         axisStyle,
        upDownColors:      upDownColors,
        valueColor:        valueColor,
        strategyTypeColor: strategyTypeColor,
        alpha:             alpha,
        onThemeChange:     onThemeChange,
        cssVar:            cssVar
    };
})();
