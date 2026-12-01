"""Справочники для входящих сообщений. Все изменения выполняются в транзакции события."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..node_events.schemas import InvalidEvent
from .models import EdgeNode


def registered_node(session: Session, node_id: int, station_id: int | None) -> EdgeNode:
    # FOR NO KEY UPDATE сериализует heartbeat и разрешает ссылки на узел
    # из параллельных транзакций детекций и тревог.
    node = session.get(EdgeNode, node_id, with_for_update={"key_share": True})
    if node is None:
        raise InvalidEvent(f"Неизвестный node_id: {node_id}. Создайте узел в центре")
    if station_id is not None and node.substation_id != station_id:
        raise InvalidEvent(f"Узел {node_id} относится к другой подстанции")
    return node
