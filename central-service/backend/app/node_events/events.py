"""Persist Kafka events and their processing result in one PostgreSQL transaction."""

from dataclasses import asdict
from datetime import UTC
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..audit.models import AuditLog
from ..alerts.service import decide_alert
from ..catalog.models import Camera, CameraLog
from ..catalog.registration import registered_node
from ..detections.models import Detection
from .schemas import CameraDetection, CameraStatus, InvalidEvent


def _key_text(key: bytes | None) -> str | None:
    if key is None:
        return None
    return key.decode("ascii", errors="backslashreplace")


def _camera_status_details(event: CameraStatus, kafka_key: bytes | None = None) -> dict:
    expected_key = f"{event.node_id}:{event.camera_id}".encode("ascii")
    return {
        "node_id": event.node_id,
        "camera_id": event.camera_id,
        "time": event.time.astimezone(UTC).isoformat(),
        "is_active": event.is_active,
        "kafka_key": _key_text(kafka_key if kafka_key is not None else expected_key),
    }


def store_camera_status(session: Session, event: CameraStatus) -> dict | None:
    node = registered_node(session, event.node_id, None)

    # A status event is also the first-seen registration signal for a camera.
    # Use an insert-on-conflict so concurrent first status events for the same
    # camera serialize on the composite primary key instead of racing to add it.
    inserted_camera_id = session.scalar(
        insert(Camera)
        .values(
            node_id=event.node_id,
            camera_id=event.camera_id,
            name=f"Камера {event.camera_id}",
            is_active=event.is_active,
            status_at=event.time,
        )
        .on_conflict_do_nothing(index_elements=[Camera.node_id, Camera.camera_id])
        .returning(Camera.camera_id)
    )
    camera_created = inserted_camera_id is not None
    camera = session.get(Camera, (event.node_id, event.camera_id), with_for_update=True)
    if camera is None:
        raise InvalidEvent(f"Could not register camera pair {event.node_id}:{event.camera_id}")

    session.add(CameraLog(
        id=event.event_id,
        node_id=event.node_id,
        camera_id=event.camera_id,
        time=event.time,
        is_active=event.is_active,
    ))
    session.flush()

    previous_active = camera.is_active
    newer = camera_created or camera.status_at is None or event.time > camera.status_at
    if newer:
        camera.is_active = event.is_active
        camera.status_at = event.time

    if not newer:
        return None
    notification = {"type": "update", "substation_id": node.substation_id}
    if camera_created:
        notification.update({
            "camera_id": event.camera_id,
            "node_id": event.node_id,
            "is_active": event.is_active,
        })
    elif newer and previous_active != event.is_active:
        notification.update({
            "camera_id": event.camera_id,
            "node_id": event.node_id,
            "previous_is_active": previous_active,
            "is_active": event.is_active,
        })
    return notification


def store_event(
    session: Session,
    event: CameraStatus | CameraDetection,
    kafka_key: bytes | None = None,
) -> dict | None:
    status = isinstance(event, CameraStatus)
    action = "camera.status" if status else "camera.detection"
    if status:
        expected_key = f"{event.node_id}:{event.camera_id}".encode("ascii")
        kafka_key = expected_key if kafka_key is None else kafka_key
        if kafka_key != expected_key:
            raise InvalidEvent(
                "Kafka key must equal node_id:camera_id",
                event_id=event.event_id,
                event=event,
                kafka_key=kafka_key,
                expected_key=expected_key,
            )
        details = _camera_status_details(event, kafka_key)
    else:
        details = asdict(event)
        details.pop("event_id")
        details["detected_time"] = details["detected_time"].isoformat()
    original = details.copy()
    if isinstance(event, CameraDetection):
        digest = sha256(json.dumps(details, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        details.pop("is_alert")
        details["payload_sha256"] = digest

    # This unique row is the event-processing marker. The caller keeps this
    # insert, the detection insert, and the request/alert decision in one
    # transaction, so a committed marker proves that decision already finished.
    audit_id = session.scalar(
        insert(AuditLog)
        .values(id=event.event_id, action=action, entity_type="camera", entity_id=event.camera_id,
                details=details)
        .on_conflict_do_nothing(index_elements=[AuditLog.id])
        .returning(AuditLog.id)
    )
    if audit_id is None:
        existing = session.execute(
            select(AuditLog.action, AuditLog.details).where(AuditLog.id == event.event_id)
        ).one_or_none()
        if existing is None:
            raise InvalidEvent(
                "event_id uniqueness conflict could not be resolved",
                event_id=event.event_id,
                event=event if status else None,
                kafka_key=kafka_key,
                expected_key=expected_key if status else None,
            )
        legacy_status_details = details.copy() if status else None
        if legacy_status_details is not None:
            # Earlier accepted status rows predate the explicit key snapshot;
            # their Kafka key was still validated against this same pair.
            legacy_status_details.pop("kafka_key", None)
        equivalent_details = (details, original)
        if legacy_status_details is not None:
            equivalent_details += (legacy_status_details,)
        if existing.action != action or existing.details not in equivalent_details:
            raise InvalidEvent(
                "event_id was already registered with different content"
                if status else "event_id was already registered with different data",
                event_id=event.event_id,
                event=event if status else None,
                kafka_key=kafka_key,
                expected_key=expected_key if status else None,
                uuid_conflict=status,
            )
        # A committed marker with identical content makes redelivery a no-op;
        # in particular, it must not re-run the time-sensitive request lookup.
        return None

    if isinstance(event, CameraStatus):
        try:
            return store_camera_status(session, event)
        except InvalidEvent as exc:
            exc.event_id = event.event_id
            exc.event = event
            exc.kafka_key = kafka_key
            exc.expected_key = expected_key
            raise

    node = registered_node(session, event.node_id, None)
    camera = session.get(Camera, (event.node_id, event.camera_id), with_for_update={"read": True})
    if camera is None:
        raise InvalidEvent(f"Unknown camera {event.node_id}:{event.camera_id}")
    detection = session.scalar(
        insert(Detection)
        .values(
            id=event.event_id,
            node_id=event.node_id,
            camera_id=event.camera_id,
            detected_at=event.detected_time,
            person_count=event.people_count,
            confidence=event.confidence,
            file=event.file if event.file is not None else "",
        )
        .on_conflict_do_nothing(index_elements=[Detection.id])
        .returning(Detection)
    )
    if detection is None:
        raise InvalidEvent("event_id is already used by another detection")
    alert = decide_alert(session, detection, event.is_alert)
    if alert is not None:
        return {"type": "alert", "id": str(alert.id), "substation_id": node.substation_id}
    return {"type": "update", "substation_id": node.substation_id}


def record_rejection(
    session: Session,
    topic: str,
    partition: int,
    offset: int,
    reason: str,
    *,
    event_id: UUID | None = None,
    event: CameraStatus | CameraDetection | None = None,
    kafka_key: bytes | None = None,
    expected_key: bytes | None = None,
    uuid_conflict: bool = False,
    status_message: bool = False,
) -> None:
    if event_id is None and event is not None:
        event_id = event.event_id
    if isinstance(event, CameraStatus):
        expected_key = f"{event.node_id}:{event.camera_id}".encode("ascii")

    if status_message and event_id is not None and not uuid_conflict:
        existing = session.get(AuditLog, event_id)
        if existing is not None:
            if isinstance(event, CameraStatus):
                normalized_details = _camera_status_details(event, expected_key)
                legacy_details = normalized_details.copy()
                legacy_details.pop("kafka_key", None)
                same_payload = (
                    existing.action == "camera.status"
                    and existing.details in (normalized_details, legacy_details)
                )
                same_key = kafka_key == expected_key
                uuid_conflict = not (same_payload and same_key)
            else:
                # The UUID already identifies an accepted status, but this
                # rejected status payload could not be normalized for comparison.
                uuid_conflict = True

    details = {"topic": topic, "partition": partition, "offset": offset, "reason": reason}
    if status_message and event_id is not None:
        details["event_id"] = str(event_id)
    if uuid_conflict:
        details["kind"] = "uuid_conflict"
        if isinstance(event, CameraStatus):
            details["received_event"] = _camera_status_details(event, kafka_key)
    if status_message and expected_key is not None:
        details["expected_key"] = _key_text(expected_key)
    if status_message and kafka_key is not None:
        details["received_key"] = _key_text(kafka_key)
    rejection_kind = "/uuid-conflict" if uuid_conflict else ""
    rejection_id = uuid5(
        NAMESPACE_URL,
        f"kafka:central/rejected/{topic}/{partition}/{offset}{rejection_kind}",
    )
    session.execute(
        insert(AuditLog)
        .values(
            id=rejection_id,
            action="kafka.rejected",
            details=details,
        )
        .on_conflict_do_nothing(index_elements=[AuditLog.id])
    )
