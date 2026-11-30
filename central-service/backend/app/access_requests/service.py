"""Состояния и журналирование заявок на доступ."""

from datetime import datetime, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..audit.models import AuditLog
from .models import AccessRequest


def request_values(item: AccessRequest) -> dict:
    return {
        "substation_id": item.substation_id,
        "type_id": item.type_id,
        "responsible": item.responsible,
        "people_count": item.people_count,
        "valid_from": item.valid_from.isoformat(),
        "valid_to": item.valid_to.isoformat(),
        "status": item.status,
        "admin_comment": item.admin_comment,
    }


def add_audit(session: Session, item: AccessRequest, action: str, user_id: int | None,
              ip_address: str | None, details: dict) -> None:
    session.add(AuditLog(
        user_id=user_id,
        ip_address=ip_address,
        action=f"access_request.{action}",
        entity_type="access_request",
        entity_id=item.id,
        details=details,
    ))


def transition(session: Session, item: AccessRequest, new_status: str, *, action: str,
               user_id: int | None = None, ip_address: str | None = None) -> None:
    previous_status = item.status
    item.status = new_status
    item.updated_at = datetime.now(timezone.utc)
    add_audit(session, item, action, user_id, ip_address, {
        "previous_status": previous_status,
        "new_status": new_status,
    })


def advance_request(session: Session, item: AccessRequest, now: datetime) -> bool:
    """Применить наступивший плановый переход у уже заблокированной заявки."""
    if item.deleted_at is not None:
        return False
    if item.status == "pending":
        if now > item.valid_to:
            transition(session, item, "closed", action="auto_closed")
            return True
        if now >= item.valid_from:
            transition(session, item, "active", action="auto_activated")
            return True
    elif item.status == "active" and now > item.valid_to:
        transition(session, item, "closed", action="auto_closed")
        return True
    return False


def advance_due_requests(session: Session, now: datetime | None = None) -> list[int]:
    """Обновить все просроченные плановые статусы и вернуть подстанции с изменениями."""
    now = now or datetime.now(timezone.utc)
    rows = session.scalars(
        select(AccessRequest)
        .where(
            AccessRequest.deleted_at.is_(None),
            or_(
                and_(AccessRequest.status == "pending", AccessRequest.valid_from <= now),
                and_(AccessRequest.status == "active", AccessRequest.valid_to < now),
            ),
        )
        .order_by(AccessRequest.id)
        .with_for_update(skip_locked=True)
    ).all()
    changed_stations = set()
    for item in rows:
        if advance_request(session, item, now):
            changed_stations.add(item.substation_id)
    return sorted(changed_stations)
