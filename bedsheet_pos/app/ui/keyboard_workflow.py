"""PySide6 Auto-Select Numeric Filters, Table Cell Delegate, and Focus Wiring (KB-01..KB-08)."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QStyledItemDelegate, QTableWidget, QWidget

from app.domain.pos_workflow import CartFocusStateMachine, WorkflowStage


class AutoSelectEventFilter(QObject):
    """Selects full text inside numeric QLineEdits on focus for one-keystroke overwrite."""

    def __init__(self, *, enabled_fn: Callable[[], bool] | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled_fn = enabled_fn or (lambda: True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, QLineEdit) and self.enabled_fn():
            if event.type() in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonRelease):
                QTimer.singleShot(0, watched.selectAll)
        return super().eventFilter(watched, event)


class AutoSelectDelegate(QStyledItemDelegate):
    """Table editor delegate calling selectAll() upon cell editor activation."""

    def __init__(self, *, enabled_fn: Callable[[], bool] | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled_fn = enabled_fn or (lambda: True)

    def setEditorData(self, editor: QWidget, index) -> None:  # type: ignore[override]
        super().setEditorData(editor, index)
        if isinstance(editor, QLineEdit) and self.enabled_fn():
            QTimer.singleShot(0, editor.selectAll)


class CartFocusController(QObject):
    """Connects CartFocusStateMachine stages cleanly to POS widgets and configurable user shortcuts."""

    COL_QTY = 3
    COL_PRICE = 4
    COL_DISC = 5

    def __init__(
        self,
        *,
        host_widget: QWidget,
        search_input: QLineEdit,
        cart_table: QTableWidget,
        order_discount_input: QLineEdit,
        state_machine: CartFocusStateMachine,
        on_open_checkout: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or host_widget)
        self.host_widget = host_widget
        self.search_input = search_input
        self.cart_table = cart_table
        self.order_discount_input = order_discount_input
        self.sm = state_machine
        self.on_open_checkout = on_open_checkout
        self._shortcuts: list[QShortcut] = []

    def bind_shortcuts(self, shortcut_actions: dict[str, Callable[[], None]]) -> None:
        """Register or refresh user-scoped shortcuts cleanly without duplicate Qt hooks."""
        for sc in self._shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._shortcuts.clear()

        for key_seq, callback in shortcut_actions.items():
            if not key_seq:
                continue
            sc = QShortcut(QKeySequence(key_seq), self.host_widget)
            sc.activated.connect(callback)
            self._shortcuts.append(sc)

    def apply_stage_focus(self, stage: WorkflowStage) -> None:
        if stage == WorkflowStage.IDLE_SEARCH:
            self.search_input.setFocus()
            self.search_input.selectAll()
            return

        if stage in (WorkflowStage.QTY, WorkflowStage.UNIT_PRICE, WorkflowStage.LINE_DISC):
            row = self.sm.active_line_index
            if row is None or row < 0 or row >= self.cart_table.rowCount():
                row = max(0, self.cart_table.rowCount() - 1)
            if self.cart_table.rowCount() == 0:
                self.sm.focus_search()
                self.search_input.setFocus()
                return
            col = (
                self.COL_QTY
                if stage == WorkflowStage.QTY
                else self.COL_PRICE
                if stage == WorkflowStage.UNIT_PRICE
                else self.COL_DISC
            )
            self.cart_table.setCurrentCell(row, col)
            item = self.cart_table.item(row, col)
            if item is not None:
                QTimer.singleShot(0, lambda it=item: self.cart_table.editItem(it))
            return

        if stage == WorkflowStage.ORDER_DISCOUNT:
            self.order_discount_input.setFocus()
            QTimer.singleShot(0, self.order_discount_input.selectAll)
            return

        if stage == WorkflowStage.CHECKOUT_DIALOG:
            self.on_open_checkout()
