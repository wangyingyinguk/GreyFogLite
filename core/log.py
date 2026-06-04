"""灰雾日志配置 — 统一的日志基础设施

使用方式（在任何模块中）：
    import logging
    log = logging.getLogger(__name__)
    log.info('...')

或者直接导入：
    from core.log import get_logger
    log = get_logger('cache')
"""

import logging
import sys

# 全局日志格式
_FORMAT = '  [%(name)s] %(message)s'
_DEBUG_FORMAT = '  [%(name)s] %(levelname)s %(message)s'

_configured = False


def setup(level=logging.INFO, debug=False):
    """初始化灰雾日志系统。在 app 启动时调用一次。"""
    global _configured
    if _configured:
        return

    root = logging.getLogger('greyfog')
    root.setLevel(level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(level)
    fmt = _DEBUG_FORMAT if debug else _FORMAT
    handler.setFormatter(logging.Formatter(fmt))

    root.addHandler(handler)

    # 阻止日志向上传播到 root logger（避免重复输出）
    root.propagate = False

    _configured = True


def get_logger(name):
    """获取灰雾命名空间下的 logger。

    get_logger('cache')  →  logging.getLogger('greyfog.cache')
    get_logger('core.cache')  →  logging.getLogger('greyfog.core.cache')
    """
    if name.startswith('greyfog.'):
        return logging.getLogger(name)
    return logging.getLogger(f'greyfog.{name}')
