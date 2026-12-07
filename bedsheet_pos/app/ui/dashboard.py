"""Executive Command-Center Dashboard Screen (SCR-01) with live period KPIs, Top-5 products, & actionable alerts."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QKeySequence, QMouseEvent, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config.workstation import WorkstationIdentity
from app.domain.money import format_money_pkr
from app.services.auth_service import SecurityContext
from app.services.report_service import ReportService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class _ClickableCardFrame(QFrame):
    """QFrame card supporting PointingHandCursor, subtle hover feedback, and left-click drill-down."""

    def __init__(self, on_click: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_click = on_click
        self._pressed = False
        self.setObjectName("kpiCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if was_pressed and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self._on_click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class DashboardScreen(QWidget):
    """SCR-01: Real-time Command-Center Dashboard with date presets, KPI cards, alerts, Top-5 items & quick actions."""

    def __init__(
        self,
        *,
        report_service: ReportService,
        settings_service: SettingsService,
        workstation: WorkstationIdentity,
        actor_ctx: SecurityContext,
        on_navigate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.report_service = report_service
        self.settings_service = settings_service
        self.workstation = workstation
        self.actor_ctx = actor_ctx
        self.on_navigate = on_navigate

        self._active_preset = "TODAY"
        self._has_shown_once = False
        self._preset_buttons: dict[str, QPushButton] = {}
        self._card_values: dict[str, QLabel] = {}
        self._card_subtitles: dict[str, QLabel] = {}
        self._quick_buttons: list[tuple[QPushButton, str, tuple[str, ...]]] = []

        self._build_ui()
        self._bind_shortcuts()

        try:
            interval_sec = max(15, int(self.settings_service.get("dashboard.refresh_seconds") or 60))
        except Exception:
            interval_sec = 60
        self._timer = QTimer(self)
        self._timer.setInterval(interval_sec * 1000)
        self._timer.timeout.connect(lambda: self.refresh(silent_errors=True))
        self.refresh(silent_errors=False)

    # =========================================================================
    # Visibility Lifecycle (pause timer when away, immediate silent refresh on return)
    # =========================================================================
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()
        if self._has_shown_once:
            self.refresh(silent_errors=True)
        self._has_shown_once = True

    def hideEvent(self, event: QHideEvent) -> None:
        if self._timer.isActive():
            self._timer.stop()
        super().hideEvent(event)

    # =========================================================================
    # UI Construction
    # =========================================================================
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        # --- Top Header & Live Shift Status Bar ---
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_lbl = QLabel("Command-Center Dashboard (SCR-01)")
        title_lbl.setStyleSheet("font-size: 19px; font-weight: bold; color: #1f2328;")
        self.subtitle_lbl = QLabel(
            f"Workstation: {self.workstation.workstation_id}  |  User: {self.actor_ctx.full_name}"
        )
        self.subtitle_lbl.setStyleSheet("font-size: 12px; color: #57606a;")
        title_col.addWidget(title_lbl)
        title_col.addWidget(self.subtitle_lbl)
        header_row.addLayout(title_col)
        header_row.addStretch(1)

        self.shift_badge_btn = QPushButton("Checking Shift...")
        self.shift_badge_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shift_badge_btn.clicked.connect(lambda: self._nav("SCR-23"))
        header_row.addWidget(self.shift_badge_btn)

        self.refresh_btn = QPushButton("Refresh (F5)")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setStyleSheet(
            "QPushButton { padding: 6px 12px; font-weight: 600; background: #f6f8fa; "
            "border: 1px solid #d0d7de; border-radius: 5px; }"
            "QPushButton:hover { background: #eaeef2; }"
        )
        self.refresh_btn.clicked.connect(lambda: self.refresh(silent_errors=False))
        header_row.addWidget(self.refresh_btn)
        root.addLayout(header_row)

        # --- Date Range Preset Bar + Last Synced ---
        filter_bar = QHBoxLayout()
        filter_bar.addWidget(QLabel("Period:"))
        for preset_key, label in [
            ("TODAY", "Today"),
            ("YESTERDAY", "Yesterday"),
            ("LAST_7", "Last 7 Days"),
            ("THIS_MONTH", "This Month"),
        ]:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(preset_key == self._active_preset)
            btn.clicked.connect(lambda _c=False, k=preset_key: self._select_preset(k))
            self._preset_buttons[preset_key] = btn
            filter_bar.addWidget(btn)

        self.range_lbl = QLabel("")
        self.range_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #0969da; margin-left: 8px;")
        filter_bar.addWidget(self.range_lbl)
        filter_bar.addStretch(1)

        self.sync_status_lbl = QLabel("Last synced: —")
        self.sync_status_lbl.setStyleSheet("font-size: 11px; color: #57606a;")
        filter_bar.addWidget(self.sync_status_lbl)
        root.addLayout(filter_bar)
        self._apply_preset_styles()

        # Non-blocking warning bar for silent timer errors
        self.error_banner = QLabel("")
        self.error_banner.setVisible(False)
        self.error_banner.setStyleSheet(
            "background: #fff8c5; color: #9a6700; border: 1px solid #d4a72c; border-radius: 4px; padding: 5px 8px;"
        )
        root.addWidget(self.error_banner)

        # --- Primary KPI Cards (2 rows x 3 columns = 6 clickable drill-down cards) ---
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self._create_kpi_card(
            "gross_sales",
            "Gross Sales (Posted)",
            "#0969da",
            0,
            0,
            kpi_grid,
            target_screen="SCR-13",
            tooltip="Click to view posted invoices & reprints (Sales History SCR-13)",
        )
        self._create_kpi_card(
            "net_profit",
            "Net Profit & Margin",
            "#1a7f37",
            0,
            1,
            kpi_grid,
            target_screen="SCR-25",
            tooltip="Click to open Profit & Margin Reports (Reports Hub SCR-25)",
        )
        self._create_kpi_card(
            "cash_drawer",
            "Cash-in-Drawer (Open Shift)",
            "#8250df",
            0,
            2,
            kpi_grid,
            target_screen="SCR-23",
            tooltip="Click to manage workstation cash shift (Cash Shifts SCR-23)",
        )
        self._create_kpi_card(
            "khata_receivable",
            "Customer Khata Receivable",
            "#bf8700",
            1,
            0,
            kpi_grid,
            target_screen="SCR-18",
            tooltip="Click to view Customer Khata & Wasooli ledger (SCR-18)",
        )
        self._create_kpi_card(
            "pending_orders",
            "Pending Stitching & Advance",
            "#cf222e",
            1,
            1,
            kpi_grid,
            target_screen="SCR-21",
            tooltip="Click to open Stitching Workshop Jobs (SCR-21)",
        )
        self._create_kpi_card(
            "expenses_period",
            "Expenses & Alerts Summary",
            "#57606a",
            1,
            2,
            kpi_grid,
            target_screen="SCR-24",
            tooltip="Click to record or inspect operational expenses (SCR-24)",
        )
        root.addLayout(kpi_grid)

        # --- Middle Split: Top-5 Selling Products | Actionable Alerts ---
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Panel: Top-5 Selling Products
        top_frame = QFrame()
        top_frame.setFrameShape(QFrame.Shape.StyledPanel)
        top_frame.setStyleSheet("QFrame { border: 1px solid #d0d7de; border-radius: 6px; background: #ffffff; }")
        top_lay = QVBoxLayout(top_frame)
        top_hdr = QHBoxLayout()
        top_title = QLabel("Top-5 Selling Products")
        top_title.setStyleSheet("font-size: 14px; font-weight: bold; border: none;")
        top_hdr.addWidget(top_title)
        top_hdr.addStretch(1)
        reports_link = QPushButton("Full Sales Reports ->")
        reports_link.setFlat(True)
        reports_link.setCursor(Qt.CursorShape.PointingHandCursor)
        reports_link.setStyleSheet("color: #0969da; font-weight: 600; border: none;")
        reports_link.clicked.connect(lambda: self._nav("SCR-25"))
        top_hdr.addWidget(reports_link)
        top_lay.addLayout(top_hdr)

        self.top_table = QTableWidget(0, 5)
        self.top_table.setHorizontalHeaderLabels(["SKU", "Product", "Qty Sold", "Revenue", "Gross Profit"])
        self.top_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.top_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.top_table.setAlternatingRowColors(True)
        self.top_table.verticalHeader().setVisible(False)
        top_hdr_view = self.top_table.horizontalHeader()
        top_hdr_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        top_hdr_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        top_hdr_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        top_hdr_view.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        top_hdr_view.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.top_table.setStyleSheet("border: none;")
        top_lay.addWidget(self.top_table)
        splitter.addWidget(top_frame)

        # Right Panel: Actionable Alerts Tabs (Low-Stock Items + Low-Meter Rolls)
        alert_frame = QFrame()
        alert_frame.setFrameShape(QFrame.Shape.StyledPanel)
        alert_frame.setStyleSheet("QFrame { border: 1px solid #d0d7de; border-radius: 6px; background: #ffffff; }")
        alert_lay = QVBoxLayout(alert_frame)
        alert_hdr = QHBoxLayout()
        self.alert_summary_lbl = QLabel("Actionable Inventory Alerts")
        self.alert_summary_lbl.setStyleSheet("font-size: 14px; font-weight: bold; border: none;")
        alert_hdr.addWidget(self.alert_summary_lbl)
        alert_hdr.addStretch(1)
        grn_link = QPushButton("Receive Stock (GRN)")
        grn_link.setFlat(True)
        grn_link.setCursor(Qt.CursorShape.PointingHandCursor)
        grn_link.setStyleSheet("color: #0969da; font-weight: 600; border: none;")
        grn_link.clicked.connect(lambda: self._nav("SCR-11"))
        alert_hdr.addWidget(grn_link)
        alert_lay.addLayout(alert_hdr)

        self.alert_tabs = QTabWidget()
        # Tab 1: Low Stock Items
        self.low_stock_table = QTableWidget(0, 4)
        self.low_stock_table.setHorizontalHeaderLabels(["SKU", "Product", "Available", "Reorder Level"])
        self.low_stock_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.low_stock_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.low_stock_table.setAlternatingRowColors(True)
        self.low_stock_table.verticalHeader().setVisible(False)
        ls_hdr = self.low_stock_table.horizontalHeader()
        ls_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ls_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ls_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ls_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.low_stock_table.cellDoubleClicked.connect(self._on_low_stock_double_clicked)
        self.alert_tabs.addTab(self.low_stock_table, "Low Stock (0)")

        # Tab 2: Low-Meter Fabric Rolls
        self.low_rolls_table = QTableWidget(0, 4)
        self.low_rolls_table.setHorizontalHeaderLabels(["Roll Code", "Fabric Item", "Remaining", "Status"])
        self.low_rolls_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.low_rolls_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.low_rolls_table.setAlternatingRowColors(True)
        self.low_rolls_table.verticalHeader().setVisible(False)
        lr_hdr = self.low_rolls_table.horizontalHeader()
        lr_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        lr_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lr_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        lr_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.low_rolls_table.cellDoubleClicked.connect(self._on_low_rolls_double_clicked)
        self.alert_tabs.addTab(self.low_rolls_table, "Low-Meter Rolls (0)")

        alert_lay.addWidget(self.alert_tabs)
        splitter.addWidget(alert_frame)
        splitter.setSizes([520, 480])
        root.addWidget(splitter, 1)

        # --- Quick-Action Launch Strip ---
        quick_frame = QFrame()
        quick_frame.setStyleSheet(
            "QFrame { background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 6px; padding: 6px; }"
        )
        quick = QHBoxLayout(quick_frame)
        quick.setSpacing(8)
        quick_lbl = QLabel("Quick Launch:")
        quick_lbl.setStyleSheet("font-weight: bold; border: none;")
        quick.addWidget(quick_lbl)

        quick_actions: list[tuple[str, str, tuple[str, ...], str]] = [
            ("SCR-02", "F2  New Sale", ("pos.create_sale",), "#1f883d"),
            ("SCR-03", "Add / Manage Products", ("products.view",), "#0969da"),
            ("SCR-11", "Receive Stock (GRN)", ("purchases.receive_grn",), "#0969da"),
            ("SCR-18", "Khata Wasooli", ("customers.manage",), "#9a6700"),
            ("SCR-21", "Stitching Jobs", ("orders.manage_stitching",), "#8250df"),
            ("SCR-23", "Open / Close Shift", ("cash.open_shift", "cash.close_shift"), "#57606a"),
            ("SCR-25", "Reports Hub", ("reports.view",), "#24292f"),
        ]
        for scr_code, text, perms, color in quick_actions:
            btn = QPushButton(text)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ background: {color}; color: white; font-weight: 600; "
                "padding: 7px 12px; border-radius: 5px; border: none; }}"
                "QPushButton:disabled { background: #d0d7de; color: #6e7781; }"
            )
            btn.clicked.connect(lambda _c=False, code=scr_code: self._nav(code))
            quick.addWidget(btn)
            self._quick_buttons.append((btn, scr_code, perms))

        quick.addStretch(1)
        root.addWidget(quick_frame)
        self._apply_quick_rbac()

    def _create_kpi_card(
        self,
        key: str,
        title: str,
        accent_hex: str,
        row: int,
        col: int,
        grid: QGridLayout,
        *,
        target_screen: str,
        tooltip: str,
    ) -> None:
        card = _ClickableCardFrame(lambda code=target_screen: self._nav(code))
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setToolTip(tooltip)
        card.setStyleSheet(
            f"QFrame#kpiCard {{ background: #ffffff; border: 1px solid #d0d7de; "
            f"border-left: 4px solid {accent_hex}; border-radius: 6px; padding: 10px; }}"
            f"QFrame#kpiCard:hover {{ background: #f8fbff; border-color: {accent_hex}; }}"
        )
        v = QVBoxLayout(card)
        v.setSpacing(4)
        lbl_title = QLabel(title)
        lbl_title.setStyleSheet("font-size: 12px; font-weight: 600; color: #57606a; border: none; background: transparent;")
        lbl_val = QLabel("—")
        lbl_val.setStyleSheet("font-size: 21px; font-weight: bold; color: #1f2328; border: none; background: transparent;")
        lbl_sub = QLabel("")
        lbl_sub.setStyleSheet("font-size: 11px; color: #6e7781; border: none; background: transparent;")
        v.addWidget(lbl_title)
        v.addWidget(lbl_val)
        v.addWidget(lbl_sub)
        grid.addWidget(card, row, col)
        self._card_values[key] = lbl_val
        self._card_subtitles[key] = lbl_sub

    def _bind_shortcuts(self) -> None:
        sc_sale = QShortcut(QKeySequence("F2"), self)
        sc_sale.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_sale.activated.connect(lambda: self._nav("SCR-02"))

        sc_refresh = QShortcut(QKeySequence("F5"), self)
        sc_refresh.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_refresh.activated.connect(lambda: self.refresh(silent_errors=False))

    # =========================================================================
    # State & Helpers
    # =========================================================================
    def _apply_quick_rbac(self) -> None:
        for btn, _code, req_perms in self._quick_buttons:
            allowed = any(self.actor_ctx.has_permission(p) for p in req_perms)
            btn.setEnabled(allowed)
            if not allowed:
                btn.setToolTip(f"Permission required: {', '.join(req_perms)}")
            else:
                btn.setToolTip("")

    def _apply_preset_styles(self) -> None:
        for key, btn in self._preset_buttons.items():
            active = key == self._active_preset
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    "QPushButton { background: #0969da; color: #ffffff; font-weight: 600; "
                    "padding: 5px 11px; border-radius: 4px; border: 1px solid #0969da; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: #f6f8fa; color: #24292f; "
                    "padding: 5px 11px; border-radius: 4px; border: 1px solid #d0d7de; }"
                    "QPushButton:hover { background: #eaeef2; }"
                )

    def _select_preset(self, preset_key: str) -> None:
        self._active_preset = preset_key
        self._apply_preset_styles()
        self.refresh(silent_errors=False)

    def _resolve_date_range(self) -> tuple[str, str]:
        today = date.today()
        if self._active_preset == "YESTERDAY":
            yest = today - timedelta(days=1)
            return yest.isoformat(), yest.isoformat()
        if self._active_preset == "LAST_7":
            start = today - timedelta(days=6)
            return start.isoformat(), today.isoformat()
        if self._active_preset == "THIS_MONTH":
            start = today.replace(day=1)
            return start.isoformat(), today.isoformat()
        return today.isoformat(), today.isoformat()

    def _nav(self, scr_code: str) -> None:
        if self.on_navigate is not None:
            self.on_navigate(scr_code)

    def _on_low_stock_double_clicked(self, row: int, _col: int) -> None:
        item = self.low_stock_table.item(row, 0)
        if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
            self._nav("SCR-11")

    def _on_low_rolls_double_clicked(self, row: int, _col: int) -> None:
        item = self.low_rolls_table.item(row, 0)
        if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
            self._nav("SCR-07")

    def _fmt_money(self, paisa: int) -> str:
        try:
            sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
            dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        except Exception:
            sym, dec = "Rs.", 0
        return format_money_pkr(paisa, symbol=sym, decimals=dec)

    @staticmethod
    def _set_empty_placeholder(table: QTableWidget, message: str, color_hex: str, visible_cols: int) -> None:
        table.clearSpans()
        table.setRowCount(1)
        empty_item = QTableWidgetItem(message)
        empty_item.setForeground(QColor(color_hex))
        empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
        table.setItem(0, 0, empty_item)
        table.setSpan(0, 0, 1, max(1, visible_cols))

    # =========================================================================
    # Data Refresh
    # =========================================================================
    def refresh(self, *, silent_errors: bool = False) -> None:
        date_from, date_to = self._resolve_date_range()
        self.range_lbl.setText(f"{date_from}  to  {date_to}" if date_from != date_to else date_from)

        try:
            data = self.report_service.get_dashboard_command_data(
                self.actor_ctx,
                date_from=date_from,
                date_to=date_to,
                workstation_id=self.workstation.workstation_id,
            )
            self.error_banner.setVisible(False)
            self._render_kpis(data)
            self._render_top_products(data["top_products"], profit_visible=bool(data["profit_visible"]))
            self._render_alerts(data["low_stock_items"], data["low_meter_rolls"])
            self.sync_status_lbl.setText(f"Last synced: {datetime.now().strftime('%H:%M:%S')}")
        except Exception as exc:  # noqa: BLE001
            if silent_errors:
                self.error_banner.setText(f"Auto-refresh paused temporarily: {exc}")
                self.error_banner.setVisible(True)
            else:
                show_error_dialog(self, exc)

    def _render_kpis(self, data: dict[str, Any]) -> None:
        # 1. Gross Sales
        self._card_values["gross_sales"].setText(self._fmt_money(int(data["gross_sales_paisa"])))
        self._card_subtitles["gross_sales"].setText(
            f"{data['sales_count']} Invoices  |  Collected: {self._fmt_money(int(data['collected_paisa']))}"
        )

        # 2. Net Profit / Margin (RBAC protected)
        if data["profit_visible"] and data["gross_profit_paisa"] is not None:
            gp = int(data["gross_profit_paisa"])
            net_after_exp = int(data["net_profit_paisa"] or 0)
            margin_str = str(data["margin_pct_str"] or "0.0%")
            self._card_values["net_profit"].setText(self._fmt_money(gp))
            self._card_subtitles["net_profit"].setText(
                f"Margin: {margin_str}  |  After Exp: {self._fmt_money(net_after_exp)}"
            )
        else:
            self._card_values["net_profit"].setText("Restricted")
            self._card_subtitles["net_profit"].setText("Requires reports.view_profit permission")

        # 3. Cash-in-Drawer & Shift Badge
        shift_id = data["open_shift_id"]
        drawer_cash = int(data["open_shift_expected_cash_paisa"])
        self._card_values["cash_drawer"].setText(self._fmt_money(drawer_cash))
        if shift_id:
            opener = data["open_shift_opened_by"] or "Active Cashier"
            self._card_subtitles["cash_drawer"].setText(f"Shift #{shift_id} OPEN  |  Opened by {opener}")
            self.shift_badge_btn.setText(f"Shift #{shift_id} OPEN  •  Drawer: {self._fmt_money(drawer_cash)}")
            self.shift_badge_btn.setStyleSheet(
                "QPushButton { background: #dafbe1; color: #116329; border: 1px solid #4ac26b; "
                "border-radius: 5px; padding: 6px 12px; font-weight: bold; }"
                "QPushButton:hover { background: #aceebb; }"
            )
        else:
            self._card_subtitles["cash_drawer"].setText("No open cash shift on this terminal")
            self.shift_badge_btn.setText("NO OPEN SHIFT  •  Click to Open (SCR-23)")
            self.shift_badge_btn.setStyleSheet(
                "QPushButton { background: #ffebe9; color: #cf222e; border: 1px solid #ff8182; "
                "border-radius: 5px; padding: 6px 12px; font-weight: bold; }"
                "QPushButton:hover { background: #ffd8d3; }"
            )

        # 4. Customer Khata Receivable
        recv = int(data["customer_receivables_paisa"])
        self._card_values["khata_receivable"].setText(self._fmt_money(recv))
        self._card_subtitles["khata_receivable"].setText("Total active customer udhar balance")

        # 5. Pending Stitching & Advance Orders
        adv = int(data["pending_advance_orders"])
        stch = int(data["stitching_wip_count"])
        cod_cnt = int(data["unreconciled_cod_count"])
        cod_amt = int(data["unreconciled_cod_paisa"])
        self._card_values["pending_orders"].setText(f"{adv + stch} Active")
        self._card_subtitles["pending_orders"].setText(
            f"{adv} Advance  |  {stch} Stitching  |  {cod_cnt} COD ({self._fmt_money(cod_amt)})"
        )

        # 6. Expenses & Alerts Summary
        exp_amt = int(data["expenses_paisa"])
        low_s_cnt = len(data["low_stock_items"])
        low_r_cnt = len(data["low_meter_rolls"])
        self._card_values["expenses_period"].setText(self._fmt_money(exp_amt))
        self._card_subtitles["expenses_period"].setText(
            f"Alerts: {low_s_cnt} Low Stock  |  {low_r_cnt} Low/Remnant Rolls"
        )

    def _render_top_products(self, rows: list[dict[str, Any]], *, profit_visible: bool) -> None:
        self.top_table.setColumnHidden(4, not profit_visible)
        self.top_table.clearSpans()
        self.top_table.setRowCount(0)
        if not rows:
            visible_cols = 5 if profit_visible else 4
            self._set_empty_placeholder(
                self.top_table,
                "No posted sales in selected period.",
                "#6e7781",
                visible_cols,
            )
            return

        self.top_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            self.top_table.setItem(r_idx, 0, QTableWidgetItem(row["sku"]))
            self.top_table.setItem(r_idx, 1, QTableWidgetItem(row["name_en"]))
            qty_item = QTableWidgetItem(f"{row['qty_sold']} {row['unit_code']}")
            qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.top_table.setItem(r_idx, 2, qty_item)

            rev_item = QTableWidgetItem(self._fmt_money(int(row["revenue_paisa"])))
            rev_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.top_table.setItem(r_idx, 3, rev_item)

            if profit_visible and row["profit_paisa"] is not None:
                p_item = QTableWidgetItem(self._fmt_money(int(row["profit_paisa"])))
                p_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if int(row["profit_paisa"]) < 0:
                    p_item.setForeground(QColor("#cf222e"))
                else:
                    p_item.setForeground(QColor("#1a7f37"))
                self.top_table.setItem(r_idx, 4, p_item)

    def _render_alerts(self, low_stock: list[dict[str, Any]], low_rolls: list[dict[str, Any]]) -> None:
        self.alert_tabs.setTabText(0, f"Low Stock ({len(low_stock)})")
        self.alert_tabs.setTabText(1, f"Low-Meter Rolls ({len(low_rolls)})")
        self.alert_summary_lbl.setText(
            f"Inventory Alerts ({len(low_stock) + len(low_rolls)} total)"
        )

        # Populate Low Stock table
        self.low_stock_table.clearSpans()
        self.low_stock_table.setRowCount(0)
        if not low_stock:
            self._set_empty_placeholder(
                self.low_stock_table,
                "All stocked items are above reorder thresholds.",
                "#1a7f37",
                4,
            )
        else:
            self.low_stock_table.setRowCount(len(low_stock))
            for idx, item in enumerate(low_stock):
                self.low_stock_table.setItem(idx, 0, QTableWidgetItem(item["sku"]))
                self.low_stock_table.setItem(idx, 1, QTableWidgetItem(item["name_en"]))
                avail_it = QTableWidgetItem(f"{item['available_qty']} {item['unit_code']}")
                avail_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                avail_it.setForeground(QColor("#cf222e" if item["is_out"] else "#9a6700"))
                self.low_stock_table.setItem(idx, 2, avail_it)
                reord_it = QTableWidgetItem(f"{item['reorder_qty']} {item['unit_code']}")
                reord_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.low_stock_table.setItem(idx, 3, reord_it)

        # Populate Low-Meter Rolls table
        self.low_rolls_table.clearSpans()
        self.low_rolls_table.setRowCount(0)
        if not low_rolls:
            self._set_empty_placeholder(
                self.low_rolls_table,
                "No remnant or low-meter fabric rolls.",
                "#1a7f37",
                4,
            )
        else:
            self.low_rolls_table.setRowCount(len(low_rolls))
            for idx, r in enumerate(low_rolls):
                self.low_rolls_table.setItem(idx, 0, QTableWidgetItem(r["roll_code"]))
                self.low_rolls_table.setItem(idx, 1, QTableWidgetItem(f"{r['name_en']} ({r['sku']})"))
                rem_it = QTableWidgetItem(f"{r['remaining_qty']} / {r['original_qty']} {r['unit_code']}")
                rem_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.low_rolls_table.setItem(idx, 2, rem_it)
                st_it = QTableWidgetItem(r["status"])
                st_it.setForeground(QColor("#cf222e" if r["status"] == "REMNANT" else "#9a6700"))
                self.low_rolls_table.setItem(idx, 3, st_it)
