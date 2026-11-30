"""Публикация двух детекций для заявки, заранее созданной диспетчером в UI."""

import json
import os
import sys
from datetime import timedelta
from uuid import uuid4

from confluent_kafka import Producer
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access_requests.models import AccessRequest
from app.catalog.models import Camera
from app.db import get_database_url, load_models


def load_scenario(session, request_id):
    with session.begin():
        access_request = session.scalar(select(AccessRequest).where(
            AccessRequest.id == request_id,
            AccessRequest.deleted_at.is_(None),
        ))
        if access_request is None:
            raise ValueError(f"Заявка №{request_id} не найдена или удалена.")
        if access_request.status != "active":
            raise ValueError(f"Заявка №{request_id} должна быть активна перед тестом.")
        camera = session.scalar(
            select(Camera)
            .where(
                Camera.substation_id == access_request.substation_id,
                Camera.node_id.is_not(None),
            )
            .order_by(Camera.camera_id)
            .limit(1)
        )
        if camera is None:
            raise ValueError("На подстанции заявки нет камеры, назначенной узлу.")
        station_id = access_request.substation_id
        camera_id = camera.camera_id
        detected_inside = access_request.valid_from + (access_request.valid_to - access_request.valid_from) / 2
        detected_after = access_request.valid_to + timedelta(seconds=1)
        request_number = access_request.id
    return station_id, camera_id, detected_inside, detected_after, request_number


def main(request_id):
    load_models()
    with Session(create_engine(get_database_url())) as session:
        station, camera, inside, after, request_number = load_scenario(session, request_id)

    producer = Producer({
        "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
        "acks": "all",
        "message.timeout.ms": 15000,
    })
    errors = []

    def delivered(error, _message):
        if error:
            errors.append(str(error))

    def event(detected_at):
        return {
            "id": str(uuid4()),
            "camera_id": camera,
            "zone_id": None,
            "detected_time": detected_at.isoformat(),
            "person_count": 1,
            "confidence": 0.97,
            "is_alert": True,
            "file": "demo/entry.jpg",
            "Sender": station,
        }

    first = event(inside)
    second = event(after)
    key = f"{station}:{camera}"
    topic = os.environ["KAFKA_DETECTIONS_TOPIC"]
    for body in (first, second):
        producer.produce(topic, key=key, value=json.dumps(body).encode(), on_delivery=delivered)
    if producer.flush(20) or errors:
        raise RuntimeError(f"Брокер не подтвердил все события: {errors}")

    print(f"Заявка №{request_number}, камера {station}:{camera}.")
    print(f"Детекция {first['id']} в периоде заявки: {inside.isoformat()}.")
    print(f"Детекция {second['id']} после окончания: {after.isoformat()}.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isascii() or not sys.argv[1].isdecimal():
        sys.exit("Передайте числовой ID заявки из карточки.")
    try:
        main(int(sys.argv[1]))
    except ValueError as error:
        sys.exit(str(error))
