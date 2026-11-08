"""程序入口。"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from PySide6.QtWidgets import QApplication

from .config import APP_TITLE, APP_VERSION, app_data_dir
from .ui.main_window import MainWindow
from .automation.security import RedactingFilter


def setup_logging() -> None:
    log_file = app_data_dir() / "logs" / "app.log"
    handler = RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def main() -> int:
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")

    window = MainWindow()
    window.show()
    if "--api" in sys.argv:
        window._toggle_api()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
