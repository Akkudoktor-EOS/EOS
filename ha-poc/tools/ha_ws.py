"""Kleiner Nur-Lese-WebSocket-Client fuer Home Assistant (POC-Werkzeug)."""

import asyncio
import json
import os
import sys

import websockets


async def call(url: str, token: str, msgs: list[dict]) -> list:
    ws_url = url.replace("http", "ws", 1).rstrip("/") + "/api/websocket"
    async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(await ws.recv())
        if auth.get("type") != "auth_ok":
            raise SystemExit(f"auth failed: {auth}")
        out = []
        for i, m in enumerate(msgs, start=1):
            await ws.send(json.dumps({"id": i, **m}))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == i and r.get("type") == "result":
                    out.append(r.get("result") if r.get("success") else {"error": r.get("error")})
                    break
        return out


if __name__ == "__main__":
    msgs = [json.loads(a) for a in sys.argv[1:]]
    res = asyncio.run(call(os.environ["SOURCE_HA_URL"], os.environ["SOURCE_HA_TOKEN"], msgs))
    print(json.dumps(res, indent=1, ensure_ascii=False))
