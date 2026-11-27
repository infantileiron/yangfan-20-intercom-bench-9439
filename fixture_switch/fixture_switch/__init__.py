"""换夹具评估工具（fixture_switch）。

仅依赖 Python 标准库的独立子项目，实现新旧夹具同批接头对比、
按实物隔离的三组评估、共同误报上限下的换夹具判定，以及
不可覆盖的签发与配对审计。
"""
from __future__ import annotations

__version__ = "1.0.0"
