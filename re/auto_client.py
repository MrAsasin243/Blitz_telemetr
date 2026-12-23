"""One-shot Automation WebSocket client (Python 3.15+, websockets).

Usage:
  python -X utf8 auto_client.py <port> '<json message>' [timeout_seconds] [--raw]
  python -X utf8 auto_client.py <port> help [timeout_seconds] [--save out.json]

Prints every received frame (raw with --raw, otherwise pretty JSON when possible).
"""
from __future__ import annotations

import asyncio
import json
import sys

import websockets


async def run(port: int, message: str, timeout: float, raw: bool, save: str | None) -> int:
    uri = f"ws://127.0.0.1:{port}/automation"
    async with websockets.connect(uri, max_size=256 * 1024 * 1024) as ws:
        await ws.send(message)
        deadline = asyncio.get_event_loop().time() + timeout
        got = []
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            except websockets.ConnectionClosed as exc:
                print(f"# CLOSED: {exc}", file=sys.stderr)
                break
            text = frame.rstrip("\x00") if isinstance(frame, str) else frame.rstrip(b"\x00").decode("utf-8", "replace")
            got.append(text)
            if raw:
                print(text)
            else:
                try:
                    print(json.dumps(json.loads(text), ensure_ascii=False, indent=2))
                except Exception:
                    print(text)
        if save and got:
            with open(save, "w", encoding="utf-8") as fh:
                try:
                    json.dump(json.loads(got[-1]), fh, ensure_ascii=False, indent=2)
                except Exception:
                    fh.write(got[-1])
        return 0 if got else 1


def main() -> int:
    args = sys.argv[1:]
    raw = "--raw" in args
    args = [a for a in args if a != "--raw"]
    save = None
    if "--save" in args:
        i = args.index("--save")
        save = args[i + 1]
        del args[i:i + 2]
    port = int(args[0])
    msg = args[1]
    if msg == "help":
        msg = '{"task":"help"}'
    timeout = float(args[2]) if len(args) > 2 else 3.0
    return asyncio.run(run(port, msg, timeout, raw, save))


if __name__ == "__main__":
    raise SystemExit(main())
