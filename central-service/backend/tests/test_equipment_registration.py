"""Одновременная первичная регистрация в настоящей PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import MagicMock
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import create_app
from app.auth.permissions import COOKIE
from app.audit.models import AuditLog
from app.catalog.models import Camera, EdgeNode, Substation
from app.db import load_models
from app.monitoring.heartbeat import record_heartbeat
from app.monitoring.watchdog import HEARTBEAT_TIMEOUT, mark_stale_nodes_offline
from app.node_events.events import store_event
from app.node_events.schemas import CameraStatus
from app.users.models import User
from db_fixture import isolated_schema


@unittest.skipUnless(os.getenv("TEST_POSTGRES") == "1", "Требуется тестовая PostgreSQL")
class EquipmentRegistrationTest(unittest.TestCase):
    def test_catalog_permissions_and_composite_rename(self):
        engine = self.enterContext(isolated_schema())
        command.upgrade(Config("alembic.ini"), "head")
        app = create_app()
        self.addCleanup(app.extensions["db_engine"].dispose)
        cache = MagicMock()
        app.extensions["redis"] = cache
        with Session(engine) as session, session.begin():
            session.add_all(User(id=i, role=role, login=role, full_name=role, password_hash="unused")
                            for i, role in [(1, "dispatcher"), (2, "admin")])

        client = app.test_client()
        prefix = "/api/v1/catalog"
        station_url = prefix + "/substations"
        body = {"code": "ПС-1", "name": "Северная"}
        self.assertEqual(client.post(station_url, json=body).status_code, 401)
        client.set_cookie(COOKIE, "test-cookie")
        cache.get.return_value = "1"
        self.assertEqual(client.post(station_url, json=body).status_code, 403)
        cache.get.return_value = "2"

        def observe_commit(*_):
            with Session(engine) as observer:
                self.assertIsNotNone(observer.scalar(select(Substation.id).where(Substation.code == body["code"])))
        cache.publish.side_effect = observe_commit
        north = client.post(station_url, json=body)
        self.assertEqual(north.status_code, 201)
        duplicate = client.post(station_url, json=body)
        self.assertEqual((duplicate.status_code, duplicate.json["field"]), (409, "code"))
        self.assertEqual(cache.publish.call_count, 1)
        south = client.post(station_url, json={"code": "ПС-2", "name": "Южная"})
        a, b = north.json["id"], south.json["id"]
        now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
        with Session(engine) as session, session.begin():
            session.add_all([
                EdgeNode(id=5, substation_id=a, name="Узел 5", status="online",
                         last_heartbeat_at=now - HEARTBEAT_TIMEOUT - timedelta(seconds=1)),
                EdgeNode(id=6, substation_id=b, name="Узел 6", status="online",
                         last_heartbeat_at=now - HEARTBEAT_TIMEOUT + timedelta(seconds=1)),
            ])
            session.add_all(Camera(node_id=node_id, camera_id=1, name="Камера 1") for node_id in [5, 6])
        camera_url = f"{prefix}/nodes/5/cameras/1"
        node_url = prefix + "/nodes/5"
        self.assertEqual(client.patch(camera_url, json={"node_id": 5, "name": "Ворота"}).status_code, 400)
        self.assertEqual(client.patch(camera_url, json={"name": "Ворота"}).status_code, 200)
        self.assertEqual(client.patch(node_url, json={"name": "Северный узел"}).status_code, 200)
        cache.get.return_value = "1"
        for url in (camera_url, node_url):
            self.assertEqual(client.patch(url, json={"name": "Чужая правка"}).status_code, 403)
        with Session(engine) as session:
            audit_count = session.scalar(select(func.count()).select_from(AuditLog))
        with Session(engine) as session, session.begin():
            self.assertEqual(
                mark_stale_nodes_offline(session, now=now),
                {a},
            )
        with Session(engine) as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(AuditLog)), audit_count)
        cache.get.return_value = "2"
        items = client.get(prefix + "/equipment").json["items"]
        self.assertEqual([item["cameras"][0]["name"] for item in items], ["Ворота", "Камера 1"])
        self.assertEqual(items[0]["nodes"][0]["name"], "Северный узел")
        self.assertEqual([item["nodes"][0]["status"] for item in items], ["offline", "online"])

    def test_first_status_and_heartbeat_race_with_status_replay(self):
        load_models()
        engine = self.enterContext(isolated_schema())
        command.upgrade(Config("alembic.ini"), "head")
        with Session(engine) as session, session.begin():
            session.add(Substation(id=15, name="Тест", code="T"))
            session.flush()
            session.add(EdgeNode(id=1, substation_id=15, name="Зарегистрированный узел"))

        first = datetime.now(UTC)
        latest = first + timedelta(seconds=5)
        early = CameraStatus(uuid4(), 1, 1, first, False)
        late = CameraStatus(uuid4(), 1, 1, latest, True)
        barrier = Barrier(5)

        def deliver(event):
            with Session(engine) as session, session.begin():
                barrier.wait(timeout=15)
                if isinstance(event, CameraStatus):
                    store_event(session, event)
                else:
                    record_heartbeat(session, 1, event)

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(deliver, [early, late, late, latest, first]))

        with Session(engine) as session, session.begin():
            self.assertEqual(session.scalar(select(func.count()).select_from(Camera)), 1)
            self.assertEqual(session.scalar(select(func.count()).select_from(EdgeNode)), 1)
            node = session.get(EdgeNode, 1)
            camera = session.get(Camera, (1, 1))
            self.assertEqual((node.status, node.last_heartbeat_at), ("online", latest))
            self.assertEqual((camera.node_id, camera.is_active, camera.status_at), (1, True, latest))
            local = EdgeNode(substation_id=15, name="Настроенный вручную")
            session.add(local)
            session.flush()
            self.assertNotEqual(local.id, node.id)
