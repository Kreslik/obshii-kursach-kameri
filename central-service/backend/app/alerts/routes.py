"""Лента и атомарная обработка тревог диспетчером."""

import json
from datetime import datetime, time, timezone

from flask import Blueprint, Response, current_app, g, request
from redis.exceptions import RedisError
from sqlalchemy import String, and_, cast, exists, or_, select

from ..access_requests.models import AccessRequest
from ..access_requests.routes import MOSCOW, date_filter
from ..audit.models import AuditLog
from ..catalog.models import Camera, EdgeNode, RequestType, Substation
from ..db import get_session
from ..detections.models import Detection
from ..pagination import event_page, positive_int
from ..realtime import ALERT_CHANNEL
from ..storage.frames import FrameNotFound, InvalidFrame, StorageUnavailable, read_frame
from ..users.models import User
from .models import Alert

bp = Blueprint("alerts", __name__, url_prefix="/api/v1/alerts")
STATUSES = ("new", "confirmed", "false_positive", "linked")


def alert_query():
    manual = (select(AuditLog.details["request_id"].as_integer())
              .where(AuditLog.entity_type == "alert", AuditLog.entity_id == Alert.id,
                     AuditLog.action == "alert.linked")
              .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1).scalar_subquery())
    return (select(cast(Alert.id, String).label("id"), Alert.status, Alert.processed_at,
                   Alert.processed_by, User.full_name.label("processor_name"),
                   cast(Alert.detection_id, String).label("detection_id"),
                   EdgeNode.substation_id, Substation.name.label("substation_name"),
                   Detection.detected_at, Detection.received_at, Detection.node_id, Detection.camera_id,
                   Detection.matched_request_id, Camera.name.label("camera_name"),
                   manual.label("linked_request_id"))
            .select_from(Alert).join(Alert.detection).join(Detection.camera).join(Detection.node)
            .join(EdgeNode.substation).outerjoin(User, User.id == Alert.processed_by))


def serialize(row):
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()}


def current_alert(session, alert_id):
    row = session.execute(alert_query().where(Alert.id == alert_id)).mappings().one_or_none()
    return serialize(row) if row else None


def eligible_requests(detection, station_id):
    auto_closed = exists(select(AuditLog.id).where(
        AuditLog.entity_type == "access_request", AuditLog.entity_id == AccessRequest.id,
        AuditLog.action == "access_request.auto_closed"))
    return (select(AccessRequest).where(
        AccessRequest.substation_id == station_id, AccessRequest.deleted_at.is_(None),
        AccessRequest.valid_from <= detection.detected_at, AccessRequest.valid_to >= detection.detected_at,
        or_(AccessRequest.status == "active", and_(AccessRequest.status == "closed", auto_closed))))


@bp.get("")
def list_alerts():
    query = alert_query().order_by(Detection.received_at.desc(), Alert.id.desc())
    try:
        node = positive_int("node_id")
        camera = positive_int("camera_id")
        start, end = date_filter("date_from"), date_filter("date_to")
        if (node is None) != (camera is None):
            raise ValueError("Укажите node_id и camera_id вместе")
        if start and end and start > end:
            raise ValueError("Дата окончания фильтра раньше даты начала")
    except ValueError as error:
        return {"error": str(error)}, 400
    status = request.args.get("status")
    if status is not None and status not in STATUSES:
        return {"error": "Неизвестный статус тревоги"}, 400
    if status:
        query = query.where(Alert.status == status)
    if node is not None:
        query = query.where(Detection.node_id == node, Detection.camera_id == camera)
    if start:
        query = query.where(Detection.detected_at >= datetime.combine(start, time.min, MOSCOW))
    if end:
        query = query.where(Detection.detected_at <= datetime.combine(end, time.max, MOSCOW))
    search = request.args.get("q", "").strip()
    if "\x00" in search:
        return {"error": "Некорректный текст поиска"}, 400
    if search:
        query = query.where(or_(cast(Alert.id, String).icontains(search, autoescape=True),
                                cast(Alert.detection_id, String).icontains(search, autoescape=True),
                                Substation.name.icontains(search, autoescape=True),
                                Camera.name.icontains(search, autoescape=True)))
    return event_page(query, EdgeNode.substation_id)


@bp.get("/<int:alert_id>")
def get_alert(alert_id):
    if alert_id > 9_223_372_036_854_775_807:
        return {"error": "Тревога не найдена."}, 404
    alert = current_alert(get_session(), alert_id)
    return alert if alert else ({"error": "Тревога не найдена."}, 404)


@bp.get("/<int:alert_id>/frame")
def alert_frame(alert_id):
    if alert_id > 9_223_372_036_854_775_807:
        return {"error": "Тревога не найдена."}, 404
    session = get_session()
    row = session.execute(select(Detection.file).select_from(Alert)
                          .join(Detection, Alert.detection_id == Detection.id)
                          .where(Alert.id == alert_id)).one_or_none()
    if row is None:
        return {"error": "Тревога не найдена."}, 404
    if not row.file or not row.file.strip():
        return "", 204
    try:
        data, content_type = read_frame(row.file)
    except FrameNotFound:
        return {"error": "Снимок пока недоступен."}, 404
    except (StorageUnavailable, InvalidFrame):
        current_app.logger.warning("Снимок тревоги %s недоступен", alert_id)
        return {"error": "Снимок временно недоступен."}, 503
    response = Response(data, mimetype=content_type)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


@bp.get("/<int:alert_id>/requests")
def candidates(alert_id):
    if alert_id > 9_223_372_036_854_775_807:
        return {"error": "Тревога не найдена."}, 404
    session = get_session()
    alert = session.get(Alert, alert_id)
    if alert is None:
        return {"error": "Тревога не найдена."}, 404
    station_id = session.scalar(select(EdgeNode.substation_id).where(EdgeNode.id == alert.detection.node_id))
    query = (select(AccessRequest.id, AccessRequest.responsible, AccessRequest.valid_from,
                    AccessRequest.valid_to, AccessRequest.status, RequestType.name.label("request_type_name"))
             .join(RequestType, RequestType.id == AccessRequest.type_id)
             .where(AccessRequest.id.in_(eligible_requests(alert.detection, station_id).with_only_columns(AccessRequest.id)))
             .order_by(AccessRequest.valid_from.desc(), AccessRequest.id))
    return event_page(query, AccessRequest.substation_id)


@bp.post("/<int:alert_id>/decision")
def decide(alert_id):
    if alert_id > 9_223_372_036_854_775_807:
        return {"error": "Тревога не найдена."}, 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) - {"action", "request_id"}:
        return {"error": "Проверьте поля решения."}, 400
    action = data.get("action")
    target = {"confirm": "confirmed", "false_positive": "false_positive", "link": "linked"}.get(action)
    request_id = data.get("request_id")
    if target is None or (action == "link" and (type(request_id) is not int or not 1 <= request_id <= 2147483647)) or (action != "link" and "request_id" in data):
        return {"error": "Укажите допустимое действие и заявку."}, 400
    session = get_session()
    alert = session.scalar(select(Alert).where(Alert.id == alert_id).with_for_update())
    if alert is None:
        return {"error": "Тревога не найдена."}, 404
    current = current_alert(session, alert_id)
    if alert.status != "new":
        if alert.status == target and (target != "linked" or current["linked_request_id"] == request_id):
            session.rollback()
            return current
        session.rollback()
        return {"error": "Тревога уже обработана другим решением.", "alert": current}, 409
    station_id = session.scalar(select(EdgeNode.substation_id).where(EdgeNode.id == alert.detection.node_id))
    if action == "link":
        candidate = session.scalar(eligible_requests(alert.detection, station_id)
                                   .where(AccessRequest.id == request_id).with_for_update(of=AccessRequest))
        if candidate is None:
            session.rollback()
            return {"error": "Заявка недоступна или не подходит для времени и подстанции детекции."}, 400
    now = datetime.now(timezone.utc)
    alert.status, alert.processed_by, alert.processed_at = target, g.operator.id, now
    session.add(AuditLog(user_id=g.operator.id, action="alert." + target, entity_type="alert",
                         entity_id=alert.id, details={"request_id": request_id} if request_id else {}, created_at=now))
    session.commit()
    result = current_alert(session, alert_id)
    try:
        current_app.extensions["redis"].publish(ALERT_CHANNEL, json.dumps({"type": "update", "substation_id": station_id}))
    except (RedisError, AttributeError):
        current_app.logger.warning("Не удалось опубликовать обновление тревоги")
    return result
