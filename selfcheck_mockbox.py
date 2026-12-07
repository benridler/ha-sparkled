"""Mock controller + a drive-through of the Sparkled client: the self-check.

Runs with NO Home Assistant installed: hub.py is deliberately HA-free. The
mock speaks the controller's real wire shapes (hello / patstat / cloudpat
acks) and the checker asserts what the client put on the wire and what its
state reads. Write surface: resume-cycle and stop ONLY. Exit 0 = pass.

    python3 selfcheck_mockbox.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[0] / "custom_components"))
# import ONLY hub.py plus its const.py, never the HA-glued package __init__
import types
_pkg = types.ModuleType("sparkled")
_pkg.__path__ = [str(Path(__file__).resolve().parents[0] / "custom_components" / "sparkled")]
sys.modules["sparkled"] = _pkg
from sparkled.hub import LedWallHub  # noqa: E402

STATE = {"pat": -1, "hz": 0, "avg": 0.0, "max": 0.0, "lamps": 381, "lit": 240,
         "stale_left": 0}
SENT = []


async def box_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    async for msg in ws:
        if msg.type != aiohttp.WSMsgType.TEXT:
            continue
        data = json.loads(msg.data)
        SENT.append({k: v for k, v in data.items() if k != "id"})
        cmd = data.get("cmd")
        if cmd == "hello":
            await ws.send_str(json.dumps({
                "ok": True, "id": data["id"], "fw": "product", "bld": "PRODUCT-0486",
                "px": 200, "nStr": 8, "nPerStr": 200, "nStrSel": 1, "ap": "Sparkled-TEST"}))
        elif cmd == "patstat":
            # the real box reports its LAST COMPLETED paint window: right after
            # a stop, that stale window still reads fresh + valid for a couple
            # of polls (the on/off bounce the operator measured on 8 Dec)
            if STATE["stale_left"] > 0:
                STATE["stale_left"] -= 1
                pat, age = 6, 300
            else:
                pat, age = (STATE["pat"], 412) if STATE["pat"] >= 0 else (-1, 9000000)
            await ws.send_str(json.dumps({"ok": True, "id": data["id"],
                "ps": {"pat": pat, "hz": STATE["hz"], "avg": STATE["avg"],
                       "max": STATE["max"], "lamps": STATE["lamps"],
                       "lit": STATE["lit"], "age": age}}))
        elif cmd == "cloudpat":
            # shape guards: cyc/on allowed; a pattern or brightness key is not
            # this release's wire and fails the check loudly
            if data.get("cyc") == 1 or data.get("on") == 0:
                if data.get("cyc") == 1:
                    STATE["pat"] = 6
                else:
                    # on:0: the engine stops for real, while the last completed
                    # window keeps reading fresh for 2 more polls
                    STATE["stale_left"] = 2
                    STATE["pat"] = -1
                await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
            else:
                SENT[-1]["__FORBIDDEN__"] = "pattern/brightness key is not this release's wire"
                await ws.send_str(json.dumps({"ok": True, "id": data.get("id", 0)}))
        else:
            await ws.send_str(json.dumps({"ok": True, "id": data.get("id", 0)}))
    return ws


async def main() -> int:
    app = web.Application()
    app.router.add_get("/ws", box_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 8765)
    await site.start()

    hub = LedWallHub("127.0.0.1", 8765)
    fails: list[str] = []

    def check(what: str, ok: bool) -> None:
        print(("PASS  " if ok else "FAIL  ") + what)
        if not ok:
            fails.append(what)

    await hub.connect()
    check("hello handshake filled the rig", hub.rig.get("nStr") == 8 and hub.rig.get("ap") == "Sparkled-TEST")

    await hub.poll()
    check("a stopped engine reads NOT running", not hub.running)

    # light on: the cycle resumes through the controller's own stored set
    await hub.resume_cycle()
    check("turn-on is the plain cloudpat cyc:1 and reads ON immediately",
          SENT[-1] == {"cmd": "cloudpat", "cyc": 1} and hub.running)
    await hub.poll()
    check("first fresh window confirms ON and the overlay clears",
          hub.running and hub.state["pattern_id"] == 6 and hub._cmd_pending is None)

    # light off: the box stops, but its last completed window still reads
    # running for two more polls: the overlay must hold OFF through both
    await hub.stop()
    check("turn-off is the plain cloudpat on:0 and reads OFF immediately",
          SENT[-1] == {"cmd": "cloudpat", "on": 0} and not hub.running)
    await hub.poll()
    check("stale window #1 still looks running, the overlay still says OFF",
          hub.pattern_id == 6 and not hub.running)
    await hub.poll()
    check("stale window #2: OFF holds through the second poll", not hub.running)
    await hub.poll()
    check("once the age grows, the observation confirms OFF and clears the overlay",
          not hub.running and hub._cmd_pending is None)

    # the wire guarantee: greeting, status and the two cycle commands,
    # with no pattern or brightness keys anywhere
    ok_wire = (all(s["cmd"] in ("hello", "patstat", "cloudpat") for s in SENT)
               and not any("__FORBIDDEN__" in s for s in SENT))
    check("wire surface: greeting, status, cycle on/off, nothing else", ok_wire)

    await hub.close()
    await runner.cleanup()
    print(("SELFCHECK PASS" if not fails else "SELFCHECK FAIL: " + "; ".join(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.new_event_loop().run_until_complete(main()))
