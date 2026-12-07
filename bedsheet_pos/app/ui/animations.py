"""Bedsheet POS v3.3 Purposeful PySide6 Animation Engine.

Provides high-speed, non-blocking screen fade transitions, floating toast notifications,
and animated feedback designed specifically for retail POS throughput.
Strict Guarantee: Keystrokes, barcode scans, and navigation shortcuts are NEVER blocked.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

try:
    from PySide6.QtCore import (
        QEasingCurve,
        QParallelAnimationGroup,
        QPoint,
        QPropertyAnimation,
        Qt,
        QTimer,
    )
    from PySide6.QtWidgets import (
        QFrame,
        QGraphicsOpacityEffect,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )
except ImportError:  # Headless test stub fallback
    QEasingCurve = Any  # type: ignore
    QParallelAnimationGroup = Any  # type: ignore
    QPoint = Any  # type: ignore
    QPropertyAnimation = Any  # type: ignore
    Qt = Any  # type: ignore
    QTimer = Any  # type: ignore
    QFrame = Any  # type: ignore
    QGraphicsOpacityEffect = Any  # type: ignore
    QHBoxLayout = Any  # type: ignore
    QLabel = Any  # type: ignore
    QPushButton = Any  # type: ignore
    QStackedWidget = Any  # type: ignore
    QVBoxLayout = Any  # type: ignore
    QWidget = Any  # type: ignore


class AnimatedStackedWidget(QStackedWidget):
    """QStackedWidget replacement with ultra-fast 150ms cross-fade transition.

    Guarantees zero keyboard latency: if user presses navigation or scans a barcode
    during a transition, the animation instantly terminates and switches to the target.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fade_duration_ms = 150
        self._anim: QPropertyAnimation | None = None
        self._effect: QGraphicsOpacityEffect | None = None
        self._is_animating = False

    def slide_or_fade_to_index(self, target_index: int) -> None:
        """Switch to target_index with smooth fade-in."""
        if target_index < 0 or target_index >= self.count():
            return
        if target_index == self.currentIndex():
            return

        # If already animating, cancel immediately to prevent cashier lag
        self._cancel_active_animation()

        target_widget = self.widget(target_index)
        if target_widget is None:
            self.setCurrentIndex(target_index)
            return

        try:
            self._effect = QGraphicsOpacityEffect(target_widget)
            target_widget.setGraphicsEffect(self._effect)
            self._anim = QPropertyAnimation(self._effect, b"opacity", self)
            self._anim.setDuration(self._fade_duration_ms)
            self._anim.setStartValue(0.15)
            self._anim.setEndValue(1.0)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

            def _on_finished() -> None:
                self._is_animating = False
                if target_widget and hasattr(target_widget, "setGraphicsEffect"):
                    target_widget.setGraphicsEffect(None)
                self._effect = None
                self._anim = None

            self._anim.finished.connect(_on_finished)
            self._is_animating = True
            self.setCurrentIndex(target_index)
            self._anim.start()
        except Exception:
            # Safe instant fallback if graphic effects fail
            self.setCurrentIndex(target_index)

    def _cancel_active_animation(self) -> None:
        """Immediately fast-forward active transition so cashiers never wait."""
        if self._anim is not None:
            try:
                self._anim.stop()
            except Exception:
                pass
            self._anim = None
        curr = self.currentWidget()
        if curr is not None and hasattr(curr, "setGraphicsEffect"):
            try:
                curr.setGraphicsEffect(None)
            except Exception:
                pass
        self._effect = None
        self._is_animating = False


class ToastNotification(QFrame):
    """Non-blocking floating toast notification for POS feedback (Saved, Cart, Warnings)."""

    def __init__(
        self,
        parent: QWidget,
        message: str,
        level: str = "info",
        duration_ms: int = 2500,
    ) -> None:
        super().__init__(parent)
        self.duration_ms = duration_ms

        level_styles = {
            "success": ("#10b981", "#ecfdf5", "#065f46", "✓"),
            "warning": ("#f59e0b", "#fffbeb", "#92400e", "⚠"),
            "danger": ("#ef4444", "#fef2f2", "#991b1b", "✕"),
            "error": ("#ef4444", "#fef2f2", "#991b1b", "✕"),
            "info": ("#4f46e5", "#eef2ff", "#3730a3", "ℹ"),
        }
        border_col, bg_col, text_col, icon_char = level_styles.get(
            level.lower(), level_styles["info"]
        )

        self.setStyleSheet(
            f"""
            QFrame {{
                background-color: {bg_col};
                border: 1.5px solid {border_col};
                border-radius: 8px;
            }}
            QLabel {{
                color: {text_col};
                font-size: 13px;
                font-weight: 600;
                background: transparent;
                border: none;
            }}
            QPushButton {{
                background: transparent;
                border: none;
                color: {text_col};
                font-weight: bold;
                font-size: 14px;
            }}
            QPushButton:hover {{
                color: #000000;
            }}
            """
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 10, 8)
        layout.setSpacing(8)

        icon_lbl = QLabel(icon_char)
        icon_lbl.setStyleSheet(f"font-size: 15px; font-weight: bold; color: {border_col};")
        layout.addWidget(icon_lbl)

        msg_lbl = QLabel(message)
        layout.addWidget(msg_lbl, 1)

        close_btn = QPushButton("×")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor if hasattr(Qt, "CursorShape") else None)
        close_btn.clicked.connect(self.close_and_cleanup)
        layout.addWidget(close_btn)

        self.adjustSize()
        self._reposition()

        # Timer to auto-dismiss
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.setInterval(self.duration_ms)
        self._dismiss_timer.timeout.connect(self.fade_out)
        self._dismiss_timer.start()

        self._fade_anim: QPropertyAnimation | None = None
        self._opacity_eff: QGraphicsOpacityEffect | None = None
        self.fade_in()

    def _reposition(self) -> None:
        """Position toast in bottom-right corner of parent window."""
        parent_widget = self.parentWidget()
        if parent_widget is not None:
            margin = 20
            p_geom = parent_widget.rect()
            x = p_geom.width() - self.width() - margin
            y = p_geom.height() - self.height() - margin
            self.move(max(margin, x), max(margin, y))

    def fade_in(self) -> None:
        try:
            self._opacity_eff = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self._opacity_eff)
            self._fade_anim = QPropertyAnimation(self._opacity_eff, b"opacity", self)
            self._fade_anim.setDuration(160)
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
            self.show()
            self.raise_()
        except Exception:
            self.show()

    def fade_out(self) -> None:
        try:
            if self._opacity_eff is None:
                self._opacity_eff = QGraphicsOpacityEffect(self)
                self.setGraphicsEffect(self._opacity_eff)
            self._fade_anim = QPropertyAnimation(self._opacity_eff, b"opacity", self)
            self._fade_anim.setDuration(200)
            self._fade_anim.setStartValue(1.0)
            self._fade_anim.setEndValue(0.0)
            self._fade_anim.finished.connect(self.close_and_cleanup)
            self._fade_anim.start()
        except Exception:
            self.close_and_cleanup()

    def close_and_cleanup(self) -> None:
        if self._dismiss_timer.isActive():
            self._dismiss_timer.stop()
        self.close()
        self.deleteLater()


def show_toast(
    parent: QWidget | None,
    message: str,
    level: str = "info",
    duration_ms: int = 2500,
) -> None:
    """Convenience helper to display a smooth non-blocking toast over any window."""
    if parent is None:
        return
    # Find top-level window for the parent if possible
    top = parent.window() if hasattr(parent, "window") else parent
    try:
        toast = ToastNotification(top, message, level=level, duration_ms=duration_ms)
        toast.show()
    except Exception:
        pass
