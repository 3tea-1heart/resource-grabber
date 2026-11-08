"""界面主题：深色 / 浅色 QSS。"""

from __future__ import annotations
import os
from pathlib import Path
from PySide6.QtGui import QFontDatabase

from PySide6.QtWidgets import QApplication

DARK = {
    "bg": "#14161a",
    "panel": "#1c1f26",
    "input": "#23272f",
    "border": "#303540",
    "text": "#d8dce3",
    "muted": "#8b94a3",
    "accent": "#3b82f6",
    "button": "#242832",
    "button_hover": "#2d3442",
    "button_press": "#1d222b",
    "header": "#1a1d24",
    "alt": "#1f232b",
    "sel": "#2b3a55",
    "scroll": "#3a4150",
    "placeholder": "#2a2f3a",
}

LIGHT = {
    "bg": "#f2f4f7",
    "panel": "#ffffff",
    "input": "#ffffff",
    "border": "#d8dde5",
    "text": "#1f2329",
    "muted": "#6b7280",
    "accent": "#2563eb",
    "button": "#f5f7fa",
    "button_hover": "#e9eef7",
    "button_press": "#dde5f2",
    "header": "#f7f8fa",
    "alt": "#fafbfc",
    "sel": "#dbe8ff",
    "scroll": "#c3cad6",
    "placeholder": "#eef1f5",
}


def _palette(mode: str) -> dict:
    return LIGHT if mode == "light" else DARK


def stylesheet(mode: str = "dark") -> str:
    c = _palette(mode)
    return f"""
    QWidget {{
        background-color: {c['bg']};
        color: {c['text']};
        font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
        font-size: 13px;
    }}
    QMainWindow, QDialog {{ background-color: {c['bg']}; }}
    QLabel {{ background: transparent; }}
    QLabel#hintLabel {{ color: {c['muted']}; font-size: 12px; }}
    QGroupBox {{
        background-color: {c['panel']};
        border: 1px solid {c['border']};
        border-radius: 8px;
        margin-top: 12px;
        padding: 14px 10px 10px 10px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 12px;
        padding: 2px 6px;
        color: {c['muted']};
        background-color: {c['panel']};
    }}
    QPushButton {{
        background-color: {c['button']};
        border: 1px solid {c['border']};
        border-radius: 6px;
        padding: 6px 12px;
    }}
    QPushButton:hover {{ background-color: {c['button_hover']}; border-color: {c['accent']}; }}
    QPushButton:pressed {{ background-color: {c['button_press']}; }}
    QPushButton:checked {{ background-color: {c['accent']}; color: #ffffff; border-color: {c['accent']}; }}
    QPushButton:disabled {{ color: {c['muted']}; background-color: {c['panel']}; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {c['input']};
        border: 1px solid {c['border']};
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {c['accent']};
        selection-color: #ffffff;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border-color: {c['accent']};
    }}
    QComboBox::drop-down {{ border: none; width: 18px; }}
    QComboBox QAbstractItemView {{
        background-color: {c['input']};
        border: 1px solid {c['border']};
        selection-background-color: {c['accent']};
        selection-color: #ffffff;
    }}
    QCheckBox {{ background: transparent; spacing: 6px; }}
    QTabWidget::pane {{
        border: 1px solid {c['border']};
        border-radius: 8px;
        background-color: {c['panel']};
        top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {c['muted']};
        padding: 7px 16px;
        border: none;
    }}
    QTabBar::tab:selected {{ color: {c['text']}; border-bottom: 2px solid {c['accent']}; }}
    QTabBar::tab:hover {{ color: {c['text']}; }}
    QTableWidget, QListWidget {{
        background-color: {c['panel']};
        alternate-background-color: {c['alt']};
        border: 1px solid {c['border']};
        border-radius: 8px;
        gridline-color: {c['border']};
        selection-background-color: {c['sel']};
        selection-color: {c['text']};
    }}
    QTableWidget::item {{ padding: 4px; }}
    QHeaderView::section {{
        background-color: {c['header']};
        color: {c['muted']};
        border: none;
        border-bottom: 1px solid {c['border']};
        padding: 6px 8px;
    }}
    QTableCornerButton::section {{ background-color: {c['header']}; border: none; }}
    QProgressBar {{
        background-color: {c['input']};
        border: 1px solid {c['border']};
        border-radius: 5px;
        text-align: center;
        min-height: 16px;
    }}
    QProgressBar::chunk {{ background-color: {c['accent']}; border-radius: 4px; }}
    QScrollArea {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{
        background: {c['scroll']};
        border-radius: 5px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{ background: {c['accent']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
    QScrollBar::handle:horizontal {{
        background: {c['scroll']};
        border-radius: 5px;
        min-width: 24px;
    }}
    QScrollBar::handle:horizontal:hover {{ background: {c['accent']}; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
    QSplitter::handle {{ background: transparent; }}
    QSplitter::handle:hover {{ background: {c['border']}; }}
    QStatusBar {{ color: {c['muted']}; }}
    QStatusBar::item {{ border: none; }}
    QToolTip {{
        background-color: {c['panel']};
        color: {c['text']};
        border: 1px solid {c['border']};
        padding: 4px;
    }}
    """


def apply_theme(app: QApplication | None, mode: str = "dark") -> None:
    if app is None:
        return
    if not app.property("rg_fonts_ready"):
        if "Microsoft YaHei UI" not in QFontDatabase.families():
            font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
            if font.exists():
                QFontDatabase.addApplicationFont(str(font))
        app.setProperty("rg_fonts_ready", True)
    app.setStyleSheet(stylesheet(mode))


def placeholder_colors(mode: str) -> tuple[str, str]:
    c = _palette(mode)
    return c["placeholder"], c["muted"]
