import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')

TRADE_LISTS_DIR = os.path.join(DATA_DIR, 'trade_lists')
REPORTS_DIR = os.path.join(DATA_DIR, 'reports')
REBALANCED_DIR = os.path.join(DATA_DIR, 'rebalanced')
REGRESSION_ABCD_DIR = os.path.join(DATA_DIR, 'regression_abcd')

STRATEGIES_FILE = os.path.join(DATA_DIR, 'strategies.json')
GROUPS_FILE = os.path.join(DATA_DIR, 'groups.json')
SETTINGS_FILE = os.path.join(DATA_DIR, 'settings.json')
FORMULAS_FILE = os.path.join(DATA_DIR, 'formulas.json')

# 确保目录存在
for d in [DATA_DIR, TRADE_LISTS_DIR, REPORTS_DIR, REBALANCED_DIR, REGRESSION_ABCD_DIR]:
    os.makedirs(d, exist_ok=True)
