"""Выдача снимков конкретных детекций из изолированных PostgreSQL и MinIO."""
import os
import struct
import unittest
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import boto3
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.alerts.models import Alert
from app.auth.permissions import COOKIE, session_key
from app.catalog.models import Camera, EdgeNode, Substation
from app.detections.models import Detection
from app.node_events.events import store_event
from app.node_events.schemas import CameraDetection
from app.storage.frames import StorageUnavailable
from app.users.models import User
from db_fixture import isolated_schema


def png(red):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, red, 0, 0]))) + chunk(b"IEND", b""))


@unittest.skipUnless(os.getenv("TEST_POSTGRES") == "1" and os.getenv("TEST_MINIO") == "1",
                     "Требуются тестовые PostgreSQL и MinIO")
class AlertFramesTest(unittest.TestCase):
    def setUp(self):
        self.engine = self.enterContext(isolated_schema())
        command.upgrade(Config("alembic.ini"), "head")
        with Session(self.engine) as session, session.begin():
            session.add_all([User(id=1, login="operator", full_name="Диспетчер", role="dispatcher", password_hash="x"),
                             User(id=2, login="auditor", full_name="Аудитор", role="auditor", password_hash="x"),
                             Substation(id=1, code="A", name="Подстанция")])
            session.flush()
            session.add(EdgeNode(id=11, substation_id=1, name="Узел"))
            session.flush()
            session.add(Camera(node_id=11, camera_id=1, name="Камера"))
        from app import create_app
        self.app = create_app()
        self.addCleanup(self.app.extensions["db_engine"].dispose)
        self.app.config["TESTING"] = True
        self.app.extensions["redis"] = {session_key("ok"): "1", session_key("denied"): "2"}
        self.client = self.app.test_client()
        self.client.set_cookie(COOKIE, "ok")
        self.bucket = "frame-test-" + uuid4().hex
        self.app.config["MINIO_BUCKET"] = self.bucket
        endpoint = self.app.config["MINIO_ENDPOINT"]
        if "://" not in endpoint:
            endpoint = "http://" + endpoint
        self.s3 = boto3.client("s3", endpoint_url=endpoint,
                               aws_access_key_id=self.app.config["MINIO_ACCESS_KEY"],
                               aws_secret_access_key=self.app.config["MINIO_SECRET_KEY"],
                               region_name="us-east-1")
        self.s3.create_bucket(Bucket=self.bucket)
        self.addCleanup(self.remove_bucket)

    def remove_bucket(self):
        objects = self.s3.list_objects_v2(Bucket=self.bucket).get("Contents", [])
        for item in objects:
            self.s3.delete_object(Bucket=self.bucket, Key=item["Key"])
        self.s3.delete_bucket(Bucket=self.bucket)
        self.s3.close()

    def new_alert(self, key):
        event = CameraDetection(uuid4(), 11, 1, datetime.now(timezone.utc), 1, .9, True, key)
        with Session(self.engine) as session, session.begin():
            result = store_event(session, event)
        return int(result["id"]), event

    def test_regular_detection_frame_and_authorization(self):
        key = uuid4().hex + ".png"
        event = CameraDetection(uuid4(), 11, 1, datetime.now(timezone.utc), 1, .9, False, key)
        with Session(self.engine) as session, session.begin():
            self.assertEqual(store_event(session, event)["type"], "update")
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=png(120))

        response = self.client.get(f"/api/v1/detections/{event.event_id}/frame")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, png(120))
        self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        item = self.client.get("/api/v1/detections").get_json()["items"][0]
        self.assertEqual((item["id"], item["alert_id"], item["has_frame"]), (str(event.event_id), None, True))

        self.client.set_cookie(COOKIE, "denied")
        self.assertEqual(self.client.get(f"/api/v1/detections/{event.event_id}/frame").status_code, 403)
        self.assertEqual(self.app.test_client().get(f"/api/v1/detections/{event.event_id}/frame").status_code, 401)

        no_frame = CameraDetection(uuid4(), 11, 1, datetime.now(timezone.utc), 1, .9, False, None)
        with Session(self.engine) as session, session.begin():
            store_event(session, no_frame)
        self.client.set_cookie(COOKIE, "ok")
        self.assertEqual(self.client.get(f"/api/v1/detections/{no_frame.event_id}/frame").status_code, 204)
        items = {item["id"]: item for item in self.client.get("/api/v1/detections").get_json()["items"]}
        self.assertFalse(items[str(no_frame.event_id)]["has_frame"])
        self.assertEqual(self.client.get(f"/api/v1/detections/{uuid4()}/frame").status_code, 404)

    def test_exact_images_authorization_and_replay(self):
        key1, key2 = uuid4().hex + ".png", uuid4().hex + ".png"
        first, event1 = self.new_alert(key1)
        second, event2 = self.new_alert(key2)
        self.s3.put_object(Bucket=self.bucket, Key=key1, Body=png(40), ContentType="text/html")
        self.s3.put_object(Bucket=self.bucket, Key=key2, Body=png(200))
        for alert_id, expected in ((first, png(40)), (second, png(200))):
            response = self.client.get(f"/api/v1/alerts/{alert_id}/frame")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, expected)
            self.assertEqual(response.mimetype, "image/png")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.client.set_cookie(COOKIE, "denied")
        self.assertEqual(self.client.get(f"/api/v1/alerts/{first}/frame").status_code, 403)
        self.assertEqual(self.app.test_client().get(f"/api/v1/alerts/{first}/frame").status_code, 401)
        with Session(self.engine) as session, session.begin():
            self.assertIsNone(store_event(session, event1))
            self.assertIsNone(store_event(session, event2))
            self.assertEqual(session.get(Detection, event1.event_id).file, key1)
            self.assertEqual(len(session.scalars(select(Alert).where(Alert.detection_id == event1.event_id)).all()), 1)

    def test_empty_missing_unavailable_and_late_upload(self):
        empty, event = self.new_alert("initial.png")
        with Session(self.engine) as session, session.begin():
            session.get(Detection, event.event_id).file = ""
        self.assertEqual(self.client.get(f"/api/v1/alerts/{empty}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/alerts/{empty}/frame").status_code, 204)
        key = uuid4().hex + ".png"
        missing, _ = self.new_alert(key)
        self.assertEqual(self.client.get(f"/api/v1/alerts/{missing}/frame").status_code, 404)
        @contextmanager
        def disconnected():
            raise StorageUnavailable()
            yield
        with patch("app.storage.frames._storage", disconnected):
            self.assertEqual(self.client.get(f"/api/v1/alerts/{missing}/frame").status_code, 503)
            self.assertEqual(self.client.get(f"/api/v1/alerts/{missing}").status_code, 200)
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=png(88))
        self.assertEqual(self.client.get(f"/api/v1/alerts/{missing}/frame").data, png(88))
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=b"<svg>unsafe</svg>", ContentType="image/svg+xml")
        self.assertEqual(self.client.get(f"/api/v1/alerts/{missing}/frame").status_code, 503)
