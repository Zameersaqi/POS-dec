"""SCR-22: Parcel Delivery, Rider Dispatch & COD Reconciliation Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class CreateDeliveryDialog(QDialog):
    """Create dispatch parcel record against a posted invoice."""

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
        self.created_delivery_no: str = ""
        self._sales = [
            s
            for s in self.os.sales_service.list_sales(self.actor_ctx, query="", limit=200)
            if str(s.get("status")) == "POSTED"
        ]
        self.setWindowTitle("Create Parcel Dispatch / Delivery")
        self.setMinimumWidth(480)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.sale_combo = QComboBox()
        for s in self._sales:
            cust = s.get("customer_name") or "Walk-In"
            self.sale_combo.addItem(f"{s['invoice_no']} — {cust}", s)
        self.sale_combo.currentIndexChanged.connect(self._on_sale_changed)
        form.addRow("Posted Invoice *:", self.sale_combo)

        self.recip_edit = QLineEdit()
        self.phone_edit = QLineEdit()
        self.addr_edit = QLineEdit()
        self.courier_edit = QLineEdit(str(self.settings_service.get("deliv.default_courier") or ""))
        self.track_edit = QLineEdit()
        self.cod_edit = QLineEdit("0")

        form.addRow("Recipient Name *:", self.recip_edit)
        form.addRow("Recipient Phone *:", self.phone_edit)
        form.addRow("Delivery Address *:", self.addr_edit)
        form.addRow("Courier / Rider:", self.courier_edit)
        form.addRow("Tracking Ref:", self.track_edit)
        form.addRow("COD Amount (PKR):", self.cod_edit)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Create Dispatch")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        lay.addLayout(btns)

        self._on_sale_changed()

    def _on_sale_changed(self) -> None:
        s = self.sale_combo.currentData()
        if not isinstance(s, dict):
            return
        self.recip_edit.setText(str(s.get("customer_name") or ""))
        try:
            cid = s.get("customer_id")
            if cid:
                c = self.os.get_customer(self.actor_ctx, int(cid))
                self.phone_edit.setText(str(c.get("phone") or ""))
                addr_parts = [p for p in (c.get("address"), c.get("city")) if p]
                self.addr_edit.setText(", ".join(addr_parts))
        except Exception:  # noqa: BLE001
            pass

    def _on_save(self) -> None:
        s = self.sale_combo.currentData()
        if not isinstance(s, dict):
            QMessageBox.warning(self, "Invoice Required", "Select a posted invoice before creating a dispatch.")
            return
        try:
            _, dno = self.os.create_delivery(
                self.actor_ctx,
                sale_id=int(s["id"]),
                recipient_name=self.recip_edit.text().strip(),
                recipient_phone=self.phone_edit.text().strip(),
                address=self.addr_edit.text().strip(),
                courier=self.courier_edit.text().strip(),
                tracking_ref=self.track_edit.text().strip(),
                cod_amount_paisa=pkr_to_paisa(self.cod_edit.text().strip() or "0"),
            )
            self.created_delivery_no = dno
            self.accept()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Dispatch Failed")


class DeliveryScreen(QWidget):
    """SCR-22: Track dispatches (DEL-1001+), mark statuses, inspect events, and reconcile COD cash."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.print_manager = print_manager
        self._rows: list[dict[str, Any]] = []
        self._filtered_rows: list[dict[str, Any]] = []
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

        filt = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search Delivery No, Invoice, Recipient, or Courier...")
        self.search_edit.textChanged.connect(self._render_table)
        filt.addWidget(self.search_edit, 2)

        filt.addWidget(QLabel("Status:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["ALL", "PENDING", "DISPATCHED", "DELIVERED", "FAILED", "RETURNED"])
        self.status_combo.currentIndexChanged.connect(self._render_table)
        filt.addWidget(self.status_combo)

        self.unsettled_chk = QCheckBox("Unsettled COD Only")
        self.unsettled_chk.toggled.connect(self._render_table)
        filt.addWidget(self.unsettled_chk)

        new_btn = QPushButton("+ New Dispatch")
        new_btn.clicked.connect(self._on_create)
        filt.addWidget(new_btn)

        ref_btn = QPushButton("Refresh")
        ref_btn.clicked.connect(self.reload)
        filt.addWidget(ref_btn)
        root.addLayout(filt)

        act = QHBoxLayout()
        disp_btn = QPushButton("Mark Dispatched")
        disp_btn.clicked.connect(lambda: self._on_status("DISPATCHED"))
        deliv_btn = QPushButton("Mark Delivered")
        deliv_btn.clicked.connect(lambda: self._on_status("DELIVERED"))
        fail_btn = QPushButton("Mark Failed")
        fail_btn.clicked.connect(lambda: self._on_status("FAILED", ask_note=True))
        ret_btn = QPushButton("Mark Returned")
        ret_btn.clicked.connect(lambda: self._on_status("RETURNED", ask_note=True))
        cod_btn = QPushButton("Reconcile COD Cash")
        cod_btn.clicked.connect(self._on_reconcile_cod)
        act.addWidget(disp_btn)
        act.addWidget(deliv_btn)
        act.addWidget(fail_btn)
        act.addWidget(ret_btn)
        act.addWidget(cod_btn)
        if self.print_manager is not None:
            slip_btn = QPushButton("Print / Preview COD Slip")
            slip_btn.clicked.connect(self._on_print_slip)
            act.addWidget(slip_btn)
        act.addStretch(1)
        root.addLayout(act)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "Delivery No",
            "Invoice",
            "Recipient",
            "Phone",
            "Courier",
            "Tracking Ref",
            "COD Amount",
            "COD Settled?",
            "Status",
        ])
        hdr = self.table.horizontalHeader()
        for col in (0, 1, 3, 4, 5, 6, 7, 8):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._load_events)
        splitter.addWidget(self.table)

        ev_box = QGroupBox("Parcel Address & Event Timeline")
        el = QVBoxLayout(ev_box)
        self.addr_lbl = QLabel("Select a parcel above to inspect delivery address and dispatch events.")
        self.addr_lbl.setWordWrap(True)
        self.addr_lbl.setStyleSheet("font-weight: 600;")
        el.addWidget(self.addr_lbl)

        self.events_table = QTableWidget(0, 3)
        self.events_table.setHorizontalHeaderLabels(["Timestamp", "Event Type", "Note"])
        eh = self.events_table.horizontalHeader()
        eh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        eh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        eh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        el.addWidget(self.events_table)
        splitter.addWidget(ev_box)
        splitter.setSizes([380, 230])
        root.addWidget(splitter, 1)

    def refresh(self) -> None:
        self.reload()

    def reload(self) -> None:
        try:
            self._rows = self.os.list_deliveries(self.actor_ctx)
            self._render_table()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Deliveries Failed")

    def _render_table(self) -> None:
        q_txt = self.search_edit.text().strip().lower()
        st = self.status_combo.currentText()
        only_unsettled = self.unsettled_chk.isChecked()
        self._filtered_rows = []
        for d in self._rows:
            if st != "ALL" and str(d["status"]).upper() != st:
                continue
            if only_unsettled and (int(d["cod_amount_paisa"]) <= 0 or int(d["cod_reconciled"]) == 1):
                continue
            if q_txt and not any(
                q_txt in str(d.get(k) or "").lower()
                for k in ("delivery_no", "invoice_no", "recipient_name", "courier", "tracking_ref")
            ):
                continue
            self._filtered_rows.append(d)

        self.table.setRowCount(len(self._filtered_rows))
        for idx, d in enumerate(self._filtered_rows):
            self.table.setItem(idx, 0, QTableWidgetItem(str(d["delivery_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(d["invoice_no"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(d["recipient_name"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(d.get("recipient_phone") or "")))
            self.table.setItem(idx, 4, QTableWidgetItem(str(d["courier"])))
            self.table.setItem(idx, 5, QTableWidgetItem(str(d.get("tracking_ref") or "")))
            self.table.setItem(idx, 6, QTableWidgetItem(self._fmt(int(d["cod_amount_paisa"]))))
            self.table.setItem(idx, 7, QTableWidgetItem("YES" if int(d["cod_reconciled"]) == 1 else "NO"))
            self.table.setItem(idx, 8, QTableWidgetItem(str(d["status"])))

        if self._filtered_rows:
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
            self._load_events()
        else:
            self.events_table.setRowCount(0)
            self.addr_lbl.setText("No matching delivery records found.")

    def _current_delivery(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_rows):
            return self._filtered_rows[row]
        return None

    def _load_events(self) -> None:
        d = self._current_delivery()
        if d is None:
            self.events_table.setRowCount(0)
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_delivery(conn, int(d["id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Timeline")
            return
        if full is None:
            return
        self.addr_lbl.setText(
            f"{full['delivery_no']} | Invoice: {full['invoice_no']} | Recipient: {full['recipient_name']} ({full.get('recipient_phone') or '-'}) | "
            f"Address: {full['address']}"
        )
        events = full.get("events") or []
        self.events_table.setRowCount(len(events))
        for idx, ev in enumerate(events):
            self.events_table.setItem(idx, 0, QTableWidgetItem(str(ev["created_at"])[:19]))
            self.events_table.setItem(idx, 1, QTableWidgetItem(str(ev["event_type"])))
            self.events_table.setItem(idx, 2, QTableWidgetItem(str(ev.get("note") or "")))

    def _on_create(self) -> None:
        try:
            dlg = CreateDeliveryDialog(
                order_service=self.os,
                settings_service=self.settings_service,
                actor_ctx=self.actor_ctx,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.reload()
                QMessageBox.information(self, "Dispatch Created", f"Delivery {dlg.created_delivery_no} created.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Dispatch Failed")

    def _on_status(self, st: str, *, ask_note: bool = False) -> None:
        d = self._current_delivery()
        if d is None:
            return
        note = ""
        if ask_note:
            note, ok = QInputDialog.getText(self, f"Mark {st}", f"Enter reason/note for {d['delivery_no']} ({st}):")
            if not ok:
                return
        try:
            self.os.update_delivery_status(self.actor_ctx, int(d["id"]), status=st, note=note)
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Dispatch Update Failed")

    def _on_reconcile_cod(self) -> None:
        d = self._current_delivery()
        if d is None:
            return
        try:
            self.os.reconcile_cod_delivery(self.actor_ctx, int(d["id"]))
            self.reload()
            QMessageBox.information(self, "COD Reconciled", "COD cash recorded into active drawer shift.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="COD Reconciliation Failed")

    def _on_print_slip(self) -> None:
        if self.print_manager is None:
            return
        d = self._current_delivery()
        if d is None:
            return
        try:
            extra = [
                ("Delivery No:", str(d["delivery_no"])),
                ("Invoice No:", str(d["invoice_no"])),
                ("Recipient:", str(d["recipient_name"])),
                ("Phone:", str(d.get("recipient_phone") or "")),
                ("Address:", str(d["address"])),
                ("Courier:", str(d["courier"])),
                ("Tracking:", str(d.get("tracking_ref") or "-")),
                ("COD Collect:", self._fmt(int(d["cod_amount_paisa"]))),
                ("Status:", str(d["status"])),
            ]
            did = int(d["id"])
            _, preview = self.print_manager.preview_document(
                document_type="DISPATCH_COD_SLIP",
                source_type="DELIVERY",
                source_id=did,
                extra_lines=extra,
            )

            def _do_print() -> None:
                res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="DISPATCH_COD_SLIP",
                    source_type="DELIVERY",
                    source_id=did,
                    extra_lines=extra,
                    async_dispatch=False,
                )
                if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                    QMessageBox.warning(
                        self,
                        "Printer Offline",
                        f"COD Slip Job #{res.job_id} queued as FAILED ({res.error_code or 'Printer unreachable'}).",
                    )
                else:
                    QMessageBox.information(self, "Printed", f"Dispatch Slip Job #{res.job_id}: {res.status}.")

            PrintPreviewDialog(preview, on_print_callback=_do_print, parent=self).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Print COD Slip Failed")
