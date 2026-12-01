"""Управление подстанциями, узлами, камерами и типами заявок."""

import json

from flask import Blueprint, current_app, g, request
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import load_only, selectinload

from ..db import get_session
from ..realtime import ALERT_CHANNEL
from .models import Camera, EdgeNode, RequestType, Substation

bp = Blueprint("catalog", __name__, url_prefix="/api/v1/catalog")


@bp.before_request
def require_catalog_editor():
    if request.method in {"POST", "PATCH", "PUT", "DELETE"} and g.operator.role != "admin":
        return {"error": "Редактировать справочник может только администратор."}, 403


def catalog_fields(required, optional=()):
    """Принять только разрешённые строковые поля формы."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.keys() - set(required + optional):
        return None, ({"error": "Проверьте поля JSON-запроса."}, 400)
    fields = {}
    for field in required + optional:
        value = body.get(field)
        if value is None and field in optional:
            fields[field] = None
            continue
        if not isinstance(value, str) or "\x00" in value:
            return None, ({"error": "Введите текстовое значение.", "field": field}, 400)
        value = value.strip()
        if not value and field in required:
            return None, ({"error": "Заполните обязательное поле.", "field": field}, 400)
        if field in ("code", "name") and len(value) > 255:
            return None, ({"error": "Допускается до 255 символов.", "field": field}, 400)
        fields[field] = value or None
    return fields, None


def notify_equipment(station_id):
    try:
        current_app.extensions["redis"].publish(
            ALERT_CHANNEL, json.dumps({"type": "update", "substation_id": station_id}),
        )
    except RedisError:
        # Запись зафиксирована. Панель также сверяется с API по таймеру.
        current_app.logger.warning("Не удалось оповестить панель о подстанции %s", station_id, exc_info=True)


@bp.post("/substations")
def create_substation():
    fields, error = catalog_fields(("code", "name"), ("address",))
    if error:
        return error
    session = get_session()
    station_id = session.scalar(
        insert(Substation).values(**fields)
        .on_conflict_do_nothing(index_elements=[Substation.code]).returning(Substation.id)
    )
    if station_id is None:
        return {"field": "code", "error": "Подстанция с таким кодом уже существует."}, 409
    session.commit()
    # Варианты фильтра меняются и у тех, кто смотрит другую подстанцию.
    notify_equipment(None)
    return {"id": station_id, **fields}, 201


@bp.post("/substations/<int:substation_id>/nodes")
def create_node(substation_id):
    fields, error = catalog_fields(("name",))
    if error:
        return error
    if substation_id > 2_147_483_647:
        return {"error": "Подстанция не найдена."}, 404
    session = get_session()
    station = session.scalar(select(Substation.id).where(
        Substation.id == substation_id
    ).with_for_update(read=True, key_share=True))
    if station is None:
        return {"error": "Подстанция не найдена."}, 404
    node_id = session.scalar(
        insert(EdgeNode).values(substation_id=substation_id, name=fields["name"])
        .on_conflict_do_nothing(constraint="uq_edge_nodes_station_name")
        .returning(EdgeNode.id)
    )
    if node_id is None:
        return {"error": "На подстанции уже есть узел с таким названием.", "field": "name"}, 409
    session.commit()
    notify_equipment(substation_id)
    return {"substation_id": substation_id, "node_id": node_id, "name": fields["name"]}, 201


def rename_equipment(statement, station_column):
    fields, error = catalog_fields(("name",))
    if error:
        return error
    session = get_session()
    try:
        station_id = session.scalar(statement.values(**fields).returning(station_column))
        if station_id is None:
            return {"error": "Оборудование не найдено."}, 404
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if exc.orig.diag.constraint_name != "uq_edge_nodes_station_name":
            raise
        return {"error": "На подстанции уже есть узел с таким названием.", "field": "name"}, 409
    notify_equipment(station_id)
    return fields


@bp.patch("/nodes/<int:node_id>")
def rename_node(node_id):
    body = request.get_json(silent=True)
    if isinstance(body, dict) and "substation_id" in body:
        return {
            "error": "Нельзя изменить подстанцию узла после его создания.",
            "field": "substation_id",
        }, 409
    return rename_equipment(update(EdgeNode).where(EdgeNode.id == node_id), EdgeNode.substation_id)


def rename_camera_for_node(node_id, camera_id):
    fields, error = catalog_fields(("name",))
    if error:
        return error
    session = get_session()
    updated_node_id = session.scalar(
        update(Camera)
        .where(Camera.node_id == node_id, Camera.camera_id == camera_id)
        .values(**fields)
        .returning(Camera.node_id)
    )
    if updated_node_id is None:
        return {"error": "Оборудование не найдено."}, 404
    station_id = session.scalar(select(EdgeNode.substation_id).where(EdgeNode.id == updated_node_id))
    session.commit()
    notify_equipment(station_id)
    return {"node_id": node_id, "camera_id": camera_id, **fields}


@bp.patch("/nodes/<int:node_id>/cameras/<int:camera_id>")
def rename_camera(node_id, camera_id):
    return rename_camera_for_node(node_id, camera_id)


@bp.get("/equipment")
def equipment():
    query = select(Substation).order_by(Substation.id).options(
        selectinload(Substation.edge_nodes).options(
            load_only(EdgeNode.id, EdgeNode.name, EdgeNode.status, EdgeNode.last_heartbeat_at),
            selectinload(EdgeNode.cameras).load_only(
                Camera.node_id, Camera.camera_id, Camera.name, Camera.is_active
            ),
        ),
    )
    items = []
    for station in get_session().scalars(query):
        nodes = [
            {
                "id": node.id, "name": node.name, "status": node.status,
                "last_heartbeat_at": node.last_heartbeat_at.isoformat() if node.last_heartbeat_at else None,
            }
            for node in sorted(station.edge_nodes, key=lambda node: node.id)
        ]
        cameras = []
        for node in station.edge_nodes:
            cameras.extend(
                {
                    "camera_id": cam.camera_id,
                    "name": cam.name,
                    "is_active": cam.is_active,
                    "node_id": cam.node_id,
                }
                for cam in node.cameras
            )
        cameras.sort(key=lambda camera: (camera["node_id"], camera["camera_id"]))
        items.append({"id": station.id, "name": station.name, "nodes": nodes, "cameras": cameras})
    return {"items": items}


@bp.get("/request-types")
def request_types():
    items = get_session().execute(
        select(RequestType.id, RequestType.name).order_by(RequestType.name, RequestType.id)
    ).mappings().all()
    return {"items": [dict(item) for item in items]}
