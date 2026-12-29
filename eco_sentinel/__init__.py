"""改版哨兵 ECO Sentinel：需求变更的约束锁定与增量复验 Agent。"""

__version__ = "0.5.0"  # 唯一版本号：回执里的引擎版本、pyproject、git 标签都取它

from .engine import Sentinel  # noqa: E402
from .model import ChangeOrder, Design  # noqa: E402
from .receipt import Receipt  # noqa: E402

__all__ = ["Sentinel", "Design", "ChangeOrder", "Receipt"]
