from __future__ import annotations

import argparse
import ipaddress
import json
import mimetypes
import select
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .browser_access import BrowserRoutes
from .creator import CreatorRoutes
from .world_host import WorldHost
from .engine import ActionRejected
from .glm import GLMClient, GLMError
from .control import PolicyError


WEB_ROOT = Path(__file__).resolve().parent.parent / "web"
SSE_WRITE_TIMEOUT = 3.0


class LoopbackIPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    database_path: str | Path = "data/night_country.sqlite3",
    lanternflower_path: str | Path | None = None,
    trusted_hosts: tuple[str, ...] = (),
) -> ThreadingHTTPServer:
    # This API trusts a local operator. Validate before creating a database or
    # worker and bind the validated literal, not a re-resolvable hostname.
    try:
        address = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    except ValueError:
        raise ValueError("host must be a loopback address or localhost") from None
    if not address.is_loopback:
        raise ValueError("host must be a loopback address or localhost")
    if (
        lanternflower_path
        and Path(lanternflower_path).resolve() == Path(database_path).resolve()
    ):
        raise ValueError("Each world requires a separate database.")
    station = WorldHost("station", database_path)
    worlds = {"station": station}
    if lanternflower_path:
        try:
            worlds["lanternflower"] = WorldHost("lanternflower", lanternflower_path)
        except Exception:
            station.close()
            raise

    class Handler(BrowserRoutes, CreatorRoutes, BaseHTTPRequestHandler):
        server_version = "NightCountry/0.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _world_path(self):
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or hosts[0].lower() not in self.server.trusted_hosts:
                self._json({"error": "Unrecognized HTTP host"}, 421)
                return None
            parsed = urlparse(self.path)
            self.world = station
            if parsed.path.startswith("/worlds/"):
                _, _, key, rest = (parsed.path.split("/", 3) + [""])[:4]
                if key not in worlds:
                    self._json({"error": "Unknown world"}, 404)
                    return None
                self.world = worlds[key]
                parsed = parsed._replace(path="/" + rest)
            return parsed

        def do_GET(self) -> None:
            parsed = self._world_path()
            if parsed is None:
                return
            engine, runtime, client = (
                self.world.engine,
                self.world.runtime,
                self.world.client,
            )
            state_for = self.world.state_for
            if parsed.path == "/api/workspace":
                return self._json(
                    {
                        "active": self.world.key,
                        "worlds": [w.description() for w in worlds.values()],
                    }
                )
            if parsed.path.startswith("/api/creator/"):
                return self._creator("GET", parsed.path)
            if parsed.path.startswith("/api/v1/"):
                return self._control("GET", parsed, None)
            if parsed.path == "/":
                if len(worlds) > 1 and not self.path.startswith("/worlds/"):
                    self.send_response(302)
                    self.send_header("Location", "/worlds/station/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._static("index.html")
            if parsed.path.startswith("/static/"):
                name = parsed.path.removeprefix("/static/")
                if name in {
                    "app.js",
                    "catalog.js",
                    "scene-model.js",
                    "scenery.js",
                    "styles.css",
                    "workspace.js",
                    "creator.js",
                    "workspace.css",
                    "town-cjk.woff",
                    "CJK-FONT-LICENSE.txt",
                }:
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
                viewer_id = parse_qs(parsed.query).get(
                    "viewer", [self.world.default_viewer]
                )[0]
                try:
                    state = state_for(viewer_id)
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
                return self._json(state)
            if parsed.path == "/api/events":
                params = parse_qs(parsed.query)
                viewer_id = params.get("viewer", [self.world.default_viewer])[0]
                try:
                    if "after_seq" not in params:
                        return self._json(
                            {"events": engine.world_state(viewer_id)["events"]}
                        )
                    cursor = int(params["after_seq"][0])
                    limit = int(params.get("limit", ["50"])[0])
                    result = engine.events_after(viewer_id, cursor, limit=limit)
                    return self._json({"viewer": viewer_id, **result})
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
                except ValueError:
                    return self._json(
                        {"error": "after_seq and limit must be integers"}, 400
                    )
            if parsed.path == "/api/updates":
                params = parse_qs(parsed.query)
                if "viewer" not in params:
                    return self._json({"error": "viewer is required"}, 400)
                viewer_id = params["viewer"][0]
                try:
                    cursor = int(params.get("after_seq", ["0"])[0])
                    wait_ms = min(25000, max(0, int(params.get("wait_ms", ["0"])[0])))
                    started = time.monotonic()
                    result = engine.events_after(viewer_id, cursor)
                    while (
                        not result["events"]
                        and result["next_cursor"] == cursor
                        and time.monotonic() - started < wait_ms / 1000
                    ):
                        time.sleep(0.1)
                        result = engine.events_after(viewer_id, cursor)
                    return self._json({"viewer": viewer_id, **result})
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
                except ValueError:
                    return self._json(
                        {"error": "after_seq and wait_ms must be integers"}, 400
                    )
            if parsed.path == "/api/stream":
                params = parse_qs(parsed.query)
                if "viewer" not in params:
                    return self._json({"error": "viewer is required"}, 400)
                viewer_id = params["viewer"][0]
                try:
                    cursor = int(
                        self.headers.get("Last-Event-ID")
                        or params.get("after_seq", ["0"])[0]
                    )
                    if not 0 <= cursor <= 2**63 - 1:
                        raise ValueError("cursor out of bounds")
                    engine.agent_profile(viewer_id)
                    return self._event_stream(viewer_id, cursor)
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
                except ValueError:
                    return self._json({"error": "after_seq must be an integer"}, 400)
            if parsed.path == "/api/simulation/status":
                return self._json(self.world.simulation.overview())
            if parsed.path == "/api/context":
                try:
                    owner = parse_qs(parsed.query).get("viewer", [self.world.default_viewer])[0]
                    return self._json(self.world.simulation.agent_context(owner))
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
            if parsed.path == "/api/scheduler":
                return self._json({"wakes": runtime.scheduled_wakes()})
            if parsed.path.startswith("/api/conversations/"):
                parts = parsed.path.strip("/").split("/")
                params = parse_qs(parsed.query)
                if len(parts) != 3 or "viewer" not in params:
                    return self._json(
                        {"error": "viewer and conversation agent are required"}, 400
                    )
                try:
                    cursor = int(params.get("after_seq", ["0"])[0])
                    return self._json(
                        engine.conversation(parts[2], params["viewer"][0], cursor)
                    )
                except ValueError:
                    return self._json({"error": "after_seq must be an integer"}, 400)
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
            if parsed.path == "/api/world/growth/requests":
                params = parse_qs(parsed.query)
                try:
                    return self._json(
                        engine.growth_requests(
                            params["viewer"][0], int(params.get("after_seq", ["0"])[0])
                        )
                    )
                except (KeyError, ValueError, ActionRejected) as error:
                    return self._json({"error": str(error)}, 400)
            if parsed.path == "/api/memory/notebook":
                params = parse_qs(parsed.query)
                try:
                    viewer = params["viewer"][0]
                    return self._json(
                        engine.memory_notebook(viewer, params.get("owner", [viewer])[0])
                    )
                except (KeyError, ActionRejected) as error:
                    return self._json({"error": str(error)}, 400)
            if parsed.path == "/api/memory":
                params = parse_qs(parsed.query)
                if "viewer" not in params:
                    return self._json({"error": "viewer is required"}, 400)
                try:
                    result = engine.recall_memory(
                        params["viewer"][0],
                        params.get("query", [""])[0],
                        limit=int(params.get("limit", ["10"])[0]),
                        token_budget=int(params.get("token_budget", ["1200"])[0]),
                        layer=params.get("layer", [None])[0],
                    )
                    result["last_turn_manifest"] = engine.latest_context(
                        params["viewer"][0]
                    )
                    return self._json(result)
                except ValueError:
                    return self._json(
                        {"error": "limit and token_budget must be integers"}, 400
                    )
                except ActionRejected as error:
                    return self._json({"error": str(error)}, 404)
            return self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            parsed = self._world_path()
            if parsed is None:
                return
            engine, runtime, simulation = (
                self.world.engine,
                self.world.runtime,
                self.world.simulation,
            )
            state_for = self.world.state_for
            if parsed.path.startswith("/api/creator/"):
                return self._creator("POST", parsed.path)
            try:
                if self.headers.get_content_type() != "application/json":
                    return self._json(
                        {"error": "Content-Type must be application/json"}, 415
                    )
                body = self._read_json()
                if parsed.path.startswith("/api/v1/"):
                    return self._control("POST", parsed, body)
                if parsed.path == "/api/actions":
                    expected_version = body.get("expected_version")
                    if expected_version is not None and (
                        isinstance(expected_version, bool)
                        or not isinstance(expected_version, int)
                    ):
                        return self._json(
                            {"error": "expected_version must be an integer"}, 400
                        )
                    event = runtime.apply_action(
                        actor_id=str(body.get("actor_id", "")),
                        action=body.get("action"),
                        expected_version=expected_version,
                        idempotency_key=str(body.get("idempotency_key", "")),
                    )
                    return self._json(
                        {"event": event, "state": state_for(str(body["actor_id"]))}
                    )
                if parsed.path == "/api/agent-turn":
                    result = runtime.run_turn(
                        agent_id=str(body.get("agent_id", "")),
                        user_input=body.get("input", ""),
                    )
                    result["state"] = state_for(str(body["agent_id"]))
                    return self._json(result)
                if parsed.path == "/api/scheduler/queue-demo":
                    return self._json({"queued": runtime.queue_demo_wakes()})
                if parsed.path == "/api/scheduler/run-due":
                    limit = body.get("limit", 2)
                    if isinstance(limit, bool) or not isinstance(limit, int):
                        return self._json({"error": "limit must be an integer"}, 400)
                    return self._json(simulation.step(limit))
                if parsed.path == "/api/simulation/start":
                    return self._json(
                        {"simulation": simulation.start(body.get("model_call_budget"))}
                    )
                if parsed.path == "/api/simulation/pause":
                    return self._json({"simulation": simulation.pause(bounded_only=True)})
                if parsed.path == "/api/simulation/step":
                    if simulation.state()["status"] == "RUNNING":
                        return self._json(
                            {"error": "pause simulation before a manual step"}, 409
                        )
                    limit = body.get("max_turns")
                    if isinstance(limit, bool) or not isinstance(limit, int):
                        return self._json(
                            {"error": "max_turns must be an integer"}, 400
                        )
                    return self._json(simulation.step(limit))
                if parsed.path == "/api/world/growth/requests":
                    return self._json(
                        engine.request_growth(
                            viewer_id=body.get("viewer"),
                            origin_place_id=body.get("origin_place_id"),
                            requested_depth=body.get("requested_depth", 1),
                            max_new_places=body.get("max_new_places", 1),
                            reason=body.get("reason", ""),
                            idempotency_key=body.get("idempotency_key", ""),
                        )
                    )
                if parsed.path.startswith("/api/world/growth/requests/"):
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) == 6 and parts[5] == "approve":
                        return self._json(
                            engine.approve_growth(
                                viewer_id=body.get("viewer"),
                                request_id=parts[4],
                                place=body.get("place"),
                            )
                        )
                    if len(parts) == 6 and parts[5] == "reject":
                        return self._json(
                            engine.reject_growth(body.get("viewer"), parts[4])
                        )
                    return self._json({"error": "unknown growth operation"}, 404)
                if parsed.path == "/api/memory/reflect":
                    viewer_id = body.get("viewer")
                    if not isinstance(viewer_id, str) or not viewer_id:
                        return self._json({"error": "viewer is required"}, 400)
                    cursor = body.get("source_cursor")
                    if isinstance(cursor, bool) or not isinstance(cursor, int):
                        return self._json(
                            {"error": "source_cursor must be an integer"}, 400
                        )
                    return self._json(
                        {"reflection": engine.reflect_memory(viewer_id, cursor)}
                    )
                if parsed.path == "/api/memory/rebuild":
                    return self._json(
                        {"indexed": engine.rebuild_memory_index(body.get("viewer"))}
                    )
                if parsed.path.startswith(
                    "/api/conversations/"
                ) and parsed.path.endswith("/messages"):
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) != 4:
                        return self._json({"error": "invalid conversation route"}, 404)
                    agent_id = parts[2]
                    viewer_id = body.get("viewer")
                    message_text = body.get("text")
                    idempotency_key = body.get("idempotency_key")
                    if not isinstance(viewer_id, str) or not isinstance(
                        message_text, str
                    ):
                        return self._json(
                            {"error": "viewer and text are required"}, 400
                        )
                    if not isinstance(idempotency_key, str):
                        return self._json({"error": "idempotency_key is required"}, 400)
                    message = engine.append_conversation_message(
                        owner_id=agent_id,
                        viewer_id=viewer_id,
                        sender_id="user",
                        text=message_text,
                        idempotency_key=idempotency_key,
                    )
                    turn = runtime.run_turn(
                        agent_id=agent_id,
                        user_input=message_text,
                        conversation_id=str(message["conversation_id"]),
                        run_key=message["message"]["message_id"],
                    )
                    turn["state"] = state_for(agent_id)
                    return self._json(
                        {
                            "conversation_id": message["conversation_id"],
                            "created": message["created"],
                            "message": message["message"],
                            "turn": turn,
                            "conversation": engine.conversation(
                                agent_id, viewer_id, newest=True
                            ),
                        }
                    )
                return self._json({"error": "not found"}, 404)
            except ActionRejected as error:
                return self._json({"error": str(error)}, 409)
            except GLMError as error:
                return self._json({"error": str(error)}, 503)
            except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
                return self._json({"error": "request body must be valid JSON"}, 400)
            except ValueError as error:
                return self._json({"error": str(error)}, 400)
            except Exception as error:
                print(f"Night Country request failed: {type(error).__name__}")
                return self._json({"error": "internal server error"}, 500)

        def _control(self, method, parsed, body):
            try:
                return self._browser_control(method, parsed, body)
            except PolicyError as exc:
                return self._json({"error": str(exc)}, exc.status)
            except (ValueError, TypeError):
                return self._json({"error": "invalid operation arguments"}, 400)
            except Exception:
                return self._json({"error": "operation unavailable"}, 503)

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
            content_type = (
                mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            )
            self.send_response(200)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _event_stream(self, viewer_id: str, cursor: int) -> None:
            engine = self.world.engine
            if cursor < 0:
                return self._json({"error": "after_seq must be non-negative"}, 400)
            self.connection.settimeout(SSE_WRITE_TIMEOUT)
            self.close_connection = True
            deadline = time.monotonic() + 30
            heartbeat = time.monotonic() + 10
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                while time.monotonic() < deadline:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        return
                    result = engine.events_after(viewer_id, cursor)
                    next_cursor = int(result["next_cursor"])
                    if next_cursor != cursor or result["events"]:
                        payload = {"viewer": viewer_id, **result}
                        data = json.dumps(
                            payload, ensure_ascii=False, separators=(",", ":")
                        )
                        self.wfile.write(
                            f"id: {next_cursor}\nevent: update\ndata: {data}\n\n".encode(
                                "utf-8"
                            )
                        )
                        self.wfile.flush()
                        cursor = next_cursor
                        heartbeat = time.monotonic() + 10
                    elif time.monotonic() >= heartbeat:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
                        heartbeat = time.monotonic() + 10
                    time.sleep(0.25)
            except OSError:
                return

        def _json(self, value: object, status: int = 200, *, cookie=None) -> None:
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    server_type = LoopbackIPv6Server if address.version == 6 else ThreadingHTTPServer
    try:
        server = server_type((str(address), port), Handler)
    except Exception:
        for world in worlds.values():
            world.close()
        raise
    server.daemon_threads = True
    literal = f"[{address}]" if address.version == 6 else str(address)
    loopback_names = {"localhost", literal}
    server.trusted_hosts = (
        loopback_names
        | {f"{name}:{server.server_port}" for name in loopback_names}
        | {name.lower() for name in trusted_hosts}
    )
    server.worlds = worlds
    for world in worlds.values():
        world.simulation.recover()
    # Preserve the original single-world embedding interface.
    for service in ("engine", "scheduler", "creator", "runtime", "simulation", "ops"):
        setattr(server, service, getattr(station, service))
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Night Country world.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="data/night_country.sqlite3")
    parser.add_argument(
        "--lanternflower-db", help="optional separate Lanternflower save"
    )
    parser.add_argument(
        "--single-world", action="store_true", help="serve only the --db save"
    )
    parser.add_argument(
        "--trusted-host",
        action="append",
        default=[],
        help="exact additional Host (with port if needed) of an authenticated proxy",
    )
    args = parser.parse_args()
    db = Path(args.db)
    novel = (
        None
        if args.single_world
        else (args.lanternflower_db or db.with_name(db.stem + "-lanternflower.sqlite3"))
    )
    server = create_server(
        host=args.host,
        port=args.port,
        database_path=args.db,
        lanternflower_path=novel,
        trusted_hosts=tuple(args.trusted_host),
    )
    print(f"Night Country is ready at http://{args.host}:{args.port}")
    if not GLMClient().is_configured:
        print(
            "GLM agent turns are disabled; set GLM_API_KEY in the server environment."
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Night Country.")
    finally:
        server.server_close()
        for instance in server.worlds.values():
            instance.close()


if __name__ == "__main__":
    main()
