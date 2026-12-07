"""SCR-11: Goods Receipt Note (GRN) Receiving & Moving WAC Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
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
from app.domain.quantity import format_qty_milli
from app.services.auth_service import SecurityContext
from app.services.product_service import ProductService
from app.services.purchase_service import GrnLineInput, PurchaseService
from app.ui.error_dialog import show_error_dialog


class ReceiveGrnDialog(QDialog):
    """Multi-line Goods Receipt Note dialog with optional PO linking & PO pending-line prefill."""

    def __init__(
        self,
        *,
        ps: PurchaseService,
        actor_ctx: SecurityContext,
        suppliers: list[dict[str, Any]],
        variants: list[dict[str, Any]],
        open_pos: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ps = ps
        self.actor_ctx = actor_ctx
        self.suppliers = suppliers
        self.variants = variants
        self.open_pos = open_pos
        self._line_entries: list[dict[str, Any]] = []
        self.grn_lines: list[GrnLineInput] = []
        self.setWindowTitle("Post Multi-Line Goods Receipt (GRN)")
        self.setMinimumSize(780, 520)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        hdr = QFormLayout()
        self.po_combo = QComboBox()
        self.po_combo.addItem("(Direct Receipt — No Linked PO)", None)
        for po in self.open_pos:
            self.po_combo.addItem(
                f"{po['po_no']} — {po['supplier_name']} [{po['status']}]",
                int(po["id"]),
            )
        self.po_combo.currentIndexChanged.connect(self._on_po_changed)
        hdr.addRow("Linked Purchase Order:", self.po_combo)

        self.sup_combo = QComboBox()
        for s in self.suppliers:
            self.sup_combo.addItem(str(s["name"]), int(s["id"]))
        hdr.addRow("Supplier *:", self.sup_combo)
        layout.addLayout(hdr)

        add_box = QGroupBox("Add Line Item")
        al = QHBoxLayout(add_box)
        self.var_combo = QComboBox()
        for v in self.variants:
            self.var_combo.addItem(f"{v['sku']} — {v['name_en']} [{v['item_type']}]", v)
        self.acc_edit = QLineEdit("10")
        self.acc_edit.setMaximumWidth(75)
        self.rej_edit = QLineEdit("0")
        self.rej_edit.setMaximumWidth(65)
        self.cost_edit = QLineEdit("1000")
        self.cost_edit.setMaximumWidth(95)
        self.landed_edit = QLineEdit("0")
        self.landed_edit.setMaximumWidth(80)
        self.rolls_edit = QLineEdit()
        self.rolls_edit.setPlaceholderText("Roll cuts e.g. 20,20 (optional)")
        add_btn = QPushButton("+ Add Line")
        add_btn.clicked.connect(self._on_add_line)

        al.addWidget(self.var_combo, 2)
        al.addWidget(QLabel("Acc:"))
        al.addWidget(self.acc_edit)
        al.addWidget(QLabel("Rej:"))
        al.addWidget(self.rej_edit)
        al.addWidget(QLabel("Cost:"))
        al.addWidget(self.cost_edit)
        al.addWidget(QLabel("Landed:"))
        al.addWidget(self.landed_edit)
        al.addWidget(self.rolls_edit, 1)
        al.addWidget(add_btn)
        layout.addWidget(add_box)

        self.lines_table = QTableWidget(0, 6)
        self.lines_table.setHorizontalHeaderLabels(
            ["SKU / Product", "Accepted Qty", "Rejected Qty", "Unit Cost (PKR)", "Landed Extra", "Rolls (if Thaan)"]
        )
        lh = self.lines_table.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4, 5):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.lines_table, 1)

        btns = QHBoxLayout()
        rem_btn = QPushButton("Remove Selected Line")
        rem_btn.clicked.connect(self._on_remove_line)
        btns.addWidget(rem_btn)
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Post GRN & Update WAC")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_submit)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

    def _on_po_changed(self) -> None:
        po_id = self.po_combo.currentData()
        if po_id is None:
            self.sup_combo.setEnabled(True)
            return
        try:
            po = self.ps.get_purchase_order(self.actor_ctx, int(po_id))
            sup_idx = self.sup_combo.findData(int(po["supplier_id"]))
            if sup_idx >= 0:
                self.sup_combo.setCurrentIndex(sup_idx)
            self.sup_combo.setEnabled(False)

            self._line_entries.clear()
            for ln in po.get("lines", []):
                rem_m = max(0, int(ln["ordered_qty_milli"]) - int(ln["received_qty_milli"]))
                if rem_m <= 0:
                    continue
                self._line_entries.append(
                    {
                        "variant_id": int(ln["variant_id"]),
                        "purchase_line_id": int(ln["id"]),
                        "label": f"{ln['sku']} — {ln['name_en']} (PO #{ln['id']})",
                        "accepted": format_qty_milli(rem_m),
                        "rejected": "0",
                        "cost_paisa": int(ln["expected_unit_cost_paisa"]),
                        "cost_pkr": str(int(ln["expected_unit_cost_paisa"]) // 100),
                        "landed_paisa": 0,
                        "landed_pkr": "0",
                        "rolls": "",
                    }
                )
            self._render_lines()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load PO Lines")

    def _on_add_line(self) -> None:
        v = self.var_combo.currentData()
        if not v:
            return
        acc = self.acc_edit.text().strip()
        if not acc:
            return
        try:
            cost_p = pkr_to_paisa(self.cost_edit.text().strip() or "0")
            land_p = pkr_to_paisa(self.landed_edit.text().strip() or "0")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Invalid Cost")
            return
        self._line_entries.append(
            {
                "variant_id": int(v["id"]),
                "purchase_line_id": None,
                "label": f"{v['sku']} — {v['name_en']}",
                "accepted": acc,
                "rejected": self.rej_edit.text().strip() or "0",
                "cost_paisa": cost_p,
                "cost_pkr": self.cost_edit.text().strip() or "0",
                "landed_paisa": land_p,
                "landed_pkr": self.landed_edit.text().strip() or "0",
                "rolls": self.rolls_edit.text().strip(),
            }
        )
        self._render_lines()

    def _render_lines(self) -> None:
        self.lines_table.setRowCount(len(self._line_entries))
        for idx, ent in enumerate(self._line_entries):
            self.lines_table.setItem(idx, 0, QTableWidgetItem(ent["label"]))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(ent["accepted"]))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(ent["rejected"]))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(ent["cost_pkr"]))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(ent["landed_pkr"]))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(ent["rolls"]))

    def _on_remove_line(self) -> None:
        row = self.lines_table.currentRow()
        if 0 <= row < len(self._line_entries):
            del self._line_entries[row]
            self._render_lines()

    def _on_submit(self) -> None:
        if not self._line_entries:
            self._on_add_line()
        if not self._line_entries:
            QMessageBox.warning(self, "Empty GRN", "Add at least one received line item.")
            return
        self.grn_lines = [
            GrnLineInput(
                variant_id=int(e["variant_id"]),
                purchase_line_id=e["purchase_line_id"],
                accepted_qty=e["accepted"],
                rejected_qty=e["rejected"],
                unit_cost_paisa=int(e["cost_paisa"]),
                landed_extra_paisa=int(e["landed_paisa"]),
                roll_lengths=tuple(x.strip() for x in str(e["rolls"]).split(",") if x.strip()),
            )
            for e in self._line_entries
        ]
        self.accept()


class GoodsReceiptsScreen(QWidget):
    """SCR-11: Receive supplier stock via GRN with PO link, landed costs, Moving WAC & line inspector."""

    def __init__(
        self,
        *,
        purchase_service: PurchaseService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ps = purchase_service
        self.prod_service = product_service
        self.actor_ctx = actor_ctx
        self._grns: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        receive_btn = QPushButton("+ Receive Goods (New GRN)")
        receive_btn.clicked.connect(self._on_receive_grn)
        top.addWidget(receive_btn)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by GRN #, PO #, or Supplier...")
        self.search_edit.textChanged.connect(self._render_grns)
        top.addWidget(self.search_edit, 1)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["GRN No", "Supplier", "Linked PO", "Received Date", "Created At"])
        th = self.table.horizontalHeader()
        for col in (0, 2, 3, 4):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._refresh_lines)
        split.addWidget(self.table)

        detail_w = QWidget()
        dl = QVBoxLayout(detail_w)
        dl.setContentsMargins(0, 4, 0, 0)
        self.lines_title = QLabel("GRN Received Lines (Select a GRN above)")
        self.lines_title.setStyleSheet("font-weight: 600;")
        dl.addWidget(self.lines_title)
        self.lines_table = QTableWidget(0, 7)
        self.lines_table.setHorizontalHeaderLabels(
            ["SKU", "Product", "Unit", "Accepted", "Rejected", "Unit Cost", "Landed Extra"]
        )
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        dl.addWidget(self.lines_table)
        split.addWidget(detail_w)

        split.setSizes([380, 260])
        root.addWidget(split, 1)

    def reload(self) -> None:
        try:
            self._grns = self.ps.list_grns(self.actor_ctx)
            self._render_grns()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load GRNs")

    def _render_grns(self) -> None:
        q = self.search_edit.text().strip().lower()
        rows = (
            [
                g
                for g in self._grns
                if q in str(g["grn_no"]).lower()
                or q in str(g["supplier_name"]).lower()
                or q in str(g.get("po_no") or "").lower()
            ]
            if q
            else self._grns
        )
        self.table.setRowCount(len(rows))
        for idx, g in enumerate(rows):
            item = QTableWidgetItem(str(g["grn_no"]))
            item.setData(Qt.ItemDataRole.UserRole, int(g["id"]))
            self.table.setItem(idx, 0, item)
            self.table.setItem(idx, 1, QTableWidgetItem(str(g["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(g.get("po_no") or "-")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(g["received_date"])))
            self.table.setItem(idx, 4, QTableWidgetItem(str(g["created_at"])[:16]))
        self._refresh_lines()

    def _selected_grn_id(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return int(it.data(Qt.ItemDataRole.UserRole)) if it else None

    def _refresh_lines(self) -> None:
        gid = self._selected_grn_id()
        if gid is None:
            self.lines_title.setText("GRN Received Lines (Select a GRN above)")
            self.lines_table.setRowCount(0)
            return
        try:
            with self.ps.db.read_only() as conn:
                grn = self.ps.repo.get_grn(conn, gid)
            if grn is None:
                return
            self.lines_title.setText(f"Items Received in {grn['grn_no']} ({grn['supplier_name']})")
            lines = grn.get("lines", [])
            self.lines_table.setRowCount(len(lines))
            for idx, ln in enumerate(lines):
                self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["sku"])))
                self.lines_table.setItem(idx, 1, QTableWidgetItem(str(ln["name_en"])))
                self.lines_table.setItem(idx, 2, QTableWidgetItem(str(ln["unit_code"])))
                self.lines_table.setItem(idx, 3, QTableWidgetItem(format_qty_milli(int(ln["accepted_qty_milli"]))))
                self.lines_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(int(ln["rejected_qty_milli"]))))
                self.lines_table.setItem(idx, 5, QTableWidgetItem(format_money_pkr(int(ln["unit_cost_paisa"]))))
                self.lines_table.setItem(idx, 6, QTableWidgetItem(format_money_pkr(int(ln["landed_extra_paisa"]))))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Inspect GRN Lines")

    def _on_receive_grn(self) -> None:
        suppliers = self.ps.list_suppliers(self.actor_ctx)
        variants = self.prod_service.search_variants(self.actor_ctx, query="", limit=1000)
        if not suppliers or not variants:
            QMessageBox.information(self, "Prerequisites Missing", "Create Supplier and Product first.")
            return
        open_pos = [
            po
            for po in self.ps.list_purchase_orders(self.actor_ctx)
            if str(po["status"]) in ("DRAFT", "APPROVED", "PARTIALLY_RECEIVED")
        ]
        dlg = ReceiveGrnDialog(
            ps=self.ps,
            actor_ctx=self.actor_ctx,
            suppliers=suppliers,
            variants=variants,
            open_pos=open_pos,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        po_id = dlg.po_combo.currentData()
        try:
            _, grn_no = self.ps.receive_grn(
                self.actor_ctx,
                supplier_id=int(dlg.sup_combo.currentData()),
                purchase_id=int(po_id) if po_id is not None else None,
                lines=dlg.grn_lines,
            )
            self.reload()
            QMessageBox.information(self, "GRN Posted", f"{grn_no} posted and Moving WAC updated.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="GRN Failed")
