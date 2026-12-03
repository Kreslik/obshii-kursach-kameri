"""Kafka message validation for the central service."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID


class InvalidEvent(ValueError):
    """The message does not conform to the wire contract or catalog."""

    def __init__(
        self,
        message: str,
        *,
        event_id: UUID | None = None,
        event: CameraStatus | CameraDetection | None = None,
        kafka_key: bytes | None = None,
        expected_key: bytes | None = None,
        uuid_conflict: bool = False,
    ) -> None:
        super().__init__(message)
        self.event_id = event_id
        self.event = event
        self.kafka_key = kafka_key
        self.expected_key = expected_key
        self.uuid_conflict = uuid_conflict


@dataclass(frozen=True)
class CameraStatus:
    event_id: UUID
    node_id: int
    camera_id: int
    time: datetime
    is_active: bool


@dataclass(frozen=True)
class CameraDetection:
    event_id: UUID
    node_id: int
    camera_id: int
    detected_time: datetime
    people_count: int
    confidence: float
    is_alert: bool
    file: str | None


LEGACY_EVENT_FIELDS = {
    "id": "event_id",
    "Sender": "node_id",
    "Camera_id": "camera_id",
    "Time": "time",
    "Viable": "is_active",
    "person_count": "people_count",
    "zone_id": "no ROI field is supported",
}


def positive_int(data: dict, field: str, maximum: int = 2_147_483_647) -> int:
    value = data.get(field)
    if type(value) is not int or not 1 <= value <= maximum:
        raise InvalidEvent(f"{field}: expected an integer from 1 to {maximum}")
    return value


def boolean(data: dict, field: str) -> bool:
    value = data.get(field)
    if type(value) is not bool:
        raise InvalidEvent(f"{field}: expected true or false")
    return value


def timestamp(data: dict, field: str) -> datetime:
    try:
        value = data.get(field)
        if not isinstance(value, str):
            raise ValueError
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError
        return instant.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise InvalidEvent(f"{field}: expected an ISO 8601 timestamp with timezone") from None


def json_object(value: bytes | None) -> dict:
    try:
        data = json.loads((value or b"").decode("utf-8"))
    except (ValueError, RecursionError):
        raise InvalidEvent("expected JSON encoded as UTF-8") from None
    if not isinstance(data, dict):
        raise InvalidEvent("expected a JSON object")
    return data


def event_uuid(data: dict) -> UUID:
    value = data.get("event_id")
    if not isinstance(value, str):
        raise InvalidEvent("event_id: expected a UUID string")
    try:
        parsed = UUID(value)
    except ValueError:
        raise InvalidEvent("event_id: expected a UUID string") from None
    if str(parsed) != value:
        raise InvalidEvent(
            "event_id: expected canonical lowercase UUID format",
            event_id=parsed,
        )
    return parsed


def decode_heartbeat(key: bytes | None, value: bytes | None) -> tuple[int, datetime]:
    data = json_object(value)
    if "Sender" in data or "Time" in data:
        raise InvalidEvent("Sender and Time are legacy heartbeat fields; use node_id and time")
    node_id = positive_int(data, "node_id")
    if key != str(node_id).encode("ascii"):
        raise InvalidEvent("Kafka key must equal node_id")
    return node_id, timestamp(data, "time")


def decode_event(key: bytes | None, value: bytes | None, *, status: bool) -> CameraStatus | CameraDetection:
    data = json_object(value)
    candidate_id = data.get("event_id")
    event_id = None
    if isinstance(candidate_id, str):
        try:
            event_id = UUID(candidate_id)
        except ValueError:
            pass
    for legacy, canonical in LEGACY_EVENT_FIELDS.items():
        if legacy in data:
            raise InvalidEvent(f"{legacy} is a legacy field; use {canonical}", event_id=event_id)
    try:
        event_id = event_uuid(data)
        return _decode_event(data, key, status=status, event_id=event_id)
    except InvalidEvent as exc:
        if exc.event_id is None:
            exc.event_id = event_id
        if exc.kafka_key is None:
            exc.kafka_key = key
        if exc.expected_key is None:
            try:
                node_id = positive_int(data, "node_id")
                camera_id = positive_int(data, "camera_id")
                exc.expected_key = f"{node_id}:{camera_id}".encode("ascii")
            except InvalidEvent:
                pass
        raise


def _decode_event(
    data: dict,
    key: bytes | None,
    *,
    status: bool,
    event_id: UUID,
) -> CameraStatus | CameraDetection:
    node_id = positive_int(data, "node_id")
    camera_id = positive_int(data, "camera_id")
    expected_key = f"{node_id}:{camera_id}".encode("ascii")

    if status:
        event = CameraStatus(
            event_id=event_id,
            node_id=node_id,
            camera_id=camera_id,
            time=timestamp(data, "time"),
            is_active=boolean(data, "is_active"),
        )
        if key != expected_key:
            raise InvalidEvent(
                "Kafka key must equal node_id:camera_id",
                event_id=event_id,
                event=event,
                kafka_key=key,
                expected_key=expected_key,
            )
        return event

    if key != expected_key:
        raise InvalidEvent(
            "Kafka key must equal node_id:camera_id",
            event_id=event_id,
            kafka_key=key,
            expected_key=expected_key,
        )

    confidence = data.get("confidence")
    if type(confidence) not in (float, int) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise InvalidEvent("confidence: expected a finite number from 0 to 1")
    file = data.get("file")
    if "file" not in data or (file is not None and
                              (not isinstance(file, str) or not file.strip() or "\x00" in file)):
        raise InvalidEvent("file: expected null or a non-empty UTF-8 object key")
    try:
        if file is not None:
            file.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidEvent("file: invalid Unicode") from None
    return CameraDetection(
        event_id=event_id,
        node_id=node_id,
        camera_id=camera_id,
        detected_time=timestamp(data, "detected_time"),
        people_count=positive_int(data, "people_count", 32767),
        confidence=float(confidence),
        is_alert=boolean(data, "is_alert"),
        file=file,
    )
