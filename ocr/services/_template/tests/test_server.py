from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


class ServiceSkeletonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.old_token = server.TOKEN
        server.TOKEN = "test-only-token"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.ServiceHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.host, cls.port = cls.httpd.server_address

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)
        server.TOKEN = cls.old_token

    def _get(self, path: str, token: str | None = None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, json.loads(body)

    def test_health_responde_sem_token(self) -> None:
        status, body = self._get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")

    def test_rota_autenticada_recusa_sem_token(self) -> None:
        status, body = self._get("/v1/qualquer")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "unauthorized")

    def test_rota_autenticada_recusa_token_errado(self) -> None:
        status, _ = self._get("/v1/qualquer", token="token-errado")
        self.assertEqual(status, 401)

    def test_rota_desconhecida_com_token_valido(self) -> None:
        status, body = self._get("/v1/qualquer", token="test-only-token")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")


if __name__ == "__main__":
    unittest.main()
