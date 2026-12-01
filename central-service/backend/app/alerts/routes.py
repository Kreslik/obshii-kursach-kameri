"""Лента, фильтры, карточка и действия диспетчера по тревоге."""

from flask import Blueprint
from sqlalchemy import String, cast, select

from ..catalog.models import Camera, EdgeNode, Substation
from ..detections.models import Detection
from ..pagination import event_page
from .models import Alert

bp = Blueprint("alerts", __name__, url_prefix="/api/v1/alerts")


@bp.get("")
def list_alerts():
    query = (
        select(
            cast(Alert.id, String).label("id"), Alert.status, Alert.processed_at,
            cast(Alert.detection_id, String).label("detection_id"),
            EdgeNode.substation_id, Substation.name.label("substation_name"),
            Detection.detected_at, Detection.node_id, Detection.camera_id, Detection.matched_request_id,
            Camera.name.label("camera_name"),
        )
        .select_from(Alert)
        .join(Alert.detection)
        .join(Detection.camera)
        .join(Detection.node)
        .join(EdgeNode.substation)
        .order_by(Detection.received_at.desc(), Alert.id.desc())
    )
    return event_page(query, EdgeNode.substation_id)
