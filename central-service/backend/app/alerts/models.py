"""Тревоги центрального сервиса и решения диспетчеров."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base

if TYPE_CHECKING:
    from ..detections.models import Detection
    from ..users.models import User


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        UniqueConstraint("detection_id", name="uq_alerts_detection_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    detection_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("detections.id"))
    processed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(
        Enum("new", "confirmed", "false_positive", "linked", name="alert_status"),
        server_default="new",
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    detection: Mapped[Detection] = relationship()
    processor: Mapped[User | None] = relationship()
