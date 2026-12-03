from __future__ import annotations

import argparse
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .engine import ActionRejected, WorldEngine
from .glm import GLMClient, GLMError
from .runtime import AgentRuntime
from .scheduler import SQLiteScheduler


WEB_ROOT = Path(__file__).resolve().parent.parent / "web"


def create_server(
    *, host: str = "127.0.0.1", port: int = 8000, database_path: str | Path = "data/night_country.sqlite3"
) -> ThreadingHTTPServer:
    engine = WorldEngine(database_path)
    engine.seed_demo()
    scheduler = SQLiteScheduler(database_path)
    client = GLMClient()
    runtime = AgentRuntime(engine, client, scheduler)

    class Handler(BaseHTTPRequestHandler):
        server_version = "NightCountry/0.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                return self._static("index.html")
            if parsed.path.startswith("/static/"):
                name = parsed.path.removeprefix("/static/")
                if name in {"app.js", "scene-model.js", "scenery.js", "styles.css"}:
                    return self._static(name)
                return self._json({"error": "not found"}, 404)
            if parsed.path == "/api/status":
                return self._json(
                    {
                        "service": "ready",
                        "llm_configured": client.is_configured,
                        "model": client.model,
                        "endpoint": client.base_url,
                    }
                )
            if parsed.path == "/api/state":
                viewer_id = parse_qs(parsed.query).get("viewer", ["rhea"])[0]
                try:
                    state = runtime.world_state_for(viewer_id)
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
                return self._json(state)
            if parsed.path == "/api/events":
                viewer_id = parse_qs(parsed.query).get("viewer", ["rhea"])[0]
                try:
                    return self._json({"events": engine.world_state(viewer_id)["events"]})
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
            if parsed.path == "/api/scheduler":
                return self._json({"wakes": runtime.scheduled_wakes()})
            return self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                body = self._read_json()
                if parsed.path == "/api/actions":
                    expected_version = body.get("expected_version")
                    if expected_version is not None and (
                        isinstance(expected_version, bool) or not isinstance(expected_version, int)
                    ):
                        return self._json({"error": "expected_version must be an integer"}, 400)
                    event = engine.apply_action(
                        actor_id=str(body.get("actor_id", "")),
                        action=body.get("action"),
                        expected_version=expected_version,
                        idempotency_key=str(body.get("idempotency_key", "")),
                    )
                    return self._json(
                        {"event": event, "state": runtime.world_state_for(str(body["actor_id"]))}
                    )
                if parsed.path == "/api/agent-turn":
                    result = runtime.run_turn(
                        agent_id=str(body.get("agent_id", "")),
                        user_input=body.get("input", ""),
                    )
                    return self._json(result)
                if parsed.path == "/api/scheduler/queue-demo":
                    return self._json({"queued": runtime.queue_demo_wakes()})
                if parsed.path == "/api/scheduler/run-due":
                    limit = body.get("limit", 2)
                    if isinstance(limit, bool) or not isinstance(limit, int):
                        return self._json({"error": "limit must be an integer"}, 400)
                    return self._json(runtime.run_due_wakes(limit=limit))
                return self._json({"error": "not found"}, 404)
            except ActionRejected as error:
                return self._json({"error": str(error)}, 409)
            except GLMError as error:
                return self._json({"error": str(error)}, 503)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError):
                return self._json({"error": "request body must be valid JSON"}, 400)
            except Exception as error:
                print(f"Night Country request failed: {type(error).__name__}")
                return self._json({"error": "internal server error"}, 500)

        def _read_json(self) -> dict[str, object]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValueError("invalid content length") from None
            if length <= 0 or length > 65536:
                raise ValueError("request body size is invalid")
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("request body must be an object")
            return value

        def _static(self, name: str) -> None:
            path = WEB_ROOT / name
            try:
                data = path.read_bytes()
            except OSError:
                return self._json({"error": "application asset not found"}, 404)
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, value: object, status: int = 200) -> None:
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.engine = engine
    server.scheduler = scheduler
    server.runtime = runtime
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Night Country world.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="data/night_country.sqlite3")
    args = parser.parse_args()
    server = create_server(host=args.host, port=args.port, database_path=args.db)
    print(f"Night Country is ready at http://{args.host}:{args.port}")
    if not GLMClient().is_configured:
        print("GLM agent turns are disabled; set GLM_API_KEY in the server environment.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Night Country.")
    finally:
        server.server_close()
        server.engine.close()
        server.scheduler.close()


if __name__ == "__main__":
    main()
