"""Просмотр записей журнала с проверкой прав доступа."""

from datetime import datetime

from flask import Blueprint, request
from sqlalchemy import String, cast, func, select

from ..db import get_session
from ..pagination import event_page, positive_int
from ..users.models import User
from .models import AuditLog

bp = Blueprint("audit", __name__, url_prefix="/api/v1/audit")


@bp.get("/alerts")
def alert_history():
    raw = request.args.get("alert_id")
    if raw is not None and (not raw.isascii() or not raw.isdecimal() or len(raw) > 19
                            or not 1 <= int(raw) <= 9_223_372_036_854_775_807):
        return {"error": "Некорректный номер тревоги"}, 400
    alert_id = int(raw) if raw is not None else None
    query = (select(cast(AuditLog.entity_id, String).label("alert_id"), AuditLog.action,
                    AuditLog.user_id, User.full_name.label("author_name"), AuditLog.created_at,
                    AuditLog.details["request_id"].as_integer().label("request_id"))
             .outerjoin(User, User.id == AuditLog.user_id)
             .where(AuditLog.entity_type == "alert")
             .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()))
    if alert_id is not None:
        query = query.where(AuditLog.entity_id == alert_id)
    return event_page(query, AuditLog.entity_id)


def request_audit_page(query):
    try:
        page = positive_int("page", default=1)
        per_page = positive_int("per_page", default=20, maximum=100)
    except ValueError as error:
        return {"error": str(error)}, 400
    rows = get_session().execute(
        query.offset((page - 1) * per_page).limit(per_page + 1)
    ).mappings().all()
    items = [
        {key: value.isoformat() if isinstance(value, datetime) else value
         for key, value in row.items()}
        for row in rows[:per_page]
    ]
    return {"items": items, "page": page, "per_page": per_page, "has_more": len(rows) > per_page}


@bp.get("/requests")
def request_history():
    raw = request.args.get("request_id")
    if raw is not None and (not raw.isascii() or not raw.isdecimal() or len(raw) > 19
                            or not 1 <= int(raw) <= 9_223_372_036_854_775_807):
        return {"error": "Некорректный номер заявки"}, 400
    request_id = int(raw) if raw is not None else None
    query = (
        select(
            AuditLog.entity_id.label("request_id"), AuditLog.action, AuditLog.user_id,
            func.coalesce(User.full_name, "Система").label("author_name"),
            AuditLog.created_at, AuditLog.details,
        )
        .outerjoin(User, User.id == AuditLog.user_id)
        .where(AuditLog.entity_type == "access_request")
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    )
    if request_id is not None:
        query = query.where(AuditLog.entity_id == request_id)
    return request_audit_page(query)
