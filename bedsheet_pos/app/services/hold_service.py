"""Held Sales (Park & Resume Carts) Service (T54: held_sales)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.config.errors import ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.cart import CartState
from app.repositories.audit_repo import AuditRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService


class HoldService:
    """Parks active POS carts into held_sales and restores CartState safely."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        workstation: WorkstationIdentity,
        *,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.workstation = workstation
        self.audit_repo = audit_repo or AuditRepository()

    def hold_cart(
        self,
        ctx: SecurityContext,
        cart: CartState,
        *,
        label: str = "",
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "pos.hold_sale")
        if not cart.lines:
            raise ValidationError("Cannot hold an empty cart.")

        expiry_hours = int(self.settings_service.get("pos.hold_expiry_hours") or 72)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(hours=expiry_hours)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        cart_json = cart.to_json()

        with self.db.transaction(immediate=True) as conn:
            seq_row = conn.execute(
                """
                UPDATE document_sequences
                SET next_val = next_val + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'HOLD'
                RETURNING prefix, next_val - 1;
                """
            ).fetchone()
            if seq_row is None:
                conn.execute(
                    "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES ('HOLD', 'HLD-', 1002);"
                )
                hold_no = "HLD-1001"
            else:
                hold_no = f"{seq_row[0]}{seq_row[1]}"

            cur = conn.execute(
                """
                INSERT INTO held_sales (
                    hold_no, label, cart_json, customer_id, workstation_id, created_by, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    hold_no,
                    label.strip() or cart.customer_name,
                    cart_json,
                    cart.customer_id,
                    self.workstation.workstation_id,
                    ctx.user_id,
                    expires_at,
                ),
            )
            hold_id = int(cur.lastrowid)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="held_sales",
                entity_id=hold_id,
                action="CART_HELD",
                after={"hold_no": hold_no, "line_count": len(cart.lines)},
            )
            return {
                "id": hold_id,
                "hold_no": hold_no,
                "label": label.strip() or cart.customer_name,
                "expires_at": expires_at,
            }

    def list_held_carts(self, ctx: SecurityContext, *, include_expired: bool = False) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "pos.hold_sale")
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.read_only() as conn:
            if include_expired:
                rows = conn.execute(
                    """
                    SELECT h.*, c.name AS customer_name, u.username AS created_by_username
                    FROM held_sales h
                    LEFT JOIN customers c ON c.id = h.customer_id
                    LEFT JOIN users u ON u.id = h.created_by
                    ORDER BY h.id DESC;
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT h.*, c.name AS customer_name, u.username AS created_by_username
                    FROM held_sales h
                    LEFT JOIN customers c ON c.id = h.customer_id
                    LEFT JOIN users u ON u.id = h.created_by
                    WHERE h.expires_at IS NULL OR h.expires_at >= ?
                    ORDER BY h.id DESC;
                    """,
                    (now_iso,),
                ).fetchall()
            return [dict(r) for r in rows]

    def resume_held_cart(self, ctx: SecurityContext, *, hold_id: int) -> CartState:
        self.auth_service.require_permission(ctx, "pos.hold_sale")
        with self.db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM held_sales WHERE id = ?;", (hold_id,)).fetchone()
            if row is None:
                raise ValidationError("Selected held sale is no longer available.")
            cart = CartState.from_json(str(row["cart_json"]))
            conn.execute("DELETE FROM held_sales WHERE id = ?;", (hold_id,))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="held_sales",
                entity_id=hold_id,
                action="CART_RESUMED",
                after={"hold_no": row["hold_no"], "line_count": len(cart.lines)},
            )
            return cart

    def discard_held_cart(self, ctx: SecurityContext, *, hold_id: int) -> None:
        self.auth_service.require_permission(ctx, "pos.hold_sale")
        with self.db.transaction(immediate=True) as conn:
            cur = conn.execute("DELETE FROM held_sales WHERE id = ?;", (hold_id,))
            if cur.rowcount == 0:
                raise ValidationError("Held sale not found.")
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="held_sales",
                entity_id=hold_id,
                action="CART_DISCARDED",
            )
