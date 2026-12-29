"""改版哨兵 ECO Sentinel：需求变更的约束锁定与增量复验 Agent。"""

__version__ = "0.5.0"  # 唯一版本号：回执里的引擎版本、pyproject、git 标签都取它

import sys as _sys

for _s in (_sys.stdout, _sys.stderr):  # Windows 管道默认 GBK，打印 ✓、−、¥ 会直接崩
    if hasattr(_s, "reconfigure") and not _s.isatty():
        _s.reconfigure(encoding="utf-8")

from .engine import Sentinel  # noqa: E402
from .model import ChangeOrder, Design  # noqa: E402
from .receipt import Receipt  # noqa: E402

__all__ = ["Sentinel", "Design", "ChangeOrder", "Receipt"]
