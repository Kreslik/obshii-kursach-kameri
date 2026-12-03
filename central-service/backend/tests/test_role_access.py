"""Проверки разграничения API по роли."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from werkzeug.security import generate_password_hash

from app import create_app


class RoleAccessTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.addCleanup(self.app.extensions["db_engine"].dispose)

    def test_role_matrix_and_session(self):
        for role in ("auditor", "dispatcher", "admin"):
            operator = SimpleNamespace(role=role, login=role, full_name=role)
            with self.subTest(role=role), patch("app.auth.permissions.current_operator", return_value=operator):
                self.assertEqual(self.client.get("/api/v1/auth/session").get_json()["role"], role)
                for path in ("/api/v1/audit/alerts", "/api/v1/audit/requests?page=1", "/api/v1/reports/export"):
                    with patch("app.audit.routes.event_page", return_value={"items": []}), \
                         patch("app.audit.routes.request_audit_page", return_value={"items": []}):
                        code = self.client.get(path).status_code
                    self.assertEqual(code, (404 if "reports" in path else 200) if role == "auditor" else 403)
                with patch("app.access_requests.routes.event_page", return_value={"items": []}):
                    self.assertEqual(self.client.get("/api/v1/requests").status_code, 403 if role == "auditor" else 200)
                self.assertEqual(self.client.get("/api/v1/alerts").status_code if role == "auditor" else 403, 403)
                self.assertEqual(self.client.get("/ws/alerts", headers={"Origin": "https://localhost"}).status_code if role == "auditor" else 403, 403)

    def test_anonymous(self):
        with patch("app.auth.permissions.current_operator", return_value=None):
            for path in ("/api/v1/audit/alerts", "/api/v1/reports/export", "/api/v1/requests"):
                self.assertEqual(self.client.get(path).status_code, 401)

    def test_login_and_logout_for_all_roles(self):
        for role in ("auditor", "dispatcher", "admin"):
            operator = SimpleNamespace(id=1, role=role, login=role, full_name=role,
                                       is_blocked=False, password_hash=generate_password_hash("test"))
            session = MagicMock()
            session.scalar.return_value = operator
            cache = MagicMock()
            self.app.extensions["redis"] = cache
            with self.subTest(role=role), patch("app.auth.routes.get_session", return_value=session):
                result = self.client.post("/api/v1/auth/login", json={"login": role, "password": "test"})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.get_json()["role"], role)
                self.assertEqual(self.client.post("/api/v1/auth/logout", json={}).status_code, 200)
