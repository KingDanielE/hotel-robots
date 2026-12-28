import http.client
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.agent.configuration import AgentConfiguration
from app.operations.http_server import create_server
from app.operations.runtime import create_runtime
from app.pms.mock_service import MockPmsService
from tests.test_operations_service import FakeLiftClient

SENTINEL = "TEST-SECRET-MUST-NOT-PERSIST-8a749b"


class SetupHttpTests(unittest.TestCase):
    def setUp(self):
        self.config = AgentConfiguration.from_environment({"OPENAI_API_KEY": SENTINEL})
        self.runtime = create_runtime(agent_configuration=self.config,
            lift_clients={"1": FakeLiftClient("1"), "2": FakeLiftClient("2")},
            pms_service=MockPmsService(failure_rate=0, timeout_rate=0))
        self.server = create_server("127.0.0.1", 0, runtime=self.runtime)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        code, body, _ = self.request("GET", "/agent/v1/configuration")
        self.assertEqual(code, 200)
        self.token = body["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, method, path, body=None, headers=None):
        request = Request(self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers or {}, method=method)
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read()), response.headers
        except HTTPError as exc:
            return exc.code, json.loads(exc.read()), exc.headers

    def post(self, action, body, token=True):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Agent-Setup-Token"] = self.token
        return self.request("POST", f"/agent/v1/configuration/{action}", body, headers)

    def test_model_and_provider_are_mutable_without_exposing_environment_key(self):
        code, initial, headers = self.request("GET", "/agent/v1/configuration")
        self.assertEqual(code, 200)
        self.assertTrue(initial["providers"]["openai"]["configured"])
        self.assertEqual(initial["providers"]["openai"]["environment_variable"], "OPENAI_API_KEY")
        self.assertNotIn(SENTINEL, json.dumps(initial))
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        code, updated, _ = self.post("model", {"provider":"openai", "model":"my-model-v2", "expected_revision":0})
        self.assertEqual(code, 200)
        self.assertEqual(updated["configuration"]["providers"]["openai"]["model"], "my-model-v2")
        self.assertNotIn(SENTINEL, json.dumps(updated))
        code, switched, _ = self.post("active", {"provider":"gemini", "expected_revision":1})
        self.assertEqual(code, 200)
        self.assertEqual(switched["configuration"]["active_provider"], "gemini")
        self.assertFalse(switched["configuration"]["chat_available"])
        self.assertNotIn(SENTINEL, json.dumps(switched))

    def test_old_key_endpoints_are_gone_and_sensitive_fields_rejected(self):
        for action in ("credentials", "disconnect", "environment", "test"):
            with self.subTest(action=action):
                code, body, _ = self.post(action, {"provider":"openai", "api_key":SENTINEL,
                                                  "expected_revision":0})
                self.assertEqual(code, 404)
                self.assertNotIn(SENTINEL, json.dumps(body))
        code, body, _ = self.post("model", {"provider":"openai", "model":"my-model-v2",
                                            "api_key":SENTINEL, "expected_revision":0})
        self.assertEqual(code, 400)
        self.assertNotIn(SENTINEL, json.dumps(body))
        self.assertEqual(self.config.public_status()["revision"], 0)

    def test_token_origin_schema_and_revision(self):
        body = {"provider":"openai", "model":"my-model-v2", "expected_revision":0}
        self.assertEqual(self.post("model", body, token=False)[0], 403)
        self.assertEqual(self.request("POST", "/agent/v1/configuration/model", body,
            {"Content-Type":"application/json", "X-Agent-Setup-Token":self.token,
             "Origin":"http://evil.example"})[0], 403)
        self.assertEqual(self.post("model", {**body, "extra":1})[0], 400)
        self.assertEqual(self.post("model", {**body, "expected_revision":True})[0], 400)
        self.assertEqual(self.post("model", {**body, "model":"models/bad"})[0], 400)
        code, saved, _ = self.post("model", body)
        self.assertEqual(code, 200)
        self.assertEqual(saved["configuration"]["revision"], 1)
        self.assertEqual(self.post("model", body)[0], 409)

    def test_chat_still_requires_token(self):
        code, _, headers = self.request("POST", "/agent/v1/chat", {"message":"fleet status"},
                                       {"Content-Type":"application/json"})
        self.assertEqual(code, 403)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_raw_framing_host_and_preflight(self):
        port = self.server.server_address[1]
        def raw(method, path, headers, body=b""):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers:
                connection.putheader(name, value)
            connection.endheaders(body)
            response = connection.getresponse()
            code, response_headers = response.status, dict(response.getheaders())
            response.read()
            connection.close()
            return code, response_headers
        base = [("Host",f"127.0.0.1:{port}"),("X-Agent-Setup-Token",self.token),("Content-Type","application/json")]
        path = "/agent/v1/configuration/model"
        self.assertEqual(raw("POST",path,base)[0],411)
        self.assertEqual(raw("POST",path,base+[("Content-Length","0"),("Content-Length","0")])[0],400)
        self.assertEqual(raw("POST",path,base+[("Content-Length","20000")])[0],413)
        self.assertEqual(raw("POST",path,base+[("Transfer-Encoding","chunked")])[0],400)
        self.assertEqual(raw("POST",path,[("Host","evil.example")]+base[1:]+[("Content-Length","0")])[0],403)
        self.assertEqual(raw("OPTIONS",path,[("Host",f"127.0.0.1:{port}")])[0],403)
        code, headers = raw("GET","/agent/v1/configuration",[("Host",f"127.0.0.1:{port}")])
        self.assertEqual(code,200)
        self.assertNotIn("Access-Control-Allow-Origin",headers)
        self.assertEqual(headers["Cache-Control"],"no-store")


if __name__ == "__main__":
    unittest.main()
