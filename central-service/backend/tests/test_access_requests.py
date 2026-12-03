"""Проверка API управления заявками и их плановых переходов PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from app.access_requests.models import AccessRequest
from app.access_requests.service import advance_due_requests
from app.audit.models import AuditLog
from app.auth.permissions import COOKIE, session_key
from app.catalog.models import RequestType, Substation
from app.db import get_session
from app.users.models import User
from db_fixture import isolated_schema


class MemoryRedis:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)


@unittest.skipUnless(os.getenv("TEST_POSTGRES") == "1", "Требуется тестовый доступ к PostgreSQL")
class AccessRequestsTest(unittest.TestCase):
    def setUp(self):
        self.engine = self.enterContext(isolated_schema())
        command.upgrade(Config("alembic.ini"), "head")
        with Session(self.engine) as session, session.begin():
            self.dispatcher = User(login="dispatcher", full_name="Диспетчер", role="dispatcher",
                                   password_hash=generate_password_hash("test"))
            self.admin = User(login="admin", full_name="Администратор", role="admin",
                              password_hash=generate_password_hash("test"))
            station = Substation(id=11, code="TEST-11", name="Тестовая подстанция")
            request_type = RequestType(id=1, name="Плановый осмотр")
            session.add_all([self.dispatcher, self.admin, station, request_type])
            session.flush()
            self.dispatcher_id = self.dispatcher.id
            self.admin_id = self.admin.id
        from app import create_app

        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.redis = MemoryRedis()
        self.app.extensions["redis"] = self.redis
        self.client = self.app.test_client()
        self.as_user(self.dispatcher_id)

    def as_user(self, user_id):
        token = uuid4().hex
        self.redis.values[session_key(token)] = str(user_id)
        self.client.set_cookie(COOKIE, token)

    def payload(self, start=None, end=None):
        start = start or datetime.now(timezone.utc) + timedelta(hours=1)
        end = end or start + timedelta(hours=2)
        return {
            "substation_id": 11,
            "type_id": 1,
            "responsible": "Иванов Иван",
            "people_count": 3,
            "valid_from": start.isoformat(),
            "valid_to": end.isoformat(),
        }

    def test_operator_approval_and_expiry(self):
        now = datetime.now(timezone.utc)
        created = self.client.post("/api/v1/requests", json=self.payload(now - timedelta(minutes=1), now + timedelta(hours=1)))
        self.assertEqual(created.get_json()["status"], "awaiting_approval")
        request_id = created.get_json()["id"]
        self.assertEqual(self.client.post(f"/api/v1/requests/{request_id}/approve").status_code, 403)
        self.assertEqual(self.client.post(f"/api/v1/requests/{request_id}/activate").status_code, 403)
        with Session(self.engine) as session, session.begin():
            advance_due_requests(session, now)
        with Session(self.engine) as session:
            self.assertEqual(session.get(AccessRequest, request_id).status, "awaiting_approval")
        self.as_user(self.admin_id)
        approved = self.client.post(f"/api/v1/requests/{request_id}/approve")
        self.assertEqual(approved.get_json()["status"], "active")
        with Session(self.engine) as session:
            audit = session.scalar(select(AuditLog).where(AuditLog.entity_id == request_id, AuditLog.action == "access_request.approved"))
            self.assertEqual(audit.user_id, self.admin_id)
        self.as_user(self.dispatcher_id)
        expired = self.client.post("/api/v1/requests", json=self.payload(now - timedelta(hours=2), now - timedelta(hours=1))).get_json()["id"]
        self.as_user(self.admin_id)
        self.assertEqual(self.client.post(f"/api/v1/requests/{expired}/approve").status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/requests/{expired}/reject").get_json()["status"], "rejected")

    def test_create_status_actions_audit_and_soft_delete_permissions(self):
        types = self.client.get("/api/v1/catalog/request-types")
        self.assertEqual(types.status_code, 200)
        self.assertEqual(types.get_json()["items"], [{"id": 1, "name": "Плановый осмотр"}])

        created = self.client.post("/api/v1/requests", json=self.payload())
        self.assertEqual(created.status_code, 201, created.get_json())
        item = created.get_json()
        self.assertEqual(item["created_by"], self.dispatcher_id)
        self.assertEqual(item["creator_name"], "Диспетчер")
        self.assertEqual(item["status"], "awaiting_approval")
        request_id = item["id"]
        detail = self.client.get(f"/api/v1/requests/{request_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.get_json()["request_type_name"], "Плановый осмотр")
        listed = self.client.get("/api/v1/requests?page=1&per_page=10").get_json()
        self.assertEqual(set(listed), {"items", "page", "per_page", "has_more"})

        invalid = self.client.post("/api/v1/requests", json=self.payload(
            datetime.now(timezone.utc) + timedelta(hours=3),
            datetime.now(timezone.utc) + timedelta(hours=2),
        ))
        self.assertEqual(invalid.status_code, 400)

        self.assertEqual(self.client.post(f"/api/v1/requests/{request_id}/activate", json={}).status_code, 403)
        denied = self.client.delete(f"/api/v1/requests/{request_id}")
        self.assertEqual(denied.status_code, 403)

        pending = self.client.post("/api/v1/requests", json=self.payload())
        self.assertEqual(pending.status_code, 201)
        pending_id = pending.get_json()["id"]

        self.as_user(self.admin_id)
        approved = self.client.post(f"/api/v1/requests/{request_id}/approve", json={})
        self.assertEqual(approved.get_json()["status"], "pending")
        rejected = self.client.post(f"/api/v1/requests/{pending_id}/reject", json={})
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.get_json()["status"], "rejected")
        edited = self.client.patch(f"/api/v1/requests/{request_id}", json={"admin_comment": "Проверено"})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.get_json()["admin_comment"], "Проверено")
        deleted = self.client.delete(f"/api/v1/requests/{request_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/requests/{request_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/requests/{pending_id}").get_json()["status"], "rejected")

        with Session(self.engine) as session:
            row = session.get(AccessRequest, request_id)
            self.assertIsNotNone(row.deleted_at)
            audits = session.scalars(select(AuditLog).where(
                AuditLog.entity_type == "access_request", AuditLog.entity_id == request_id,
            )).all()
            actions = [audit.action for audit in audits]
            self.assertEqual(actions, [
                "access_request.created", "access_request.approved", "access_request.updated", "access_request.deleted",
            ])
            status_audit = audits[1].details
            self.assertEqual((status_audit["previous_status"], status_audit["new_status"]), ("awaiting_approval", "pending"))
            self.assertEqual(session.get(AccessRequest, pending_id).status, "rejected")

    def test_creation_inside_period_is_active_and_timezone_is_required(self):
        now = datetime.now(timezone.utc)
        body = self.payload(now - timedelta(minutes=1), now + timedelta(minutes=1))
        created = self.client.post("/api/v1/requests", json=body)
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertEqual(created.get_json()["status"], "awaiting_approval")
        no_timezone = body | {"valid_from": "2026-12-01T10:00:00"}
        rejected = self.client.post("/api/v1/requests", json=no_timezone)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.get_json()["field"], "valid_from")

    def test_concurrent_activation_allows_only_one_transition(self):
        created = self.client.post("/api/v1/requests", json=self.payload())
        self.assertEqual(created.status_code, 201)
        request_id = created.get_json()["id"]
        barrier = Barrier(2)

        def activate():
            client = self.app.test_client()
            token = uuid4().hex
            self.redis.values[session_key(token)] = str(self.admin_id)
            client.set_cookie(COOKIE, token)
            barrier.wait(timeout=10)
            response = client.post(f"/api/v1/requests/{request_id}/approve", json={})
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: activate(), range(2)))
        self.assertCountEqual(results, [200, 409])
        with Session(self.engine) as session:
            item = session.get(AccessRequest, request_id)
            self.assertEqual(item.status, "pending")
            audits = session.scalars(select(AuditLog).where(
                AuditLog.entity_id == request_id,
                AuditLog.action == "access_request.approved",
            )).all()
            self.assertEqual(len(audits), 1)

    def test_automatic_transitions_and_exact_valid_to_boundary(self):
        now = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
        pending = AccessRequest(
            substation_id=11, type_id=1, created_by=self.dispatcher_id,
            responsible="Бригада", people_count=1,
            valid_from=now, valid_to=now + timedelta(hours=1), status="pending",
        )
        elapsed = AccessRequest(
            substation_id=11, type_id=1, created_by=self.dispatcher_id,
            responsible="Бригада 2", people_count=1,
            valid_from=now - timedelta(hours=2), valid_to=now - timedelta(hours=1), status="pending",
        )
        active = AccessRequest(
            substation_id=11, type_id=1, created_by=self.dispatcher_id,
            responsible="Бригада 3", people_count=1,
            valid_from=now - timedelta(hours=2), valid_to=now, status="active",
        )
        with Session(self.engine) as session, session.begin():
            session.add_all([pending, elapsed, active])
            session.flush()
            pending_id, elapsed_id, active_id = pending.id, elapsed.id, active.id
            self.assertEqual(advance_due_requests(session, now), [11])
        with Session(self.engine) as session:
            self.assertEqual(session.get(AccessRequest, pending_id).status, "active")
            self.assertEqual(session.get(AccessRequest, elapsed_id).status, "closed")
            self.assertEqual(session.get(AccessRequest, active_id).status, "active")
        with Session(self.engine) as session, session.begin():
            self.assertEqual(advance_due_requests(session, now + timedelta(microseconds=1)), [11])
        with Session(self.engine) as session:
            self.assertEqual(session.get(AccessRequest, active_id).status, "closed")
            self.assertEqual(session.get(AccessRequest, pending_id).status, "active")


if __name__ == "__main__":
    unittest.main()
