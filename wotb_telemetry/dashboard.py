"""Local live web dashboard for the watcher.

Standard library only: a threaded ``http.server`` bound to localhost serves a
self-contained HTML page and local JSON/SSE endpoints:

- ``GET /api/state``: latest watcher/battle state;
- ``GET /api/events?after=SEQ&limit=N``: bounded normalized event history;
- ``GET /api/movement?battle_id=ID``: post-battle replay movement payload;
- ``GET /api/live-replay?battle_id=ID``: latest visibility-gated live tracks/actions;
- ``GET /api/stream?after=SEQ``: Server-Sent Events (``state``, ``event``,
  ``snapshot``, ``movement``, ``live_replay``, plus keepalive comments).

The server is read-only and local; it never accepts writes or modifies client
files. The ``LiveDashboard`` object is attached to a running ``Watcher`` and
receives normalized events/state/snapshots through simple method calls.
"""

from __future__ import annotations

import json
import queue
import socket
import threading
import time
import webbrowser
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from .minimap import MapRegistry, inject_minimap_bridge, safe_minimap_file

from .util import iso_utc, utc_now

MAX_EVENT_HISTORY = 2000
MAX_SNAPSHOT_HISTORY = 600
MAX_MOVEMENT_PAYLOADS = 4
MAX_LIVE_REPLAY_PAYLOADS = 4
SUBSCRIBER_QUEUE_SIZE = 4096
SSE_KEEPALIVE_SECONDS = 10.0


class DashboardHub:
    """Thread-safe in-memory fan-out for events, snapshots and state."""

    def __init__(
        self,
        *,
        run_dir: Path | str,
        source_log: Path | str,
        max_events: int = MAX_EVENT_HISTORY,
    ):
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(1, max_events))
        self._snapshots: deque[dict[str, Any]] = deque(maxlen=MAX_SNAPSHOT_HISTORY)
        self._movement_payloads: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._live_replay_payloads: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._subscribers: list[queue.Queue[Any]] = []
        self._seq = 0
        self._closed = False
        run_path = Path(run_dir)
        self._base_state: dict[str, Any] = {
            "run": {
                "run_id": run_path.name,
                "run_dir": str(run_path),
                "source_log": str(source_log),
                "started_at": iso_utc(utc_now()),
            },
        }
        self._state: dict[str, Any] = {
            **self._base_state,
            "server_time": iso_utc(utc_now()),
            "seq": 0,
            "latest_snapshot": None,
            "movement": {
                "battle_id": None,
                "status": "idle",
                "reason": None,
            },
            "live_replay": {
                "battle_id": None,
                "status": "idle",
                "reason": None,
                "provenance": "unavailable",
            },
        }

    # ---------------------------------------------------------------- publish
    def publish_event(self, event: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                return {}
            self._seq += 1
            record = dict(event)
            record["seq"] = self._seq
            self._events.append(record)
            self._state = {
                **self._state,
                "server_time": iso_utc(utc_now()),
                "seq": self._seq,
            }
            self._broadcast_locked(("event", record))
            return record

    def publish_state(self, update: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                return {}
            merged = {**self._state, **update}
            if isinstance(update.get("run"), dict):
                merged["run"] = {**self._base_state["run"], **update["run"]}
            else:
                merged["run"] = self._base_state["run"]
            merged["server_time"] = iso_utc(utc_now())
            merged["seq"] = self._seq
            self._state = merged
            self._broadcast_locked(("state", merged))
            return merged

    def publish_snapshot(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
            self._snapshots.append(snapshot)
            self._state = {
                **self._state,
                "latest_snapshot": snapshot,
                "server_time": iso_utc(utc_now()),
            }
            self._broadcast_locked(("snapshot", snapshot))
            self._broadcast_locked(("state", self._state))

    def publish_movement(
        self,
        status: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Publish a movement status change and optional ready payload."""
        status_copy = dict(status)
        with self._lock:
            if self._closed:
                return
            if payload is not None:
                battle_id = payload.get("battle_id") or status_copy.get("battle_id")
                if battle_id:
                    self._movement_payloads[str(battle_id)] = payload
                    self._movement_payloads.move_to_end(str(battle_id))
                    while len(self._movement_payloads) > MAX_MOVEMENT_PAYLOADS:
                        self._movement_payloads.popitem(last=False)
            self._state = {
                **self._state,
                "movement": status_copy,
                "server_time": iso_utc(utc_now()),
            }
            self._broadcast_locked(
                ("movement", {"status": status_copy, "payload": payload})
            )

    def publish_live_replay(
        self,
        status: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Cache the latest visibility-gated live replay and notify clients."""
        status_copy = dict(status)
        with self._lock:
            if self._closed:
                return
            battle_id = status_copy.get("battle_id")
            if payload is not None and battle_id:
                self._live_replay_payloads[str(battle_id)] = payload
                self._live_replay_payloads.move_to_end(str(battle_id))
                while len(self._live_replay_payloads) > MAX_LIVE_REPLAY_PAYLOADS:
                    self._live_replay_payloads.popitem(last=False)
            self._state = {
                **self._state,
                "live_replay": status_copy,
                "server_time": iso_utc(utc_now()),
            }
            # Keep large trajectory arrays out of SSE. Clients fetch the latest
            # snapshot from /api/live-replay after this lightweight notification.
            self._broadcast_locked(("live_replay", {"status": status_copy}))

    def publish_live_positions(self, payload: dict[str, Any]) -> None:
        """Broadcast only the newest visibility-gated vehicle positions."""
        if not payload or not payload.get("battle_id"):
            return
        with self._lock:
            if self._closed:
                return
            self._broadcast_locked(("live_positions", payload))

    # ------------------------------------------------------------------- read
    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._state

    def get_events(self, *, after: int = 0, limit: int = 500) -> dict[str, Any]:
        with self._lock:
            items = [item for item in self._events if item.get("seq", 0) > after]
            if limit >= 0:
                items = items[-limit:] if limit else []
            return {"seq": self._seq, "events": items}

    def get_snapshots(self, *, limit: int = 100) -> dict[str, Any]:
        with self._lock:
            items = list(self._snapshots)
            if limit >= 0:
                items = items[-limit:] if limit else []
            return {"count": len(self._snapshots), "snapshots": items}

    def get_movement(self, *, battle_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            status = dict(self._state.get("movement") or {})
            if battle_id is None:
                battle_id = status.get("battle_id")
            if battle_id is not None:
                payload = self._movement_payloads.get(str(battle_id))
                if payload is not None:
                    return payload
            if (
                battle_id is not None
                and status.get("battle_id") == battle_id
                and status.get("status") not in (None, "idle")
            ):
                return dict(status)
            return {
                "battle_id": battle_id,
                "status": "idle" if battle_id is None else "unavailable",
                "reason": None
                if battle_id is None
                else "для этого боя в дашборде нет данных о движении",
                "provenance": "unavailable",
            }

    def get_live_replay(self, *, battle_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            status = dict(self._state.get("live_replay") or {})
            if battle_id is None:
                battle_id = status.get("battle_id")
            if battle_id is not None:
                payload = self._live_replay_payloads.get(str(battle_id))
                if payload is not None:
                    return payload
            if (
                battle_id is not None
                and status.get("battle_id") == battle_id
                and status.get("status") not in (None, "idle")
            ):
                return status
            return {
                "battle_id": battle_id,
                "status": "idle" if battle_id is None else "unavailable",
                "reason": None if battle_id is None else "для этого боя нет live-данных реплея",
                "provenance": "unavailable",
            }

    # -------------------------------------------------------------- subscribe
    def subscribe(
        self, *, after: int = 0
    ) -> tuple[queue.Queue[Any], list[dict[str, Any]], dict[str, Any]]:
        """Atomically register a queue, snapshot backlog and current state."""
        with self._lock:
            subscriber: queue.Queue[Any] = queue.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
            self._subscribers.append(subscriber)
            backlog = [item for item in self._events if item.get("seq", 0) > after]
            return subscriber, backlog, self._state

    def unsubscribe(self, subscriber: queue.Queue[Any]) -> None:
        with self._lock:
            try:
                self._subscribers.remove(subscriber)
            except ValueError:
                pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
            self._subscribers.clear()
        for subscriber in subscribers:
            self._signal_subscriber(subscriber, drain=False)

    @staticmethod
    def _signal_subscriber(subscriber: queue.Queue[Any], *, drain: bool) -> None:
        """Deliver an end-of-stream sentinel even when the queue is full."""
        if drain:
            while True:
                try:
                    subscriber.get_nowait()
                except queue.Empty:
                    break
        try:
            subscriber.put_nowait(None)
        except queue.Full:
            try:
                subscriber.get_nowait()
            except queue.Empty:
                return
            try:
                subscriber.put_nowait(None)
            except queue.Full:
                pass

    def _broadcast_locked(self, message: tuple[str, Any]) -> None:
        dead: list[queue.Queue[Any]] = []
        for subscriber in self._subscribers:
            try:
                subscriber.put_nowait(message)
            except queue.Full:
                dead.append(subscriber)
        for subscriber in dead:
            # A slow/stalled consumer is disconnected; the SSE handler sees
            # the sentinel and ends the response, after which EventSource
            # reconnects with Last-Event-ID and resynchronizes from backlog.
            try:
                self._subscribers.remove(subscriber)
            except ValueError:
                pass
            self._signal_subscriber(subscriber, drain=True)


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode(
        "utf-8"
    )


def _int_query(query: dict[str, list[str]], name: str, default: int) -> int:
    values = query.get(name)
    if not values:
        return default
    try:
        return int(values[0])
    except (TypeError, ValueError):
        return default


class _DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "WotbTelemetryDashboard/1.0"

    @property
    def dashboard(self) -> "LiveDashboard":
        return self.server.dashboard  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # -------------------------------------------------------------- responses
    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_json(self, status: int, payload: Any) -> None:
        self._send_bytes(status, "application/json; charset=utf-8", _json_bytes(payload))

    # -------------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        dashboard = self.dashboard
        hub = dashboard.hub
        if path == "/api/minimap":
            map_values = query.get("map", [])
            mode_values = query.get("mode", [])
            id_values = query.get("map_id", [])
            result = dashboard.map_registry.resolve(
                map_values[0] if map_values else None,
                mode_values[0] if mode_values else None,
                map_id=id_values[0] if id_values else None,
            )
            # Availability failures are valid resolver responses, not server errors.
            self._send_json(200, result)
            return
        if path == "/minimap-bridge.js":
            bridge_path = Path(__file__).with_name("minimap_bridge.js")
            try:
                bridge_bytes = bridge_path.read_bytes()
            except OSError:
                self._send_json(404, {"error": "bridge_missing", "reason": "Файл minimap_bridge.js не найден."})
                return
            self._send_bytes(
                200,
                "application/javascript; charset=utf-8",
                bridge_bytes,
                extra_headers={"Content-Security-Policy": "default-src 'self' data:; img-src 'self' data:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'"},
            )
            return
        if path.startswith("/minimaps/"):
            filename = unquote(path[len("/minimaps/"):])
            try:
                minimap_path = safe_minimap_file(dashboard.minimap_dir, filename)
                minimap_bytes = inject_minimap_bridge(minimap_path.read_bytes())
            except FileNotFoundError:
                self._send_json(404, {"error": "minimap_missing", "reason": "HTML-миникарта не найдена."})
                return
            except (ValueError, OSError) as exc:
                self._send_json(400, {"error": "invalid_minimap_path", "reason": str(exc)})
                return
            self._send_bytes(
                200,
                "text/html; charset=utf-8",
                minimap_bytes,
                extra_headers={
                    "Content-Security-Policy": "default-src 'self' data:; img-src 'self' data:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'",
                    "X-Frame-Options": "SAMEORIGIN",
                },
            )
            return
        if path in ("/", "/index.html"):
            self._send_bytes(200, "text/html; charset=utf-8", dashboard.html_bytes)
            return
        if path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "server_time": iso_utc(utc_now()),
                    "run_id": hub.get_state().get("run", {}).get("run_id"),
                    "seq": hub.seq,
                },
            )
            return
        if path == "/api/state":
            self._send_json(200, hub.get_state())
            return
        if path == "/api/events":
            after = max(0, _int_query(query, "after", 0))
            limit = _int_query(query, "limit", 500)
            limit = max(0, min(limit, MAX_EVENT_HISTORY))
            self._send_json(200, hub.get_events(after=after, limit=limit))
            return
        if path == "/api/snapshots":
            limit = _int_query(query, "limit", 100)
            limit = max(0, min(limit, MAX_SNAPSHOT_HISTORY))
            self._send_json(200, hub.get_snapshots(limit=limit))
            return
        if path == "/api/movement":
            values = query.get("battle_id")
            battle_id = values[0] if values else None
            self._send_json(200, hub.get_movement(battle_id=battle_id))
            return
        if path == "/api/live-replay":
            values = query.get("battle_id")
            battle_id = values[0] if values else None
            self._send_json(200, hub.get_live_replay(battle_id=battle_id))
            return
        if path == "/api/stream":
            self._stream_sse(query)
            return
        self._send_json(404, {"error": "not found", "path": path})

    # ------------------------------------------------------------------- SSE
    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
        self.wfile.flush()

    def _write_sse(self, event: str, payload: Any, event_id: int | None = None) -> None:
        lines: list[str] = []
        if event_id is not None:
            lines.append(f"id: {event_id}")
        lines.append(f"event: {event}")
        data = _json_bytes(payload).decode("utf-8")
        for line in data.splitlines() or [""]:
            lines.append(f"data: {line}")
        self._write_chunk(("\n".join(lines) + "\n\n").encode("utf-8"))

    def _stream_sse(self, query: dict[str, list[str]]) -> None:
        hub = self.dashboard.hub
        after = max(0, _int_query(query, "after", 0))
        header = self.headers.get("Last-Event-ID")
        if header:
            try:
                after = max(after, int(header))
            except ValueError:
                pass
        subscriber, backlog, state = hub.subscribe(after=after)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._write_chunk(b"retry: 1500\n\n")
            self._write_sse("state", state)
            for record in backlog:
                self._write_sse("event", record, event_id=record.get("seq"))
            last_keepalive = time.monotonic()
            while not hub.closed:
                try:
                    item = subscriber.get(timeout=0.5)
                except queue.Empty:
                    if time.monotonic() - last_keepalive >= SSE_KEEPALIVE_SECONDS:
                        self._write_chunk(b": keepalive\n\n")
                        last_keepalive = time.monotonic()
                    continue
                if item is None:
                    break
                kind, payload = item
                if kind == "event":
                    self._write_sse("event", payload, event_id=payload.get("seq"))
                elif kind in ("state", "snapshot", "movement", "live_replay", "live_positions"):
                    self._write_sse(kind, payload)
                last_keepalive = time.monotonic()
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            hub.unsubscribe(subscriber)
            self.close_connection = True


class _DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR permits a second listener on the same port, so
    # disable it to detect a busy port instead of silently sharing it.
    allow_reuse_address = False

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        dashboard: "LiveDashboard",
    ):
        super().__init__(address, handler)
        self.dashboard = dashboard


def _port_in_use(host: str, port: int) -> bool:
    """Return True if something already accepts connections on host:port.

    Windows allows a specific-address bind (127.0.0.1:8765) while another
    process holds a wildcard bind (0.0.0.0:8765 with SO_REUSEADDR), so bind
    alone is not enough to tell whether the port is free. A connect probe sees
    both wildcard and loopback listeners.
    """
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.25):
            return True
    except OSError:
        return False


class LiveDashboard:
    """Owns the HTTP server thread and exposes publish helpers for the watcher."""

    def __init__(
        self,
        *,
        run_dir: Path | str,
        source_log: Path | str,
        host: str = "127.0.0.1",
        port: int = 8765,
        open_browser: bool = True,
        html_path: Path | None = None,
        minimap_dir: Path | str | None = None,
        registry_path: Path | str | None = None,
        map_registry_path: Path | None = None,
    ):
        self.host = host
        self.port = int(port)
        self.open_browser = bool(open_browser)
        self.hub = DashboardHub(run_dir=run_dir, source_log=source_log)
        self.minimap_dir = (minimap_dir or Path(__file__).with_name("minimaps")).resolve()
        registry_path = map_registry_path or Path(__file__).with_name("map_registry.json")
        self.minimap_registry = MapRegistry(registry_path, self.minimap_dir)
        self.minimap_bridge_path = Path(__file__).with_name("minimap_bridge.js")

        page = html_path or Path(__file__).with_name("dashboard.html")
        try:
            self.html_bytes = page.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"dashboard page missing: {page}") from exc
        self.minimap_dir = (
            Path(minimap_dir) if minimap_dir is not None
            else Path(__file__).with_name("minimaps")
        )
        self.minimap_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path = (
            Path(registry_path) if registry_path is not None
            else Path(__file__).with_name("map_registry.json")
        )
        self.map_registry = MapRegistry(self.registry_path, self.minimap_dir)
        self.server: _DashboardServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str | None = None

    def start(self) -> str:
        if self.server is not None:
            assert self.url is not None
            return self.url
        last_error: OSError | None = None
        attempts = 1 if self.port == 0 else 10
        server: _DashboardServer | None = None
        for offset in range(attempts):
            candidate = 0 if self.port == 0 else self.port + offset
            if candidate and _port_in_use(self.host, candidate):
                last_error = OSError(f"port {candidate} is already in use")
                continue
            try:
                server = _DashboardServer((self.host, candidate), _DashboardHandler, self)
                break
            except OSError as exc:
                last_error = exc
        if server is None:
            raise RuntimeError(
                f"cannot bind live dashboard on {self.host}:{self.port}: {last_error}"
            )
        self.server = server
        self.port = int(server.server_address[1])
        host_for_url = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        self.url = f"http://{host_for_url}:{self.port}/"
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="wotb-dashboard",
            daemon=True,
        )
        self._thread.start()
        if self.open_browser:
            try:
                webbrowser.open(self.url, new=2)
            except Exception:  # noqa: BLE001 - opening a browser is best-effort
                pass
        return self.url

    def stop(self) -> None:
        self.hub.close()
        server = self.server
        self.server = None
        if server is not None:
            try:
                server.shutdown()
            finally:
                server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=2.0)

    # -------------------------------------------------------- watcher bridge
    def publish_event(self, event: Any) -> dict[str, Any]:
        data = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        return self.hub.publish_event(data)

    def publish_state(self, state: dict[str, Any]) -> dict[str, Any]:
        return self.hub.publish_state(state)

    def publish_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.hub.publish_snapshot(snapshot)

    def publish_movement(
        self, status: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> None:
        self.hub.publish_movement(status, payload)

    def publish_live_replay(
        self, status: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> None:
        self.hub.publish_live_replay(status, payload)

    def publish_live_positions(self, payload: dict[str, Any]) -> None:
        self.hub.publish_live_positions(payload)

    def __enter__(self) -> "LiveDashboard":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()
