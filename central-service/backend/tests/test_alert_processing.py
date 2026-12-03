"""Проверка решений диспетчера на изолированной PostgreSQL."""
import os
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access_requests.models import AccessRequest
from app.alerts.models import Alert
from app.audit.models import AuditLog
from app.auth.permissions import COOKIE, session_key
from app.catalog.models import Camera, EdgeNode, RequestType, Substation
from app.detections.models import Detection
from app.node_events.events import store_event
from app.node_events.schemas import CameraDetection, InvalidEvent, decode_event
from app.users.models import User
from db_fixture import isolated_schema


@unittest.skipUnless(os.getenv("TEST_POSTGRES") == "1", "Требуется PostgreSQL")
class AlertProcessingTest(unittest.TestCase):
    def setUp(self):
        self.engine = self.enterContext(isolated_schema())
        command.upgrade(Config("alembic.ini"), "head")
        self.now = datetime.now(timezone.utc)
        with Session(self.engine) as session, session.begin():
            session.add_all([
                User(id=1, login="dispatcher", full_name="Диспетчер", role="dispatcher", password_hash="x"),
                User(id=2, login="second", full_name="Второй", role="dispatcher", password_hash="x"),
                User(id=3, login="auditor", full_name="Аудитор", role="auditor", password_hash="x"),
                Substation(id=1, code="A", name="Северная"),
                Substation(id=2, code="B", name="Южная"),
                RequestType(id=1, name="Осмотр"),
            ])
            session.flush()
            session.add_all([EdgeNode(id=11, substation_id=1, name="Первый"),
                             EdgeNode(id=22, substation_id=2, name="Второй")])
            session.flush()
            session.add_all([Camera(node_id=11, camera_id=1, name="Вход"),
                             Camera(node_id=22, camera_id=1, name="Вход")])
        from app import create_app
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.extensions["redis"] = {session_key("one"): "1", session_key("two"): "2",
                                         session_key("auditor"): "3"}
        self.client = self.app.test_client()
        self.client.set_cookie(COOKIE, "one")

    def new_alert(self, node=11):
        event = CameraDetection(uuid4(), node, 1, self.now, 1, .9, True, "frame.jpg")
        with Session(self.engine) as session, session.begin():
            result = store_event(session, event)
        return int(result["id"]), event

    def add_request(self, station=1, status="active"):
        with Session(self.engine) as session, session.begin():
            item = AccessRequest(substation_id=station, type_id=1, created_by=1,
                                 responsible="Иванов", people_count=1,
                                 valid_from=self.now - timedelta(hours=1),
                                 valid_to=self.now + timedelta(hours=1), status=status)
            session.add(item)
            session.flush()
            return item.id

    def decision(self, alert_id, action, **extra):
        return self.client.post(f"/api/v1/alerts/{alert_id}/decision", json={"action": action, **extra})

    def test_decisions_repeat_conflict_and_redelivery(self):
        ids = [self.new_alert()[0] for _ in range(2)]
        linked, event = self.new_alert()
        request_id = self.add_request()
        self.assertEqual(self.decision(ids[0], "confirm").get_json()["status"], "confirmed")
        self.assertEqual(self.decision(ids[1], "false_positive").get_json()["status"], "false_positive")
        candidates = self.client.get(f"/api/v1/alerts/{linked}/requests").get_json()
        self.assertEqual(candidates["items"][0]["id"], request_id)
        response = self.decision(linked, "link", request_id=request_id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.get_json()["linked_request_id"], request_id)
        self.assertIsNone(response.get_json()["matched_request_id"])
        self.assertEqual(self.decision(linked, "link", request_id=request_id).status_code, 200)
        self.assertEqual(self.decision(linked, "confirm").status_code, 409)
        with Session(self.engine) as session, session.begin():
            self.assertIsNone(store_event(session, event))
        # A new session still observes the original author and timestamp.
        self.client.set_cookie(COOKIE, "two")
        saved = self.client.get(f"/api/v1/alerts/{linked}").get_json()
        self.assertEqual((saved["processor_name"], saved["linked_request_id"]), ("Диспетчер", request_id))
        self.client.set_cookie(COOKIE, "auditor")
        history = self.client.get(f"/api/v1/audit/alerts?alert_id={linked}").get_json()["items"]
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]["author_name"], history[0]["action"], history[0]["request_id"]),
                         ("Диспетчер", "alert.linked", request_id))
        self.assertEqual(history[0]["created_at"], saved["processed_at"])
        with Session(self.engine) as session:
            audit = session.scalars(select(AuditLog).where(AuditLog.entity_type == "alert",
                                    AuditLog.entity_id == linked)).all()
            self.assertEqual(len(audit), 1)
            self.assertEqual((audit[0].action, audit[0].user_id, audit[0].details["request_id"]),
                             ("alert.linked", 1, request_id))
            self.assertEqual(audit[0].created_at.isoformat(), saved["processed_at"])
            self.assertEqual(session.get(Detection, event.event_id).matched_request_id, None)
            self.assertEqual(len(session.scalars(select(Alert).where(Alert.detection_id == event.event_id)).all()), 1)

    def test_denials_filters_and_pagination(self):
        first, _ = self.new_alert(11)
        second, _ = self.new_alert(22)
        bad_request = self.add_request(station=2)
        self.assertEqual(self.decision(first, "link", request_id=bad_request).status_code, 400)
        self.client.set_cookie(COOKIE, "auditor")
        self.assertEqual(self.decision(first, "confirm").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/audit/alerts").status_code, 200)
        self.client.set_cookie(COOKIE, "one")
        day = self.now.astimezone(timezone(timedelta(hours=3))).date().isoformat()
        response = self.client.get("/api/v1/alerts", query_string={"q": "Вход", "node_id": 11,
            "camera_id": 1, "status": "new", "date_from": day, "date_to": day, "per_page": 1})
        self.assertEqual([x["id"] for x in response.get_json()["items"]], [str(first)])
        self.assertEqual(self.client.get("/api/v1/alerts?camera_id=1").status_code, 400)
        with Session(self.engine) as session:
            self.assertEqual(session.get(Alert, first).status, "new")
            self.assertFalse(session.scalars(select(AuditLog).where(AuditLog.entity_type == "alert")).all())
        self.assertNotEqual(first, second)

    def test_concurrent_incompatible_decisions(self):
        alert_id, _ = self.new_alert()
        barrier = Barrier(2)
        def act(pair):
            token, action = pair
            client = self.app.test_client()
            client.set_cookie(COOKIE, token)
            barrier.wait(timeout=10)
            return client.post(f"/api/v1/alerts/{alert_id}/decision", json={"action": action}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(act, [("one", "confirm"), ("two", "false_positive")])), [200, 409])
        with Session(self.engine) as session:
            self.assertEqual(len(session.scalars(select(AuditLog).where(AuditLog.entity_type == "alert",
                                 AuditLog.entity_id == alert_id)).all()), 1)

    def test_null_file_creates_alert_and_replay_is_idempotent(self):
        body = {"event_id": str(uuid4()), "node_id": 11, "camera_id": 1,
                "detected_time": self.now.isoformat(), "people_count": 1,
                "confidence": .9, "is_alert": True, "file": None}
        event = decode_event(b"11:1", json.dumps(body).encode(), status=False)
        with Session(self.engine) as session, session.begin():
            result = store_event(session, event)
            alert_id = int(result["id"])
        with Session(self.engine) as session, session.begin():
            self.assertIsNone(store_event(session, event))
            self.assertEqual(session.get(Detection, event.event_id).file, "")
            self.assertEqual(len(session.scalars(select(Alert).where(Alert.detection_id == event.event_id)).all()), 1)
        self.assertEqual(self.client.get(f"/api/v1/alerts/{alert_id}/frame").status_code, 204)
        self.assertEqual(self.decision(alert_id, "confirm").status_code, 200)
        for bad in (body | {"file": ""}, {key: value for key, value in body.items() if key != "file"}):
            with self.assertRaises(InvalidEvent):
                decode_event(b"11:1", json.dumps(bad).encode(), status=False)
