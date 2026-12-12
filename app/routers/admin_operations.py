import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.database import get_connection
from app.core.db_adapter import database_backend
from app.services.admin_auth import require_admin
from app.services.market_data import get_market_snapshot
from app.services.trading import PRICES

router = APIRouter(prefix="/admin", tags=["admin-operations"])


def _operator():
    return "ILIKE" if database_backend() == "postgresql" else "LIKE"


def _page(limit: int, offset: int):
    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(status_code=400, detail="Invalid pagination.")
    

class TradingControlRequest(BaseModel):
    enabled: bool


@router.get("/operations/settings")
def settings(admin: dict = Depends(require_admin)):
    with get_connection() as connection:
        try:
            row = connection.execute(
                "SELECT setting_value, updated_at FROM platform_settings WHERE setting_key = ?",
                ("trading_enabled",),
            ).fetchone()
        except Exception as error:
            raise HTTPException(status_code=503, detail="Operations settings migration has not been applied.") from error
    if row is None:
        raise HTTPException(status_code=503, detail="Trading setting is not initialized.")
    return {
        "trading_enabled": str(row["setting_value"]).lower() in ("1", "true", "enabled", "on"),
        "updated_at": row["updated_at"],
        "trading_mode": "simulation_only",
    }


@router.put("/operations/trading")
def set_trading(request: TradingControlRequest, admin: dict = Depends(require_admin)):
    if admin["role"] != "super_admin":
        raise HTTPException(status_code=403, detail="Only Super Admin can change platform trading controls.")
    value = "true" if request.enabled else "false"
    with get_connection() as connection:
        try:
            connection.execute(
                "UPDATE platform_settings SET setting_value = ?, updated_by_admin_id = ?, updated_at = CURRENT_TIMESTAMP WHERE setting_key = ?",
                (value, admin["id"], "trading_enabled"),
            )
            row = connection.execute(
                "SELECT setting_key FROM platform_settings WHERE setting_key = ?",
                ("trading_enabled",),
            ).fetchone()
        except Exception as error:
            raise HTTPException(status_code=503, detail="Operations settings migration has not been applied.") from error
        if row is None:
            raise HTTPException(status_code=503, detail="Trading setting is not initialized.")
        connection.execute(
            """INSERT INTO admin_audit_logs
            (actor_admin_id, action, target_type, target_id, details_json)
            VALUES (?, ?, ?, ?, ?)""",
            (
                admin["id"],
                "platform_trading_enabled" if request.enabled else "platform_trading_disabled",
                "platform",
                "trading",
                json.dumps({"enabled": request.enabled}),
            ),
        )
    return {"trading_enabled": request.enabled, "trading_mode": "simulation_only"}


@router.get("/wallets")
def wallets(search: str = "", limit: int = 50, offset: int = 0,
            admin: dict = Depends(require_admin)):
    _page(limit, offset)
    op = _operator()
    term = f"%{search.strip()}%"
    with get_connection() as connection:
        rows = connection.execute(
            f"""SELECT u.id AS user_id, u.email, w.available_balance, w.currency,
                       COUNT(CASE WHEN h.quantity > 0 THEN 1 END) AS asset_count
                FROM users u
                LEFT JOIN user_wallets w ON w.user_id = u.id
                LEFT JOIN user_holdings h ON h.user_id = u.id
                WHERE u.email {op} ?
                GROUP BY u.id, u.email, w.available_balance, w.currency
                ORDER BY u.id DESC LIMIT ? OFFSET ?""",
            (term, limit, offset),
        ).fetchall()
        total = connection.execute(
            f"SELECT COUNT(*) AS total FROM users WHERE email {op} ?", (term,)
        ).fetchone()["total"]
    return {
        "wallets": [dict(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "read_only": True,
    }


@router.get("/transactions")
def transactions(search: str = "", side: str = "", symbol: str = "",
                 limit: int = 50, offset: int = 0,
                 admin: dict = Depends(require_admin)):
    _page(limit, offset)
    op = _operator()
    clauses = [f"(u.email {op} ? OR t.symbol {op} ?)"]
    params = [f"%{search.strip()}%", f"%{search.strip()}%"]
    if side.lower() in ("buy", "sell"):
        clauses.append("LOWER(t.side) = ?")
        params.append(side.lower())
    if symbol.strip():
        clauses.append("UPPER(t.symbol) = ?")
        params.append(symbol.strip().upper())
    where = " AND ".join(clauses)
    with get_connection() as connection:
        rows = connection.execute(
            f"""SELECT t.id, t.user_id, u.email, t.side, t.symbol, t.quantity,
                       t.price, t.total, t.created_at
                FROM user_transactions t JOIN users u ON u.id = t.user_id
                WHERE {where} ORDER BY t.id DESC LIMIT ? OFFSET ?""",
            tuple(params + [limit, offset]),
        ).fetchall()
        total = connection.execute(
            f"""SELECT COUNT(*) AS total FROM user_transactions t
                JOIN users u ON u.id = t.user_id WHERE {where}""",
            tuple(params),
        ).fetchone()["total"]
    return {"transactions": [dict(row) for row in rows], "total": total,
            "limit": limit, "offset": offset, "execution_mode": "simulation_only"}


@router.get("/market")
def market(admin: dict = Depends(require_admin)):
    snapshot = get_market_snapshot()
    return {
        "snapshot": snapshot,
        "supported_assets": sorted(PRICES.keys()),
        "execution_mode": "simulation_only",
        "notice": "Reference prices may be live, cached, or simulated. All platform trades are simulated.",
    }


@router.get("/audit-logs")
def audit_logs(search: str = "", limit: int = 50, offset: int = 0,
               admin: dict = Depends(require_admin)):
    _page(limit, offset)
    op = _operator()
    term = f"%{search.strip()}%"
    with get_connection() as connection:
        rows = connection.execute(
            f"""SELECT l.id, l.action, l.target_type, l.target_id, l.details_json,
                       l.created_at, a.email AS admin_email
                FROM admin_audit_logs l
                LEFT JOIN admin_users a ON a.id = l.actor_admin_id
                WHERE (l.action {op} ? OR COALESCE(a.email, '') {op} ?)
                ORDER BY l.id DESC LIMIT ? OFFSET ?""",
            (term, term, limit, offset),
        ).fetchall()
        total = connection.execute(
            f"""SELECT COUNT(*) AS total FROM admin_audit_logs l
                LEFT JOIN admin_users a ON a.id = l.actor_admin_id
                WHERE (l.action {op} ? OR COALESCE(a.email, '') {op} ?)""",
            (term, term),
        ).fetchone()["total"]
    return {"logs": [dict(row) for row in rows], "total": total,
            "limit": limit, "offset": offset, "immutable": True}


@router.get("/system-health")
def system_health(admin: dict = Depends(require_admin)):
    status = {"api": "healthy", "database_backend": database_backend(),
              "trading_mode": "simulation_only", "market": "unknown"}
    try:
        with get_connection() as connection:
            connection.execute("SELECT 1").fetchone()
        status["database"] = "connected"
    except Exception:
        status["database"] = "unavailable"
    try:
        status["market"] = get_market_snapshot().get("mode", "available")
    except Exception:
        status["market"] = "unavailable"
    return status
