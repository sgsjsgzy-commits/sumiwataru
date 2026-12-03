from __future__ import annotations

import sys

from sumiwataru.gui import ensure_qt_dll_path


def main() -> int:
    ensure_qt_dll_path()
    from sumiwataru.gui.app import run_gui

    return run_gui(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
