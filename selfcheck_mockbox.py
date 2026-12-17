"""Mock controller + a drive-through of the Sparkled client: the self-check.

Runs with NO Home Assistant installed: hub.py is deliberately HA-free. The
mock speaks the controller's real wire shapes (hello / patstat / cycle? / drv? /
sched / cloudpat acks) and the checker asserts what the client put on the wire
and what its state reads. Write surface: on/off, patterns, brightness b on the
start commands, the live dwell+spd table message, and the schedule windows.
Exit 0 = pass.

    python3 selfcheck_mockbox.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[0] / "custom_components"))
# import ONLY hub.py plus its const.py, never the HA-glued package __init__
import types
_pkg = types.ModuleType("sparkled")
_pkg.__path__ = [str(Path(__file__).resolve().parents[0] / "custom_components" / "sparkled")]
sys.modules["sparkled"] = _pkg
from sparkled.const import PATTERNS, box_to_ha_speed, ha_to_box_speed  # noqa: E402
from sparkled.hub import LedWallHub  # noqa: E402

NPAT = len(PATTERNS)
STATE = {"pat": -1, "hz": 0, "avg": 0.0, "max": 0.0, "lamps": 381, "lit": 240,
         "stale_left": 0, "lag_pat": -1, "lag_left": 0,
         "b": 179, "dwell": [10] * NPAT, "speeds": [50] * NPAT, "live_b": True,
         "sch": [[0, 1110, 1080], [0, 480, 1320]]}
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
        keys = set(data) - {"id", "cmd"}
        if cmd == "hello":
            await ws.send_str(json.dumps({
                "ok": True, "id": data["id"], "fw": "product", "bld": "PRODUCT-0487",
                "px": 200, "nStr": 8, "nPerStr": 200, "nStrSel": 1, "ap": "Sparkled-TEST"}))
        elif cmd == "patstat":
            # the real box reports its LAST COMPLETED paint window: right after
            # a stop, that stale window still reads fresh + valid for a couple
            # of polls (the on/off bounce the operator measured on 8 Dec), and
            # right after a pattern change it still reads the OLD pattern
            if STATE["lag_left"] > 0:
                STATE["lag_left"] -= 1
                pat, age = STATE["lag_pat"], 412
            elif STATE["stale_left"] > 0:
                STATE["stale_left"] -= 1
                pat, age = 6, 300
            else:
                pat, age = (STATE["pat"], 412) if STATE["pat"] >= 0 else (-1, 9000000)
            await ws.send_str(json.dumps({"ok": True, "id": data["id"],
                "ps": {"pat": pat, "hz": STATE["hz"], "avg": STATE["avg"],
                       "max": STATE["max"], "lamps": STATE["lamps"],
                       "lit": STATE["lit"], "age": age}}))
        elif cmd == "cycle?":
            await ws.send_str(json.dumps({"ok": True, "id": data["id"], "cyc": {
                "m": (1 << NPAT) - 1, "t": 1, "x": 100, "b": STATE["b"],
                "o": ",".join(str(i) for i in range(NPAT)),
                "d": ",".join(str(v) for v in STATE["dwell"]),
                "s": ",".join(str(v) for v in STATE["speeds"]),
                "ta": ",".join("1" for _ in range(NPAT))}}))
        elif cmd == "drv?":
            # every poll carries the clock seed (e, ems, tz); the schedule rides back
            if not {"e", "ems", "tz"} <= keys:
                SENT[-1]["__FORBIDDEN__"] = "drv? poll without a clock seed"
            await ws.send_str(json.dumps({"ok": True, "id": data["id"], "drv": "",
                "cfg": "", "px": 200, "nStrSel": 1, "clk": 0, "ppm": 0,
                "sch": STATE["sch"], "v": "11.88"}))
        elif cmd == "sched":
            idx = int(data.get("idx", 0))
            if keys - {"idx", "on", "start", "stop"} or not keys:
                SENT[-1]["__FORBIDDEN__"] = "sched keys outside idx/on/start/stop"
            else:
                if "on" in data:
                    STATE["sch"][idx][0] = 1 if data["on"] else 0
                if "start" in data:
                    STATE["sch"][idx][1] = int(data["start"]) % 1440
                if "stop" in data:
                    STATE["sch"][idx][2] = int(data["stop"]) % 1440
            await ws.send_str(json.dumps({"ok": True, "id": data["id"], "idx": idx, "mins": 0}))
        elif cmd == "cloudpat":
            if keys == {"b"}:
                # live brightness (LED_Controller PR #5): a b-only message takes
                # the level without a restart; older firmware refuses it
                if not STATE["live_b"]:
                    SENT[-1]["__REFUSED__"] = "old firmware has no live-b shape"
                    await ws.send_str(json.dumps({"ok": False, "id": data["id"], "err": "no cloud"}))
                elif not (5 <= int(data["b"]) <= 180):
                    SENT[-1]["__FORBIDDEN__"] = "live brightness b outside 5..180"
                    await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
                else:
                    STATE["b"] = int(data["b"])
                    await ws.send_str(json.dumps({"ok": True, "id": data["id"], "b": STATE["b"]}))
            elif keys == {"on"} and data.get("on") == 0:
                # on:0: the engine stops for real, while the last completed
                # window keeps reading fresh for 2 more polls
                STATE["stale_left"] = 2
                STATE["pat"] = -1
                await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
            elif ("cyc" in keys or "pat" in keys) and keys <= {"cyc", "pat", "b"}:
                # a start: b rides only here (5..180), absent = the box's 180 default
                if "b" in data:
                    if not (5 <= int(data["b"]) <= 180):
                        SENT[-1]["__FORBIDDEN__"] = "brightness b outside 5..180"
                    STATE["b"] = int(data["b"])
                else:
                    STATE["b"] = 180
                if data.get("cyc") == 1:
                    STATE["pat"] = 6
                else:
                    # pat:N: while the engine was ALREADY painting, the next
                    # completed window may still be the OLD one; a start from
                    # stopped has no old window, so its first fresh window is
                    # the new pattern (like the cycle path above)
                    STATE["lag_pat"] = STATE["pat"]
                    STATE["lag_left"] = 1 if STATE["pat"] >= 0 else 0
                    STATE["pat"] = data["pat"]
                await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
            elif keys == {"dwell", "spd"}:
                # the live table update: both full-length int arrays, no restart,
                # and never a mask/order (those would clobber the operator's set)
                d, s = data["dwell"], data["spd"]
                if (not isinstance(d, list) or not isinstance(s, list)
                        or len(d) != NPAT or len(s) != NPAT
                        or not all(isinstance(v, int) for v in d + s)):
                    SENT[-1]["__FORBIDDEN__"] = "dwell/spd must be two full-length int arrays"
                else:
                    STATE["dwell"], STATE["speeds"] = d, s
                await ws.send_str(json.dumps({"ok": True, "id": data["id"], "dwell": 1}))
            else:
                SENT[-1]["__FORBIDDEN__"] = "cloudpat keys outside the known shapes"
                await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
        else:
            await ws.send_str(json.dumps({"ok": True, "id": data["id"]}))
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

    # the effect feed: wire ids 0..N-1 contiguous, each name unique
    pids = [pid for pid, _ in PATTERNS]
    check("PATTERNS is the contiguous wire id list 0..%d" % (len(PATTERNS) - 1),
          pids == list(range(len(PATTERNS))) and len({n for _, n in PATTERNS}) == len(PATTERNS))

    await hub.connect()
    check("hello handshake filled the rig", hub.rig.get("nStr") == 8 and hub.rig.get("ap") == "Sparkled-TEST")
    check("connect seeded brightness and cycle tables from cycle?",
          hub.brightness == 179 and hub.speed_for(3) == 50 and hub.dwell_for(3) == 10)

    await hub.poll()
    check("a stopped engine reads NOT running", not hub.running)

    # light on: the cycle resumes through the controller's own stored set, carrying b
    await hub.resume_cycle()
    check("turn-on is cloudpat cyc:1 with the seeded b and reads ON immediately",
          SENT[-1] == {"cmd": "cloudpat", "cyc": 1, "b": 179} and hub.running)
    check("a cycle start from stopped shows NO pattern until a window confirms one",
          hub.shown_pattern is None)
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
    await hub.poll()
    check("with the engine stopped the shown pattern is None", hub.state["pattern_id"] is None)

    # an effect turn-on: cloudpat pat:N with b, and the COMMANDED id is what
    # reads back immediately even though the window still says nothing
    await hub.set_pattern(3)
    check("effect turn-on is cloudpat pat:3 carrying b", SENT[-1] == {"cmd": "cloudpat", "pat": 3, "b": 179})
    check("the commanded pattern reads immediately while the engine spins up",
          hub.running and hub.state["pattern_id"] == 3)
    await hub.poll()
    check("the window confirms the pattern and the overlay clears",
          hub.running and hub.state["pattern_id"] == 3 and hub._cmd_pending is None)

    # an effect change while a pattern runs: the first window after the
    # command still carries the OLD pattern, the overlay must hold 11
    await hub.set_pattern(11)
    check("effect change is cloudpat pat:11 carrying b", SENT[-1] == {"cmd": "cloudpat", "pat": 11, "b": 179})
    await hub.poll()
    check("the lagging window still says the OLD pattern, the overlay holds the new one",
          hub.pattern_id == 3 and hub.state["pattern_id"] == 11)
    await hub.poll()
    check("the second window confirms the change and the overlay clears",
          hub.state["pattern_id"] == 11 and hub._cmd_pending is None)

    # off/on over a driven pattern: the remembered pattern must come back, not
    # the controller's cycle restart
    await hub.stop()
    check("turn-off keeps remembering the pattern it was driven with", hub.last_pat == 11)
    await hub.poll()
    check("the stopping window lags, the overlay still says OFF", not hub.running)
    await hub.poll()
    check("stale window #2: OFF holds through the second poll", not hub.running)
    await hub.poll()
    check("once the age grows, OFF is confirmed and the overlay clears",
          not hub.running and hub._cmd_pending is None)
    await hub.resume()
    check("plain turn-on resumes the remembered pattern, cloudpat pat:11 carrying b",
          SENT[-1] == {"cmd": "cloudpat", "pat": 11, "b": 179})
    await hub.poll()
    check("the window confirms the resumed pattern and the overlay clears",
          hub.running and hub.state["pattern_id"] == 11 and hub._cmd_pending is None)

    # brightness while a single pattern runs: the live b-only message, NO restart
    await hub.set_brightness(90)
    check("brightness over a live-capable box is the b-only cloudpat, no restart",
          SENT[-1] == {"cmd": "cloudpat", "b": 90} and hub.brightness == 90 and hub._live_b is True)
    check("the pattern keeps running untouched (no pat/cyc re-issue)",
          hub.state["pattern_id"] == 11 and hub._cmd_pending is None)
    await hub.poll()
    check("the pattern window confirms and the overlay clears", hub.state["pattern_id"] == 11 and hub._cmd_pending is None)

    # brightness while the cycle runs: live too
    await hub.resume_cycle()
    check("cycle start carries the changed brightness", SENT[-1] == {"cmd": "cloudpat", "cyc": 1, "b": 90})
    await hub.set_brightness(120)
    check("brightness over a running cycle is live too (b-only, no cyc restart)",
          SENT[-1] == {"cmd": "cloudpat", "b": 120} and hub.brightness == 120)
    await hub.poll()

    # brightness while stopped only stores the value; the next start carries it
    await hub.stop()
    for _ in range(3):
        await hub.poll()
    n_before = len(SENT)
    await hub.set_brightness(140)
    check("brightness while off stores without commanding",
          len(SENT) == n_before and hub.brightness == 140 and not hub.running)
    await hub.resume()
    check("the next turn-on carries the stored brightness",
          SENT[-1] == {"cmd": "cloudpat", "pat": 11, "b": 140})
    await hub.poll()

    # a wall started by someone else (the page): live b works regardless of mode
    hub._mode = None
    await hub.set_brightness(100)
    check("a wall HA did not start still takes the live b-only brightness",
          SENT[-1] == {"cmd": "cloudpat", "b": 100} and hub.state["pattern_id"] == 11)
    await hub.poll()

    # old firmware (PRODUCT-0491): the b-only shape is refused ("no cloud"), the
    # hub falls back to re-issuing the last driven start, then remembers the
    # refusal for this connection so later drags do not probe again
    STATE["live_b"] = False
    hub._live_b = None
    before_len = len(SENT)
    await hub.set_brightness(115)
    probe = {k: v for k, v in SENT[before_len].items() if not k.startswith("__")}
    check("old firmware: live b refused, then the last driven pattern re-issued with b",
          SENT[before_len].get("__REFUSED__") is not None
          and probe == {"cmd": "cloudpat", "b": 115}
          and SENT[before_len + 1] == {"cmd": "cloudpat", "pat": 11, "b": 115}
          and hub._live_b is False)
    await hub.poll()
    before_len = len(SENT)
    await hub.set_brightness(125)
    check("the refusal is remembered: no second probe, straight to the re-issue",
          len(SENT) == before_len + 1 and SENT[-1] == {"cmd": "cloudpat", "pat": 11, "b": 125})
    await hub.poll()
    STATE["live_b"] = True

    # speed and dwell: fresh cycle? read, edit one slot, live table write (no restart)
    check("speed mapping: 100 % = the box's normal 50 (page 4.0x), 50 % steps",
          ha_to_box_speed(100) == 50 and ha_to_box_speed(50) == 25 and ha_to_box_speed(200) == 100
          and ha_to_box_speed(800) == 400 and ha_to_box_speed(0) == 0
          and box_to_ha_speed(50) == 100 and box_to_ha_speed(25) == 50 and box_to_ha_speed(400) == 800)
    await hub.set_pattern_speed(11, 75)
    spd_msg = SENT[-1]
    check("speed write reads cycle? first and sends dwell+spd tables",
          SENT[-2] == {"cmd": "cycle?"} and spd_msg["cmd"] == "cloudpat"
          and spd_msg["spd"][11] == 75 and spd_msg["spd"][0] == 50
          and spd_msg["dwell"] == [10] * NPAT)
    check("speed write carries no restart keys (no pat/cyc/on/mask/order/b)",
          not ({"pat", "cyc", "on", "mask", "order", "b"} & set(spd_msg)))
    await hub.set_pattern_dwell(11, 20)
    dw_msg = SENT[-1]
    check("dwell write edits only slot 11 and keeps the speed table",
          SENT[-2] == {"cmd": "cycle?"} and dw_msg["dwell"][11] == 20
          and dw_msg["dwell"][0] == 10 and dw_msg["spd"][11] == 75)
    check("local tables follow the write", hub.speed_for(11) == 75 and hub.dwell_for(11) == 20
          and hub.speed_for(0) == 50 and hub.dwell_for(0) == 10)

    # two edits at once: the lock makes each refresh-edit-send atomic so neither
    # clobbers the other's slot on the box
    await asyncio.gather(hub.set_pattern_speed(3, 65), hub.set_pattern_dwell(4, 35))
    check("concurrent speed+dwell edits keep both slots (no lost update)",
          STATE["speeds"][3] == 65 and STATE["dwell"][4] == 35
          and hub.speed_for(3) == 65 and hub.dwell_for(4) == 35)

    # schedule: drv? sch feeds the entities; sched writes one window's fields
    await hub.poll()
    check("drv? sch populates both schedule windows",
          hub.schedule == [[0, 1110, 1080], [0, 480, 1320]])
    drvs = [s for s in SENT if s.get("cmd") == "drv?"]
    check("every drv? poll carries a clock seed (e, ems, tz)",
          all({"e", "ems", "tz"} <= set(d) and isinstance(d["e"], int)
              and abs(d["e"] - time.time()) < 600 for d in drvs))
    hub.tz_minutes = 660
    await hub.poll()
    check("the tz offset from the integration rides the next poll",
          [s for s in SENT if s.get("cmd") == "drv?"][-1]["tz"] == 660)

    await hub.set_schedule(0, on=True)
    check("schedule switch write is idx+on only", SENT[-1] == {"cmd": "sched", "idx": 0, "on": 1})
    check("the local window follows the write", hub.schedule[0] == [1, 1110, 1080])
    await hub.set_schedule(1, start=600)
    check("schedule time write is idx+start only", SENT[-1] == {"cmd": "sched", "idx": 1, "start": 600})
    await hub.poll()
    check("the next drv? confirms the box's schedule state",
          hub.schedule == [[1, 1110, 1080], [0, 600, 1320]])
    await hub.set_schedule(1, on=True, start=630, stop=1200)
    check("a full-window write carries all three fields",
          SENT[-1] == {"cmd": "sched", "idx": 1, "on": 1, "start": 630, "stop": 1200})
    await hub.poll()
    check("the full-window write lands on the box", hub.schedule[1] == [1, 630, 1200])

    # the wire guarantee: only the known commands, no guard flagged anything,
    # and no cloudpat message ever carried mask/order
    allowed = {"hello", "patstat", "cloudpat", "cycle?", "drv?", "sched"}
    ok_wire = (all(s["cmd"] in allowed for s in SENT)
               and not any("__FORBIDDEN__" in s for s in SENT)
               and not any("mask" in s or "order" in s for s in SENT))
    check("wire surface: greeting, polls with clock seed, starts with b, tables, schedule", ok_wire)

    await hub.close()
    await runner.cleanup()
    print(("SELFCHECK PASS" if not fails else "SELFCHECK FAIL: " + "; ".join(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.new_event_loop().run_until_complete(main()))
