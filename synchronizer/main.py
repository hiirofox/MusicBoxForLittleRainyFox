"""图形界面入口。

    python main.py                 # 打开界面
    python main.py 工程.svproj      # 打开界面并载入工程
"""

from __future__ import annotations

import sys

from scorevid.gui import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
