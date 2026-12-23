"""Minimal Automation WebSocket probe.

Usage: python -X utf8 auto_ws.py <port> <seconds> [message ...]
Connects to ws://127.0.0.1:<port>/automation, prints all received messages,
sends given message strings (or reads lines from stdin if message == '-').
"""
from __future__ import annotations

import asyncio
import sys

import websockets


async def main() -> int:
    port = int(sys.argv[1])
    listen_s = float(sys.argv[2])
    messages = sys.argv[3:]
    uri = f"ws://127.0.0.1:{port}/automation"
    async with websockets.connect(uri, max_size=64 * 1024 * 1024) as ws:
        async def reader() -> None:
            try:
                while True:
                    msg = await ws.recv()
                    print("RECV:", msg, flush=True)
            except websockets.ConnectionClosed as e:
                print("CLOSED:", e, flush=True)

        task = asyncio.create_task(reader())
        for m in messages:
            if m == "-":
                for line in sys.stdin:
                    line = line.strip()
                    if line:
                        print("SEND:", line, flush=True)
                        await ws.send(line)
            else:
                print("SEND:", m, flush=True)
                await ws.send(m)
            await asyncio.sleep(0.2)
        await asyncio.sleep(listen_s)
        task.cancel()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
