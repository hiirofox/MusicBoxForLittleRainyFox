"""python -m scorevid

    python -m scorevid                    打开图形界面
    python -m scorevid 工程.svproj         打开界面并载入工程
    python -m scorevid check|beats|render|preview ...   命令行
"""

from __future__ import annotations

import sys

COMMANDS = {"check", "beats", "render", "preview"}


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] in COMMANDS:
        from .cli import main as cli_main

        return cli_main(argv)
    if argv and argv[0] == "gui":
        argv = argv[1:]
    from .gui import main as gui_main

    return gui_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
