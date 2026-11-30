"""Монотонное обновление времени связи конкретного узла."""

from datetime import datetime

from sqlalchemy.orm import Session

from ..catalog.registration import registered_node


def record_heartbeat(session: Session, node_id: int, sent_at: datetime, station_id: int | None = None) -> int | None:
    node = registered_node(session, node_id, station_id)
    if node.last_heartbeat_at is None or sent_at > node.last_heartbeat_at:
        node.status = "online"
        node.last_heartbeat_at = sent_at
        return node.substation_id
    return None
