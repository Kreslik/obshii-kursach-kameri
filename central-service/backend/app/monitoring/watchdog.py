"""Перевод узлов с просроченным heartbeat в offline без аудита переходов."""

from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..catalog.models import EdgeNode


# Узел шлёт heartbeat каждые 10–15 секунд; ждём три максимальных интервала.
HEARTBEAT_TIMEOUT = timedelta(seconds=45)


def mark_stale_nodes_offline(
    session: Session,
    *,
    now: datetime,
    timeout: timedelta = HEARTBEAT_TIMEOUT,
) -> set[int]:
    """Помечает просрочившие узлы offline и возвращает их подстанции.

    ``now`` и ``timeout`` передаются явно, чтобы тестировать границу без ожидания.
    Функция обновляет только текущее состояние для интерфейса и не пишет в audit_log.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must include a timezone")
    if timeout <= timedelta(0):
        raise ValueError("timeout must be positive")

    stale_before = now - timeout
    result = session.scalars(
        update(EdgeNode)
        .where(
            EdgeNode.status == "online",
            EdgeNode.last_heartbeat_at.is_not(None),
            EdgeNode.last_heartbeat_at <= stale_before,
        )
        .values(status="offline")
        .returning(EdgeNode.substation_id)
    )
    return set(result.all())
