"""Bedsheet POS v3.3 Modern Unified Design System & QSS Theme Engine.

Provides unified styling, color tokens, typography, card surfaces, table layouts,
and semantic badges matching the Command-Center Dashboard standard.
Guarantees 100% Light Theme enforcement overriding any Windows OS Dark Mode conflicts.
"""
from __future__ import annotations

from typing import Any

try:
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication
except ImportError:
    QColor = Any  # type: ignore
    QPalette = Any  # type: ignore
    QApplication = Any  # type: ignore

# =============================================================================
# Color Palette & Semantic Tokens (100% High-Contrast Light Theme)
# =============================================================================
BG_CANVAS = "#f8fafc"         # Slate-50 canvas
BG_SURFACE = "#ffffff"        # Pure white card surface
BG_MUTED = "#f1f5f9"          # Slate-100 container / header background
BG_SUBTLE = "#f8fafc"         # Subtle alternating row tint

BORDER_COLOR = "#e2e8f0"      # Slate-200 clean 1px borders
BORDER_FOCUS = "#6366f1"      # Indigo-500 glow on active input

TEXT_MAIN = "#0f172a"         # Slate-900 primary high-contrast text
TEXT_SECONDARY = "#334155"    # Slate-700 readable secondary text
TEXT_MUTED = "#64748b"        # Slate-500 subtitles and timestamps

PRIMARY = "#4f46e5"           # Indigo-600 retail action accent
PRIMARY_HOVER = "#4338ca"     # Indigo-700 button hover
PRIMARY_LIGHT = "#eef2ff"     # Indigo-50 active selection tint

SUCCESS = "#16a34a"           # Green-600 (Paid, Stock In, Checkout Complete)
SUCCESS_HOVER = "#15803d"     # Green-700
SUCCESS_LIGHT = "#ecfdf5"     # Green-50 background tint
SUCCESS_TEXT = "#065f46"      # Green-800 badge text

WARNING = "#f59e0b"           # Amber-500 (Udhar, Khata, Pending)
WARNING_LIGHT = "#fffbeb"     # Amber-50 background tint
WARNING_TEXT = "#92400e"      # Amber-800 badge text

DANGER = "#ef4444"            # Rose-500 (Void, Overdue, Low Stock, Delete)
DANGER_LIGHT = "#fef2f2"      # Rose-50 background tint
DANGER_TEXT = "#991b1b"       # Rose-800 badge text

INFO = "#0284c7"              # Sky-600 (Info, Processing)
INFO_LIGHT = "#f0f9ff"        # Sky-50 background tint
INFO_TEXT = "#075985"         # Sky-800 badge text


# =============================================================================
# 100% Light Theme Enforcement (Overriding Windows Dark Mode)
# =============================================================================
def apply_forced_light_theme(app: Any) -> None:
    """Enforce complete Light Mode on QApplication overriding any Windows Dark Mode."""
    if app is None:
        return

    try:
        if hasattr(app, "setStyle"):
            app.setStyle("Fusion")
    except Exception:
        pass

    try:
        pal = QPalette()
        # Explicitly configure all color groups to prevent OS Dark Mode bleed
        groups = []
        if hasattr(QPalette, "ColorGroup"):
            for grp_name in ("Active", "Inactive", "Disabled"):
                if hasattr(QPalette.ColorGroup, grp_name):
                    groups.append(getattr(QPalette.ColorGroup, grp_name))
        if not groups:
            groups = [None]

        for grp in groups:
            def _set(role_name: str, color_hex: str) -> None:
                if hasattr(QPalette, "ColorRole") and hasattr(QPalette.ColorRole, role_name):
                    role = getattr(QPalette.ColorRole, role_name)
                    c = QColor(color_hex) if callable(QColor) else color_hex
                    if grp is not None:
                        pal.setColor(grp, role, c)
                    else:
                        pal.setColor(role, c)

            _set("Window", "#f8fafc")
            _set("WindowText", "#0f172a")
            _set("Base", "#ffffff")
            _set("AlternateBase", "#f8fafc")
            _set("ToolTipBase", "#ffffff")
            _set("ToolTipText", "#0f172a")
            _set("Text", "#0f172a")
            _set("Button", "#f1f5f9")
            _set("ButtonText", "#0f172a")
            _set("BrightText", "#ffffff")
            _set("Link", "#4f46e5")
            _set("Highlight", "#4f46e5")
            _set("HighlightedText", "#ffffff")

        if hasattr(app, "setPalette"):
            app.setPalette(pal)
    except Exception:
        pass


# =============================================================================
# Reusable QSS Generators & Styles
# =============================================================================
def card_style(
    bg: str = BG_SURFACE,
    border: str = BORDER_COLOR,
    radius: int = 10,
    padding: int = 12,
) -> str:
    """Generate modern elevated card container QSS."""
    return f"""
        background-color: {bg};
        color: {TEXT_MAIN};
        border: 1px solid {border};
        border-radius: {radius}px;
        padding: {padding}px;
    """


def primary_button_style() -> str:
    return f"""
        QPushButton {{
            background-color: {PRIMARY};
            color: #ffffff !important;
            border: 1px solid {PRIMARY_HOVER};
            border-radius: 6px;
            padding: 7px 16px;
            font-weight: 600;
            font-size: 13px;
        }}
        QPushButton:hover {{
            background-color: {PRIMARY_HOVER};
            color: #ffffff !important;
        }}
        QPushButton:pressed {{
            background-color: #3730a3;
            color: #ffffff !important;
        }}
        QPushButton:disabled {{
            background-color: #cbd5e1;
            color: #94a3b8 !important;
            border-color: #cbd5e1;
        }}
    """


def secondary_button_style() -> str:
    return f"""
        QPushButton {{
            background-color: #f1f5f9;
            color: {TEXT_MAIN} !important;
            border: 1px solid #cbd5e1;
            border-radius: 6px;
            padding: 7px 14px;
            font-weight: 500;
            font-size: 13px;
        }}
        QPushButton:hover {{
            background-color: #e2e8f0;
            color: {TEXT_MAIN} !important;
            border-color: #94a3b8;
        }}
        QPushButton:pressed {{
            background-color: #cbd5e1;
            color: {TEXT_MAIN} !important;
        }}
        QPushButton:disabled {{
            background-color: #f8fafc;
            color: #94a3b8 !important;
            border-color: #e2e8f0;
        }}
    """


def danger_button_style() -> str:
    return f"""
        QPushButton {{
            background-color: #ffffff;
            color: {DANGER} !important;
            border: 1px solid #fecaca;
            border-radius: 6px;
            padding: 7px 14px;
            font-weight: 600;
            font-size: 13px;
        }}
        QPushButton:hover {{
            background-color: {DANGER_LIGHT};
            color: {DANGER_TEXT} !important;
            border-color: {DANGER};
        }}
        QPushButton:pressed {{
            background-color: #fee2e2;
            color: {DANGER_TEXT} !important;
        }}
        QPushButton:disabled {{
            color: #94a3b8 !important;
            border-color: #e2e8f0;
        }}
    """


def success_button_style() -> str:
    return f"""
        QPushButton {{
            background-color: {SUCCESS};
            color: #ffffff !important;
            border: 1px solid {SUCCESS_HOVER};
            border-radius: 6px;
            padding: 7px 16px;
            font-weight: 600;
            font-size: 13px;
        }}
        QPushButton:hover {{
            background-color: {SUCCESS_HOVER};
            color: #ffffff !important;
        }}
        QPushButton:pressed {{
            background-color: #047857;
            color: #ffffff !important;
        }}
    """


def input_style() -> str:
    return f"""
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTextEdit, QPlainTextEdit {{
            background-color: #ffffff;
            color: {TEXT_MAIN};
            border: 1px solid {BORDER_COLOR};
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 13px;
            selection-background-color: {PRIMARY};
            selection-color: #ffffff;
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{
            border: 1.5px solid {BORDER_FOCUS};
            background-color: #ffffff;
            color: {TEXT_MAIN};
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
            background-color: #f8fafc;
            color: #94a3b8;
            border-color: #e2e8f0;
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 22px;
            border-left: 1px solid {BORDER_COLOR};
        }}
    """


def table_style() -> str:
    return f"""
        QTableWidget, QTableView {{
            background-color: #ffffff;
            alternate-background-color: #f8fafc;
            color: {TEXT_MAIN};
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
            gridline-color: #f1f5f9;
            selection-background-color: {PRIMARY_LIGHT};
            selection-color: {TEXT_MAIN};
            font-size: 13px;
        }}
        QTableWidget::item, QTableView::item {{
            padding: 7px 10px;
            border-bottom: 1px solid #f1f5f9;
            color: {TEXT_MAIN};
        }}
        QTableWidget::item:selected, QTableView::item:selected {{
            background-color: {PRIMARY_LIGHT};
            color: {PRIMARY};
            font-weight: 600;
        }}
        QHeaderView::section {{
            background-color: #f8fafc;
            color: {TEXT_MUTED};
            font-weight: 600;
            font-size: 12px;
            padding: 8px 10px;
            border: none;
            border-bottom: 1px solid {BORDER_COLOR};
            text-transform: uppercase;
        }}
    """


def badge_html(
    text: str,
    level: str = "info",
    *,
    custom_bg: str = "",
    custom_fg: str = "",
) -> str:
    """Generate high-contrast semantic HTML badge string for tables or cards."""
    colors = {
        "success": (SUCCESS_LIGHT, SUCCESS_TEXT, SUCCESS),
        "warning": (WARNING_LIGHT, WARNING_TEXT, WARNING),
        "danger": (DANGER_LIGHT, DANGER_TEXT, DANGER),
        "info": (INFO_LIGHT, INFO_TEXT, INFO),
        "neutral": ("#f1f5f9", "#475569", "#cbd5e1"),
    }
    bg, fg, border = colors.get(level.lower(), colors["neutral"])
    if custom_bg:
        bg = custom_bg
    if custom_fg:
        fg = custom_fg

    return (
        f'<span style="background-color: {bg}; color: {fg}; '
        f'border: 1px solid {border}; border-radius: 12px; '
        f'padding: 3px 8px; font-weight: 600; font-size: 11px; white-space: nowrap;">'
        f'{text}</span>'
    )


def build_application_stylesheet() -> str:
    """Master application stylesheet applied globally to enforce clean Light Theme on all widgets."""
    return f"""
        QMainWindow, QDialog {{
            background-color: {BG_CANVAS};
            color: {TEXT_MAIN};
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
        }}
        QWidget {{
            color: {TEXT_MAIN};
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
        }}
        QLabel {{
            color: {TEXT_MAIN};
            background-color: transparent;
        }}
        QFrame {{
            color: {TEXT_MAIN};
        }}
        QCheckBox {{
            color: {TEXT_MAIN};
            spacing: 8px;
            font-size: 13px;
            font-weight: 500;
            background-color: transparent;
        }}
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
            background-color: #ffffff;
            border: 1px solid #cbd5e1;
            border-radius: 4px;
        }}
        QCheckBox::indicator:hover {{
            border-color: {PRIMARY};
            background-color: {PRIMARY_LIGHT};
        }}
        QCheckBox::indicator:checked {{
            background-color: {PRIMARY};
            border-color: {PRIMARY};
        }}
        QCheckBox::indicator:disabled {{
            background-color: #f1f5f9;
            border-color: #e2e8f0;
        }}
        QRadioButton {{
            color: {TEXT_MAIN};
            spacing: 8px;
            font-size: 13px;
            font-weight: 500;
            background-color: transparent;
        }}
        QRadioButton::indicator {{
            width: 16px;
            height: 16px;
            background-color: #ffffff;
            border: 1px solid #cbd5e1;
            border-radius: 8px;
        }}
        QRadioButton::indicator:hover {{
            border-color: {PRIMARY};
            background-color: {PRIMARY_LIGHT};
        }}
        QRadioButton::indicator:checked {{
            background-color: {PRIMARY};
            border-color: {PRIMARY};
        }}
        QScrollArea, QAbstractScrollArea {{
            background-color: #ffffff;
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
        }}
        QScrollArea > QWidget, QWidget#qt_scrollarea_viewport {{
            background-color: #ffffff;
            color: {TEXT_MAIN};
        }}
        QScrollArea > QWidget > QWidget {{
            background-color: #ffffff;
            color: {TEXT_MAIN};
        }}
        QSplitter::handle {{
            background-color: {BORDER_COLOR};
        }}
        QSplitter::handle:hover {{
            background-color: #cbd5e1;
        }}
        QPushButton {{
            background-color: #f1f5f9;
            color: {TEXT_MAIN} !important;
            border: 1px solid #cbd5e1;
            border-radius: 6px;
            padding: 6px 14px;
            font-size: 13px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background-color: #e2e8f0;
            color: {TEXT_MAIN} !important;
            border-color: #94a3b8;
        }}
        QPushButton:pressed {{
            background-color: #cbd5e1;
            color: {TEXT_MAIN} !important;
        }}
        QPushButton:disabled {{
            background-color: #f8fafc;
            color: #94a3b8 !important;
            border-color: #e2e8f0;
        }}
        QGroupBox {{
            background-color: {BG_SURFACE};
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
            margin-top: 22px;
            font-weight: 600;
            font-size: 13px;
            color: {TEXT_MAIN};
            padding-top: 14px;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 12px;
            padding: 0 6px;
            background-color: {BG_SURFACE};
            color: {TEXT_MAIN};
        }}
        QToolBar {{
            background-color: #ffffff;
            border-bottom: 1px solid {BORDER_COLOR};
            padding: 4px 8px;
            spacing: 6px;
            color: {TEXT_MAIN};
        }}
        QStatusBar {{
            background-color: #ffffff;
            border-top: 1px solid {BORDER_COLOR};
            color: {TEXT_MUTED};
            font-size: 12px;
        }}
        QScrollBar:vertical {{
            border: none;
            background: #f1f5f9;
            width: 8px;
            margin: 0;
            border-radius: 4px;
        }}
        QScrollBar::handle:vertical {{
            background: #cbd5e1;
            min-height: 24px;
            border-radius: 4px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: #94a3b8;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar:horizontal {{
            border: none;
            background: #f1f5f9;
            height: 8px;
            margin: 0;
            border-radius: 4px;
        }}
        QScrollBar::handle:horizontal {{
            background: #cbd5e1;
            min-width: 24px;
            border-radius: 4px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: #94a3b8;
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QTabWidget::pane {{
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
            background-color: #ffffff;
            top: -1px;
        }}
        QTabBar::tab {{
            background-color: #f8fafc;
            color: {TEXT_MUTED};
            border: 1px solid {BORDER_COLOR};
            border-bottom: none;
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
            padding: 8px 16px;
            font-weight: 500;
            font-size: 13px;
            margin-right: 2px;
        }}
        QTabBar::tab:selected {{
            background-color: #ffffff;
            color: {PRIMARY};
            font-weight: 600;
            border-top: 2px solid {PRIMARY};
        }}
        QTabBar::tab:hover:!selected {{
            background-color: #f1f5f9;
            color: {TEXT_MAIN};
        }}
        QTreeWidget, QTreeView {{
            background-color: #ffffff;
            color: {TEXT_MAIN};
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
            padding: 4px;
            font-size: 13px;
        }}
        QTreeWidget::item, QTreeView::item {{
            padding: 5px 8px;
            border-radius: 4px;
            color: {TEXT_MAIN};
        }}
        QTreeWidget::item:selected, QTreeView::item:selected {{
            background-color: {PRIMARY_LIGHT};
            color: {PRIMARY};
            font-weight: 600;
        }}
        QTreeWidget::item:hover:!selected, QTreeView::item:hover:!selected {{
            background-color: #f8fafc;
        }}
        QListWidget, QListView {{
            background-color: #ffffff;
            color: {TEXT_MAIN};
            border: 1px solid {BORDER_COLOR};
            border-radius: 8px;
            padding: 4px;
            font-size: 13px;
        }}
        QListWidget::item, QListView::item {{
            color: {TEXT_MAIN};
            padding: 6px 10px;
            border-radius: 4px;
        }}
        QListWidget::item:selected, QListView::item:selected {{
            background-color: {PRIMARY_LIGHT};
            color: {PRIMARY};
            font-weight: 600;
        }}
        QListWidget::item:hover:!selected, QListView::item:hover:!selected {{
            background-color: #f8fafc;
        }}
        {input_style()}
        {table_style()}
    """
