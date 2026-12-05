"""Price Lists, Promotions, Bulk Price Updates & Price History Screen (SCR-06)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class PricingScreen(QWidget):
    """SCR-06: Price Lists, Date-Bounded Promotions, Bulk % Updates, and Price History."""

    def __init__(
        self,
        *,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Pricing, Price Lists, Promotions & Audit History (SCR-06)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        tabs = QTabWidget()
        tabs.addTab(self._build_price_lists_tab(), "Price Lists")
        tabs.addTab(self._build_promotions_tab(), "Promotions")
        tabs.addTab(self._build_bulk_and_history_tab(), "Bulk Adjustment & Price History")
        layout.addWidget(tabs)

    def _build_price_lists_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        create_box = QGroupBox("Create Price List")
        form = QHBoxLayout(create_box)
        self.pl_name_edit = QLineEdit()
        self.pl_name_edit.setPlaceholderText("e.g., VIP Wholesale Tier")
        self.pl_prio_spin = QSpinBox()
        self.pl_prio_spin.setRange(1, 999)
        self.pl_prio_spin.setValue(10)
        add_btn = QPushButton("Create Price List")
        add_btn.clicked.connect(self._on_create_price_list)
        form.addWidget(QLabel("Name:"))
        form.addWidget(self.pl_name_edit)
        form.addWidget(QLabel("Priority (1=Highest):"))
        form.addWidget(self.pl_prio_spin)
        form.addWidget(add_btn)
        layout.addWidget(create_box)

        item_box = QGroupBox("Assign Variant Rule")
        iform = QHBoxLayout(item_box)
        self.pl_select = QComboBox()
        self.pl_sku_edit = QLineEdit()
        self.pl_sku_edit.setPlaceholderText("SKU (e.g. 1001)")
        self.pl_mode_combo = QComboBox()
        self.pl_mode_combo.addItems(["FIXED", "PERCENT"])
        self.pl_val_edit = QLineEdit("0")
        self.pl_val_edit.setPlaceholderText("Rs. or Discount %")
        set_btn = QPushButton("Save Rule")
        set_btn.clicked.connect(self._on_save_price_list_item)
        iform.addWidget(self.pl_select)
        iform.addWidget(self.pl_sku_edit)
        iform.addWidget(self.pl_mode_combo)
        iform.addWidget(self.pl_val_edit)
        iform.addWidget(set_btn)
        layout.addWidget(item_box)

        self.pl_table = QTableWidget(0, 3)
        self.pl_table.setHorizontalHeaderLabels(["ID", "Price List Name", "Priority"])
        layout.addWidget(self.pl_table)
        return w

    def _build_promotions_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        box = QGroupBox("Create Date-Bounded Promotion")
        form = QFormLayout(box)
        self.promo_name_edit = QLineEdit()
        self.promo_scope_combo = QComboBox()
        self.promo_scope_combo.addItems(["ALL", "CATEGORY", "BRAND", "VARIANT"])
        self.promo_target_edit = QLineEdit()
        self.promo_target_edit.setPlaceholderText("Target ID (optional for ALL)")
        self.promo_type_combo = QComboBox()
        self.promo_type_combo.addItems(["PCT", "FIXED"])
        self.promo_val_edit = QLineEdit("10")
        self.promo_days_spin = QSpinBox()
        self.promo_days_spin.setRange(1, 365)
        self.promo_days_spin.setValue(7)
        add_btn = QPushButton("Activate Promotion")
        add_btn.clicked.connect(self._on_create_promotion)

        form.addRow("Promotion Name", self.promo_name_edit)
        form.addRow("Scope", self.promo_scope_combo)
        form.addRow("Target ID", self.promo_target_edit)
        form.addRow("Discount Type", self.promo_type_combo)
        form.addRow("Discount Value (% or Rs.)", self.promo_val_edit)
        form.addRow("Duration (Days from now)", self.promo_days_spin)
        form.addRow("", add_btn)
        layout.addWidget(box)

        self.promo_table = QTableWidget(0, 6)
        self.promo_table.setHorizontalHeaderLabels(["Name", "Scope", "Type", "Value", "Start", "End"])
        layout.addWidget(self.promo_table)
        return w

    def _build_bulk_and_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        bulk_box = QGroupBox("Bulk Percentage Price Update")
        bform = QHBoxLayout(bulk_box)
        self.bulk_field = QComboBox()
        self.bulk_field.addItems(["retail", "wholesale"])
        self.bulk_pct = QLineEdit("5")
        bform.addWidget(QLabel("Field:"))
        bform.addWidget(self.bulk_field)
        bform.addWidget(QLabel("% Adjustment (+/-):"))
        bform.addWidget(self.bulk_pct)
        apply_btn = QPushButton("Apply Bulk Update")
        apply_btn.clicked.connect(self._on_bulk_update)
        bform.addWidget(apply_btn)
        bform.addStretch(1)
        layout.addWidget(bulk_box)

        self.hist_table = QTableWidget(0, 6)
        self.hist_table.setHorizontalHeaderLabels(["Timestamp", "SKU", "Product", "Field", "Old Price", "New Price"])
        layout.addWidget(self.hist_table)
        return w

    def refresh(self) -> None:
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)

        pls = self.product_service.list_price_lists(self.actor_ctx)
        self.pl_select.clear()
        self.pl_table.setRowCount(len(pls))
        for idx, pl in enumerate(pls):
            self.pl_select.addItem(f"{pl['name']} (P{pl['priority']})", int(pl["id"]))
            self.pl_table.setItem(idx, 0, QTableWidgetItem(str(pl["id"])))
            self.pl_table.setItem(idx, 1, QTableWidgetItem(str(pl["name"])))
            self.pl_table.setItem(idx, 2, QTableWidgetItem(str(pl["priority"])))

        promos = self.product_service.list_promotions(self.actor_ctx)
        self.promo_table.setRowCount(len(promos))
        for idx, pr in enumerate(promos):
            val_str = (
                f"{Decimal(pr['discount_value']) / Decimal('100')}%"
                if pr["discount_type"] == "PCT"
                else format_money_pkr(int(pr["discount_value"]), symbol=sym, decimals=dec)
            )
            self.promo_table.setItem(idx, 0, QTableWidgetItem(str(pr["name"])))
            self.promo_table.setItem(idx, 1, QTableWidgetItem(str(pr["scope"])))
            self.promo_table.setItem(idx, 2, QTableWidgetItem(str(pr["discount_type"])))
            self.promo_table.setItem(idx, 3, QTableWidgetItem(val_str))
            self.promo_table.setItem(idx, 4, QTableWidgetItem(str(pr["start_at"])[:19]))
            self.promo_table.setItem(idx, 5, QTableWidgetItem(str(pr["end_at"])[:19]))

        hist = self.product_service.get_price_history(self.actor_ctx)
        self.hist_table.setRowCount(len(hist))
        for idx, h in enumerate(hist):
            self.hist_table.setItem(idx, 0, QTableWidgetItem(str(h["created_at"])[:19]))
            self.hist_table.setItem(idx, 1, QTableWidgetItem(str(h["sku"])))
            self.hist_table.setItem(idx, 2, QTableWidgetItem(str(h["name_en"])))
            self.hist_table.setItem(idx, 3, QTableWidgetItem(str(h["field"])))
            self.hist_table.setItem(idx, 4, QTableWidgetItem(format_money_pkr(int(h["old_paisa"]), symbol=sym, decimals=dec)))
            self.hist_table.setItem(idx, 5, QTableWidgetItem(format_money_pkr(int(h["new_paisa"]), symbol=sym, decimals=dec)))

    def _on_create_price_list(self) -> None:
        try:
            self.product_service.create_price_list(
                self.actor_ctx, name=self.pl_name_edit.text(), priority=self.pl_prio_spin.value()
            )
            self.pl_name_edit.clear()
            self.refresh()
        except Exception as exc:
            show_error_dialog(self, exc, title="Price List Error")

    def _on_save_price_list_item(self) -> None:
        pl_id = self.pl_select.currentData()
        if pl_id is None:
            return
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, self.pl_sku_edit.text())
            mode = self.pl_mode_combo.currentText()
            if mode == "FIXED":
                val = pkr_to_paisa(self.pl_val_edit.text())
            else:
                val = int(Decimal(self.pl_val_edit.text().strip()) * Decimal("100"))
            self.product_service.set_price_list_item(
                self.actor_ctx, price_list_id=int(pl_id), variant_id=int(v["id"]), mode=mode, value=val
            )
            QMessageBox.information(self, "Saved", f"Updated price list rule for SKU {v['sku']}.")
        except Exception as exc:
            show_error_dialog(self, exc, title="Save Rule Error")

    def _on_create_promotion(self) -> None:
        try:
            now = datetime.now(timezone.utc)
            end = now + timedelta(days=self.promo_days_spin.value())
            ptype = self.promo_type_combo.currentText()
            if ptype == "FIXED":
                val = pkr_to_paisa(self.promo_val_edit.text())
            else:
                val = int(Decimal(self.promo_val_edit.text().strip()) * Decimal("100"))
            tid_raw = self.promo_target_edit.text().strip()
            tid = int(tid_raw) if tid_raw else None
            self.product_service.create_promotion(
                self.actor_ctx,
                name=self.promo_name_edit.text(),
                scope=self.promo_scope_combo.currentText(),
                target_id=tid,
                discount_type=ptype,
                discount_value=val,
                start_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                end_at=end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            self.promo_name_edit.clear()
            self.refresh()
        except Exception as exc:
            show_error_dialog(self, exc, title="Promotion Error")

    def _on_bulk_update(self) -> None:
        try:
            count = self.product_service.bulk_adjust_prices(
                self.actor_ctx, pct_change=self.bulk_pct.text().strip(), field=self.bulk_field.currentText()
            )
            self.refresh()
            QMessageBox.information(self, "Bulk Update Complete", f"Updated {count} variant prices.")
        except Exception as exc:
            show_error_dialog(self, exc, title="Bulk Price Update Error")
