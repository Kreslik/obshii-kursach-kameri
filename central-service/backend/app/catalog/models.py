"""Справочники подстанций, узлов, камер и видов работ."""

from __future__ import annotations

from datetime import datetime

from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, ForeignKeyConstraint, SmallInteger, UniqueConstraint, func, true
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base


class Substation(Base):
    __tablename__ = "substations"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    address: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=true())

    edge_nodes: Mapped[list[EdgeNode]] = relationship(back_populates="substation")


class EdgeNode(Base):
    __tablename__ = "edge_nodes"
    __table_args__ = (
        UniqueConstraint("substation_id", "name", name="uq_edge_nodes_station_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, server_default=func.next_edge_node_id())
    substation_id: Mapped[int] = mapped_column(ForeignKey("substations.id"))
    name: Mapped[str]
    api_key_hash: Mapped[str | None]
    status: Mapped[str] = mapped_column(
        Enum("online", "offline", name="node_status"), server_default="offline"
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(server_default=true())

    substation: Mapped[Substation] = relationship(back_populates="edge_nodes")
    cameras: Mapped[list[Camera]] = relationship(back_populates="node")


class Camera(Base):
    __tablename__ = "cameras"
    __table_args__ = (
        CheckConstraint("camera_id > 0", name="ck_cameras_local_id_positive"),
    )

    node_id: Mapped[int] = mapped_column(ForeignKey("edge_nodes.id"), primary_key=True)
    camera_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    rtsp_url: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=true())
    last_frame_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    node: Mapped[EdgeNode] = relationship(back_populates="cameras")


class CameraLog(Base):
    __tablename__ = "camera_log"
    __table_args__ = (
        ForeignKeyConstraint(
            ["node_id", "camera_id"], ["cameras.node_id", "cameras.camera_id"],
            name="fk_camera_log_camera",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    node_id: Mapped[int] = mapped_column(ForeignKey("edge_nodes.id"))
    camera_id: Mapped[int]
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool]


class RequestType(Base):
    __tablename__ = "request_types"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
