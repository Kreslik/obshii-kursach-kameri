"""Publish contract-compliant camera status and heartbeat test events."""

import argparse
import json
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from confluent_kafka import Consumer, Producer, TopicPartition
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.catalog.models import EdgeNode
from app.db import get_database_url, load_models


def registered_node(node_id):
    load_models()
    engine = create_engine(get_database_url())
    try:
        with Session(engine) as session:
            return session.scalar(select(EdgeNode.id).where(EdgeNode.id == node_id)) is not None
    finally:
        engine.dispose()


def publish_phase(phase, node_id, unknown_node):
    """Publish the selected phase and return coordinates after consumer commit."""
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

    def status(node, is_active, *, when=at, copies=1):
        data = {
            "event_id": str(uuid4()), "node_id": node, "camera_id": 1,
            "time": when.isoformat(), "is_active": is_active,
        }
        for _ in range(copies):
            producer.produce(status_topic, key=f"{node}:1", value=json.dumps(data), on_delivery=delivered)

    def heartbeat(node, when=at):
        data = {"node_id": node, "time": when.isoformat()}
        producer.produce(heartbeat_topic, key=str(node), value=json.dumps(data), on_delivery=delivered)

    if phase == "discover":
        status(node_id, True)
    elif phase == "identify":
        heartbeat(node_id)
    elif phase == "link":
        status(node_id, True)
    elif phase == "offline":
        status(node_id, False, copies=2)
        status(node_id, True, when=at - timedelta(days=1))
        heartbeat(node_id, when=at - timedelta(days=1))
    elif phase == "online":
        status(node_id, True)
    else:
        status(unknown_node, True)
        heartbeat(unknown_node)

    if producer.flush(20) or errors:
        raise RuntimeError(f"Kafka delivery failed: {errors}")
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
        raise RuntimeError(f"Consumer did not commit target offsets {goals}")
    finally:
        observer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("discover", "identify", "link", "offline", "online", "invalid"))
    parser.add_argument("node_id", type=int, help="Registered node ID")
    parser.add_argument("--unknown-node", type=int, default=2147483647,
                        help="Unregistered node ID used by the invalid phase")
    args = parser.parse_args()
    if args.phase != "invalid" and not registered_node(args.node_id):
        parser.error("The node must be created in the central catalog before publishing events")
    if args.phase == "invalid" and registered_node(args.unknown_node):
        parser.error("--unknown-node must not exist in the central catalog")
    print(json.dumps(publish_phase(**vars(args))))
