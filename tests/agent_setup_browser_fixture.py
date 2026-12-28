"""Local browser acceptance server with fake keys and scripted provider responses.

Run: python -m tests.agent_setup_browser_fixture
Fake startup environment credentials are used. No provider network requests are made.
"""

import json
import argparse
import tempfile
import threading

from app.agent.configuration import AgentConfiguration
from app.agent.provider_factory import make_agent_model
from app.operations.http_server import create_server
from app.operations.runtime import create_runtime
from app.pms.mock_service import MockPmsService
from tests.test_operations_service import FakeLiftClient


class Controls:
    def __init__(self):
        self.chat_hold = False
        self.chat_release = threading.Event()
        self.chat_release.set()


def make_fixture_adapter(selection, controls):
    adapter = make_agent_model(selection)
    provider = selection[0]
    count = 0

    def scripted_post(payload):
        nonlocal count
        if controls.chat_hold:
            controls.chat_release.wait()
        count += 1
        if provider == "openai":
            if count % 2:
                return {"id": f"fake-{count}", "output": [{"type": "function_call", "name": "check_fleet_status", "arguments": "{}", "call_id": f"call-{count}"}]}
            return {"id": f"fake-{count}", "output_text": "Fleet checked."}
        if provider == "anthropic":
            if count % 2:
                return {"content": [{"type": "tool_use", "id": f"call-{count}", "name": "check_fleet_status", "input": {}}], "stop_reason": "tool_use"}
            return {"content": [{"type": "text", "text": "Fleet checked."}], "stop_reason": "end_turn"}
        if count % 2:
            return {"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "check_fleet_status", "args": {}, "id": f"call-{count}"}}]}}]}
        return {"candidates": [{"content": {"role": "model", "parts": [{"text": "Fleet checked."}]}}]}

    adapter._post = scripted_post
    return adapter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8450)
    args = parser.parse_args()
    controls = Controls()
    with tempfile.TemporaryDirectory() as directory:
        config = AgentConfiguration.from_environment({"OPENAI_API_KEY":"TEST-VALID-OPENAI",
            "GEMINI_API_KEY":"TEST-VALID-GEMINI", "ANTHROPIC_API_KEY":"TEST-VALID-CLAUDE"},
            factory=lambda selection: make_fixture_adapter(selection, controls))
        runtime = create_runtime(agent_configuration=config,
            lift_clients={"1": FakeLiftClient("1"), "2": FakeLiftClient("2")},
            pms_service=MockPmsService(failure_rate=0, timeout_rate=0),
            database_path=f"{directory}/fixture.sqlite3", start_execution=False)
        server = create_server("127.0.0.1", args.port, runtime=runtime)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        print(f"Fake setup fixture at http://127.0.0.1:{server.server_address[1]}/ (fake environment keys)", flush=True)
        print("Commands: hold-chat, release-chat, quit", flush=True)
        try:
            while True:
                command = input().strip()
                if command == "quit":
                    break
                if command == "hold-chat":
                    controls.chat_hold = True
                    controls.chat_release.clear()
                elif command == "release-chat":
                    controls.chat_hold = False
                    controls.chat_release.set()
                print("Fixture control updated.", flush=True)
        finally:
            controls.chat_release.set()
            server.shutdown()
            server.server_close()
            worker.join(2)


if __name__ == "__main__":
    main()
