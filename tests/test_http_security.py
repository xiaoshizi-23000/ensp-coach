import http.client
import json
import os
import threading
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import app
import local_config


class LocalApiSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def request(self, method, path, body=None, token=None, host=None, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = json.dumps(body or {}).encode("utf-8") if body is not None else None
        headers = {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        if token:
            headers["X-Ensp-Token"] = token
        headers["Origin"] = origin or f"http://127.0.0.1:{self.port}"
        if host:
            headers["Host"] = host
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        status = response.status
        conn.close()
        try:
            return status, json.loads(data.decode("utf-8")) if data else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return status, {}

    def session_token(self):
        status, data = self.request("GET", "/api/session")
        self.assertEqual(status, 200)
        return data["token"]

    def test_post_without_token_is_rejected(self):
        status, data = self.request("POST", "/api/not-a-route", {})
        self.assertEqual(status, 403)
        self.assertFalse(data["ok"])

    def test_valid_token_reaches_router(self):
        token = self.session_token()
        status, data = self.request("POST", "/api/not-a-route", {}, token=token)
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "no route")

    def test_foreign_origin_is_rejected(self):
        token = self.session_token()
        status, _ = self.request("POST", "/api/not-a-route", {}, token=token,
                                 origin="http://evil.example")
        self.assertEqual(status, 403)

    def test_foreign_host_is_rejected(self):
        token = self.session_token()
        status, _ = self.request("POST", "/api/not-a-route", {}, token=token,
                                 host="evil.example")
        self.assertEqual(status, 403)

    def test_foreign_host_cannot_read_session_on_get(self):
        status, _ = self.request("GET", "/api/session", host="evil.example")
        self.assertEqual(status, 403)

    def test_terminal_rejects_bad_token(self):
        status, data = self.request("GET", "/ws/terminal?token=bad&lab_id=tr-route&device=R1")
        self.assertEqual(status, 403)
        self.assertFalse(data.get("ok"))

    def test_static_path_traversal_is_rejected(self):
        status, _ = self.request("GET", "/../config.json")
        self.assertEqual(status, 404)

    def test_missing_lab_snapshot_routes_return_404(self):
        for path in ("/api/lab/no-such-lab/snapshots",
                     "/api/lab/no-such-lab/snapshots/no-such-snapshot"):
            with self.subTest(path=path):
                status, data = self.request("GET", path)
                self.assertEqual(status, 404)
                self.assertFalse(data.get("ok"))

    def test_pages_and_readonly_routes_are_served(self):
        paths = ("/", "/client.js", "/studio.js", "/api/labs", "/api/review", "/api/course",
                 "/api/topology/capabilities", "/api/lab/tr-route/snapshots",
                 "/api/lab/tr-route/status", "/api/lab/tr-route/export-sandbox")
        for path in paths:
            with self.subTest(path=path):
                status, _ = self.request("GET", path)
                self.assertEqual(status, 200)

    def test_build_returns_renderable_lab_and_resets_observations(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(app, "WORK_DIR", folder), \
                mock.patch.dict(os.environ, {"ENSP_LAB_NO_OPEN": "1"}), mock.patch.object(app, "probe", return_value=False):
            lab_id = "hcie-bgp-policy"
            app.write_json(app.progress_path(lab_id), {"done": ["s1", "s8"], "observed": {"s8": 42}})
            status, data = self.request("POST", f"/api/lab/{lab_id}/build", {}, token=self.session_token())
            self.assertEqual(status, 200)
            self.assertEqual(data["lab"]["id"], lab_id)
            self.assertEqual(data["progress"]["done"], ["s1"])
            self.assertNotIn("observed", data["progress"])
            self.assertTrue(data["lab"]["steps"][7]["transient"])
            self.assertNotIn("apply", data["lab"]["steps"][0])
            self.assertEqual(set(data["ports"]), {d["name"] for d in data["lab"]["devices"]})
            self.assertTrue(os.path.isfile(data["topo"]))
            self.assertEqual(app.read_state(lab_id)["lab"], lab_id)

    def test_ai_provider_config_is_saved_and_response_never_contains_the_key(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                local_config, "PATH", os.path.join(folder, "config.json")):
            token = self.session_token()
            status, data = self.request("POST", "/api/config", {
                "provider": "qwen", "model": "qwen-plus", "api_key": "qwen-secret-test-value",
                "cloud_enabled": True,
            }, token=token)
            self.assertEqual(status, 200)
            self.assertTrue(data["ai"])
            self.assertEqual(data["aiProvider"], "qwen")
            self.assertNotIn("qwen-secret-test-value", json.dumps(data))
            with open(local_config.PATH, encoding="utf-8") as stream:
                saved = json.load(stream)
            self.assertEqual(saved["api_keys"]["qwen"], "qwen-secret-test-value")

    def test_custom_provider_rejects_invalid_endpoint(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                local_config, "PATH", os.path.join(folder, "config.json")):
            status, data = self.request("POST", "/api/config", {
                "provider": "custom", "model": "test-model", "base_url": "file:///tmp/model",
            }, token=self.session_token())
            self.assertEqual(status, 400)
            self.assertFalse(data["ok"])

    def test_open_folder_uses_the_config_directory(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                local_config, "PATH", os.path.join(folder, "config.json")), mock.patch.object(
                    os, "startfile", create=True) as open_folder:
            token = self.session_token()
            status, info = self.request("GET", "/api/environment", token=token)
            self.assertEqual(status, 200)
            self.assertEqual(info["configPath"], local_config.PATH)
            self.assertTrue(os.path.isfile(info["configPath"]))
            status, data = self.request("POST", "/api/config/open-folder", {}, token=token)
            self.assertEqual(status, 200)
            self.assertTrue(data["ok"])
            open_folder.assert_called_once_with(folder)

    def test_invalid_path_keeps_all_previously_saved_settings(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                local_config, "PATH", os.path.join(folder, "config.json")):
            with open(os.path.join(folder, "eNSP_Client.exe"), "wb") as exe:
                exe.write(b"test")
            saved = {"api_key": "saved-value", "ensp_path": "", "additional": 1}
            with open(local_config.PATH, "w", encoding="utf-8") as stream:
                json.dump(saved, stream)
            status, data = self.request("POST", "/api/config", {
                "ensp_path": folder, "vbox_path": folder, "cloud_enabled": False,
            }, token=self.session_token())
            self.assertEqual(status, 400)
            self.assertIn("VBoxManage.exe", data["error"])
            with open(local_config.PATH, encoding="utf-8") as stream:
                self.assertEqual(json.load(stream), saved)


if __name__ == "__main__":
    unittest.main()
