"""支持 ``python -m fixture_switch`` 直接进入命令行。"""
from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
