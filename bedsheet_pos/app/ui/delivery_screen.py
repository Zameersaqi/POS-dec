"""SCR-22: Parcel Delivery, Rider Dispatch & COD Reconciliation Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import format_money_pkr
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class DeliveryScreen(QWidget):
    """SCR-22: Track dispatches (DEL-1001+), mark delivered/failed, and reconcile COD cash."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._rows: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        disp_btn = QPushButton("Mark Dispatched")
        disp_btn.clicked.connect(lambda: self._on_status("DISPATCHED"))
        deliv_btn = QPushButton("Mark Delivered")
        deliv_btn.clicked.connect(lambda: self._on_status("DELIVERED"))
        cod_btn = QPushButton("Reconcile COD Cash")
        cod_btn.clicked.connect(self._on_reconcile_cod)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(disp_btn)
        top.addWidget(deliv_btn)
        top.addWidget(cod_btn)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Delivery No", "Invoice", "Recipient", "Courier", "COD Amount", "COD Settled?", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._rows = self.os.list_deliveries(self.actor_ctx)
        self.table.setRowCount(len(self._rows))
        for idx, d in enumerate(self._rows):
            self.table.setItem(idx, 0, QTableWidgetItem(str(d["delivery_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(d["invoice_no"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(d["recipient_name"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(d["courier"])))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(d["cod_amount_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem("YES" if int(d["cod_reconciled"]) == 1 else "NO"))
            self.table.setItem(idx, 6, QTableWidgetItem(str(d["status"])))

    def _on_status(self, st: str) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._rows)):
            return
        try:
            self.os.update_delivery_status(self.actor_ctx, int(self._rows[row]["id"]), status=st)
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Dispatch Update Failed")

    def _on_reconcile_cod(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._rows)):
            return
        try:
            self.os.reconcile_cod_delivery(self.actor_ctx, int(self._rows[row]["id"]))
            self.reload()
            QMessageBox.information(self, "COD Reconciled", "COD cash recorded into active drawer shift.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="COD Reconciliation Failed")
