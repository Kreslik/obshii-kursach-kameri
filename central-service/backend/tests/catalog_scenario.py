"""Публикация этапа проверки учёта оборудования на отдельном Compose-стенде."""

import argparse
import json
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from confluent_kafka import Consumer, Producer, TopicPartition


def publish_phase(phase, north, south, node_id, unknown_station):
    """Возвращает координаты сообщений после подтверждения offset группой центра."""
    at = datetime.now(UTC)
    status_topic = os.environ["KAFKA_STATUS_TOPIC"]
    heartbeat_topic = os.environ["KAFKA_HEARTBEAT_TOPIC"]
    bootstrap = os.environ["KAFKA_BOOTSTRAP_SERVERS"]
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all", "message.timeout.ms": 15000})
    deliveries, errors = [], []

    def delivered(error, message):
        if error:
            errors.append(str(error))
        else:
            deliveries.append(TopicPartition(message.topic(), message.partition(), message.offset()))

    def status(station, viable, *, node=None, when=at, copies=1):
        data = dict(id=str(uuid4()), Sender=station, Camera_id=1, Time=when.isoformat(), Viable=viable)
        if node is not None:
            data["node_id"] = node
        for _ in range(copies):
            producer.produce(status_topic, key=f"{station}:1", value=json.dumps(data), on_delivery=delivered)

    def heartbeat(station, node, when=at):
        data = dict(Sender=station, node_id=node, Time=when.isoformat())
        producer.produce(heartbeat_topic, key=str(node), value=json.dumps(data), on_delivery=delivered)

    if phase == "discover":
        status(north, True)
        status(south, False, node=node_id + 1)
    elif phase == "identify":
        heartbeat(north, node_id)
        heartbeat(south, node_id + 1)
    elif phase == "link":
        status(north, True, node=node_id)
    elif phase == "offline":
        status(north, False, node=node_id, copies=2)
        status(north, True, when=at - timedelta(days=1))
        heartbeat(north, node_id, when=at - timedelta(days=1))
    elif phase == "online":
        status(north, True, node=node_id)
    else:
        status(unknown_station, True)
        heartbeat(unknown_station, node_id + 2)

    if producer.flush(20) or errors:
        raise RuntimeError(f"Ошибка доставки в Kafka: {errors}")
    observer = Consumer({"bootstrap.servers": bootstrap, "group.id": os.environ["KAFKA_GROUP_ID"],
                         "enable.auto.commit": False})
    try:
        goals = {}
        for item in deliveries:
            key = (item.topic, item.partition)
            goals[key] = max(goals.get(key, 0), item.offset + 1)
        partitions = [TopicPartition(topic, part) for topic, part in goals]
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            positions = observer.committed(partitions, timeout=5)
            if all(item.offset >= goals[item.topic, item.partition] for item in positions):
                return {"phase": phase, "time": at.isoformat(), "messages": [
                    {"topic": item.topic, "partition": item.partition, "offset": item.offset} for item in deliveries
                ]}
            time.sleep(.25)
        raise RuntimeError(f"Consumer не подтвердил позиции {goals}")
    finally:
        observer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("discover", "identify", "link", "offline", "online", "invalid"))
    parser.add_argument("north", type=int, help="Sender первой новой подстанции")
    parser.add_argument("south", type=int, help="Sender второй новой подстанции")
    parser.add_argument("node_id", type=int, help="Первый из трёх свободных node_id")
    parser.add_argument("--unknown-station", type=int, default=2147483647, help="Несуществующий Sender для invalid")
    args = parser.parse_args()
    if args.north == args.south or args.unknown_station in (args.north, args.south):
        parser.error("Нужны две разные зарегистрированные подстанции и один неизвестный Sender")
    print(json.dumps(publish_phase(**vars(args))))
