from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nightcountry_core.glm import GLMClient, GLMError


class GLMClientTests(unittest.TestCase):
    def test_openai_compatible_json_request(self) -> None:
        received: dict[str, object] = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                received["path"] = self.path
                received["authorization"] = self.headers.get("Authorization")
                received["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                response = json.dumps(
                    {"choices": [{"message": {"content": '{"action":{"type":"WAIT"}}'}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = GLMClient(
                api_key="test-token",
                base_url=f"http://127.0.0.1:{server.server_address[1]}/v4",
                model="glm-5.4",
            )
            result = client.generate_json(system_prompt="system", user_prompt="user")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual({"action": {"type": "WAIT"}}, result)
        self.assertEqual("/v4/chat/completions", received["path"])
        self.assertEqual("Bearer test-token", received["authorization"])
        self.assertEqual("glm-5.4", received["body"]["model"])

    def test_missing_key_fails_without_including_credential(self) -> None:
        client = GLMClient(api_key="")
        self.assertFalse(client.is_configured)
        with self.assertRaisesRegex(GLMError, "Set GLM_API_KEY"):
            client.generate_json(system_prompt="system", user_prompt="user")


if __name__ == "__main__":
    unittest.main()
