"""Решение по впервые принятой детекции в транзакции consumer."""

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from ..access_requests.models import AccessRequest
from ..audit.models import AuditLog
from ..detections.models import Detection
from ..node_events.schemas import InvalidEvent
from .models import Alert


def decide_alert(session: Session, detection: Detection, zone_crossed: bool, node_id: int | None) -> Alert | None:
    if not zone_crossed:
        return
    expired_request = exists(select(AuditLog.id).where(
        AuditLog.entity_type == "access_request",
        AuditLog.entity_id == AccessRequest.id,
        AuditLog.action == "access_request.auto_closed",
    ))
    request_id = session.scalar(
        select(AccessRequest.id).where(
            AccessRequest.substation_id == detection.substation_id,
            AccessRequest.deleted_at.is_(None),
            AccessRequest.valid_from <= detection.detected_at,
            AccessRequest.valid_to >= detection.detected_at,
            # Закрытая по расписанию заявка продолжает подтверждать события,
            # которые произошли до valid_to и были доставлены позднее.
            or_(
                AccessRequest.status == "active",
                and_(AccessRequest.status == "closed", expired_request),
            ),
        )
        .order_by(AccessRequest.valid_from.desc(), AccessRequest.id)
        .limit(1)
        .with_for_update(read=True)
    )
    if request_id is not None:
        detection.matched_request_id = request_id
        return
    if node_id is None:
        raise InvalidEvent(f"Камера {detection.substation_id}:{detection.camera_id} не назначена узлу для тревоги")
    alert = Alert(detection_id=detection.id, substation_id=detection.substation_id,
                  node_id=node_id, status="new")
    session.add(alert)
    session.flush()
    return alert
