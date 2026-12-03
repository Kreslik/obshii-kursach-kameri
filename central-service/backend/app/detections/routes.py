"""Детекции и фактически сохранённые связи с заявками и тревогами."""

from flask import Blueprint, Response, current_app
from sqlalchemy import String, cast, select

from ..alerts.models import Alert
from ..catalog.models import Camera, EdgeNode, Substation
from ..db import get_session
from ..pagination import event_page
from ..storage.frames import FrameNotFound, InvalidFrame, StorageUnavailable, read_frame
from .models import Detection

bp = Blueprint("detections", __name__, url_prefix="/api/v1/detections")


@bp.get("")
def list_detections():
    query = (
        select(
            cast(Detection.id, String).label("id"), Detection.detected_at,
            Detection.node_id, EdgeNode.substation_id, Substation.name.label("substation_name"),
            Detection.camera_id, Camera.name.label("camera_name"),
            Detection.matched_request_id, cast(Alert.id, String).label("alert_id"),
            (Detection.file != "").label("has_frame"),
        )
        .select_from(Detection)
        .join(Detection.camera)
        .join(Detection.node)
        .join(EdgeNode.substation)
        .outerjoin(Alert, Alert.detection_id == Detection.id)
        .order_by(Detection.detected_at.desc(), Detection.id.desc())
    )
    return event_page(query, EdgeNode.substation_id)


@bp.get("/<uuid:detection_id>/frame")
def detection_frame(detection_id):
    file_key = get_session().scalar(select(Detection.file).where(Detection.id == detection_id))
    if file_key is None:
        return {"error": "Детекция не найдена."}, 404
    if not file_key.strip():
        return "", 204
    try:
        data, content_type = read_frame(file_key)
    except FrameNotFound:
        return {"error": "Снимок пока недоступен."}, 404
    except (StorageUnavailable, InvalidFrame):
        current_app.logger.warning("Снимок детекции %s недоступен", detection_id)
        return {"error": "Снимок временно недоступен."}, 503
    response = Response(data, mimetype=content_type)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
