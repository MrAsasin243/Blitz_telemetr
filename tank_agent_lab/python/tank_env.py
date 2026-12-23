"""Synchronous Gymnasium-style client for Tank Agent Lab.

The adapter deliberately avoids a hard dependency on gymnasium. Its reset() and
step() return values follow the Gymnasium API so an optional wrapper can be added.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from websockets.sync.client import connect


class TankArenaEnv:
    """One controlled tank connected to the local simulator over WebSocket."""

    metadata = {"render_modes": ["human"], "render_fps": 20}

    def __init__(
        self,
        uri: str = "ws://127.0.0.1:8765/agent",
        entity_id: str = "A1",
        frames_per_step: int = 1,
        visibility_range: float = 72.0,
        timeout: float = 10.0,
    ) -> None:
        self.uri = uri
        self.entity_id = entity_id
        self.frames_per_step = max(1, int(frames_per_step))
        self.visibility_range = float(visibility_range)
        self.timeout = float(timeout)
        self._ws = None
        self.last_observation: dict[str, Any] | None = None
        self.map_geometry: dict[str, Any] | None = None
        self.episode_info: dict[str, Any] = {}

    def _connect(self) -> None:
        if self._ws is None:
            self._ws = connect(self.uri, open_timeout=self.timeout, close_timeout=2)

    def _send_receive(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._connect()
        assert self._ws is not None
        self._ws.send(json.dumps(payload, ensure_ascii=False))
        while True:
            raw = self._ws.recv(timeout=self.timeout)
            message = json.loads(raw)
            if message.get("type") == "error":
                raise RuntimeError(message.get("error", "Unknown simulator error"))
            if message.get("type") in {"reset_result", "step_result", "observation", "telemetry"}:
                return message
            # Initial snapshot and server_info are informational; keep waiting.

    def reset(self, *, seed: int | None = None, options: dict | None = None):
        """Start a deterministic episode and return (observation, info)."""
        payload = {
            "type": "reset",
            "controlled_entity": self.entity_id,
            "observation_options": {"visibility_range": self.visibility_range},
        }
        if seed is not None:
            payload["seed"] = int(seed)
        if options:
            payload["options"] = options
        result = self._send_receive(payload)
        self.last_observation = result["observation"]
        self.episode_info = result.get("info", {})
        self.map_geometry = self.episode_info.get("map_geometry")
        return self.last_observation, self.episode_info

    def step(self, action: dict[str, Any] | dict[str, dict[str, Any]]):
        """Advance the environment; returns obs, reward, terminated, truncated, info.

        A single action controls ``entity_id``. To control multiple allied tanks,
        pass a mapping such as {"A1": action1, "A2": action2}.
        """
        if action and all(isinstance(v, dict) for v in action.values()):
            actions = action
        else:
            actions = {self.entity_id: action}
        result = self._send_receive({
            "type": "step",
            "actions": actions,
            "frames": self.frames_per_step,
            "controlled_entity": self.entity_id,
            "observation_options": {"visibility_range": self.visibility_range},
        })
        self.last_observation = result["observation"]
        info = dict(result.get("info", {}))
        info["reward_by_entity"] = result.get("reward_by_entity", {})
        return (
            self.last_observation,
            float(result.get("reward", 0.0)),
            bool(result.get("terminated", False)),
            bool(result.get("truncated", False)),
            info,
        )

    def observe(self) -> dict[str, Any]:
        result = self._send_receive({"type": "observe", "entity_id": self.entity_id,
                                     "observation_options": {"visibility_range": self.visibility_range}})
        self.last_observation = result["observation"]
        return self.last_observation

    def get_map_geometry(self) -> dict[str, Any]:
        """Return static map geometry, heightmap and navigation grid from reset()."""
        if self.map_geometry is None:
            raise RuntimeError("Call reset() before requesting map geometry.")
        return self.map_geometry

    def terrain_height_at(self, x: float, z: float) -> float:
        """Bilinearly sample the map heightmap using the simulator's X-major order."""
        heightmap = self.get_map_geometry().get("heightmap")
        if not heightmap:
            raise RuntimeError("This map does not provide a heightmap.")

        def locate(coords: list[float], value: float) -> tuple[int, float]:
            if len(coords) < 2:
                return 0, 0.0
            if value <= coords[0]:
                return 0, 0.0
            if value >= coords[-1]:
                return len(coords) - 2, 1.0
            lo, hi = 0, len(coords) - 1
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if coords[mid] <= value:
                    lo = mid
                else:
                    hi = mid
            fraction = (value - coords[lo]) / (coords[lo + 1] - coords[lo])
            return lo, fraction

        ix, tx = locate(heightmap["x_coordinates"], float(x))
        iz, tz = locate(heightmap["z_coordinates"], float(z))
        width = int(heightmap["width"])
        values = heightmap["values"]
        at = lambda x_index, z_index: float(values[x_index * width + z_index])
        h00, h01 = at(ix, iz), at(ix, iz + 1)
        h10, h11 = at(ix + 1, iz), at(ix + 1, iz + 1)
        h0 = h00 + (h01 - h00) * tz
        h1 = h10 + (h11 - h10) * tz
        return h0 + (h1 - h0) * tx

    def is_navigation_cell_open(self, x: float, z: float) -> bool:
        """Check whether a world coordinate belongs to a traversable nav cell."""
        grid = self.get_map_geometry().get("navigation_grid")
        if not grid:
            raise RuntimeError("This map does not provide a navigation grid.")
        col = int((float(x) - float(grid["origin_x"])) // float(grid["cell_size"]))
        row = int((float(z) - float(grid["origin_z"])) // float(grid["cell_size"]))
        if col < 0 or row < 0 or col >= int(grid["cols"]) or row >= int(grid["rows"]):
            return False
        return not bool(grid["blocked"][row * int(grid["cols"]) + col])

    def navigation_component_at(self, x: float, z: float) -> int | None:
        """Return the connected walkable component ID, or None if blocked/outside."""
        grid = self.get_map_geometry().get("navigation_grid")
        if not grid:
            raise RuntimeError("This map does not provide a navigation grid.")
        col = int((float(x) - float(grid["origin_x"])) // float(grid["cell_size"]))
        row = int((float(z) - float(grid["origin_z"])) // float(grid["cell_size"]))
        cols, rows = int(grid["cols"]), int(grid["rows"])
        if col < 0 or row < 0 or col >= cols or row >= rows:
            return None
        index = row * cols + col
        if bool(grid["blocked"][index]):
            return None
        components = grid.get("component_id")
        if components is None:
            return None
        component = int(components[index])
        return component if component >= 0 else None

    def get_telemetry(self) -> str:
        """Return the complete match telemetry as a JSONL string."""
        result = self._send_receive({"type": "get_telemetry"})
        return str(result.get("content", ""))

    def save_telemetry(self, path: str | Path) -> Path:
        """Write the current episode telemetry to a UTF-8 JSONL file."""
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(self.get_telemetry(), encoding="utf-8")
        return destination

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.send(json.dumps({"type": "realtime"}))
            except Exception:
                pass
            self._ws.close()
            self._ws = None

    def __enter__(self) -> "TankArenaEnv":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
