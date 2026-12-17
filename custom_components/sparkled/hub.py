"""WebSocket client for the LED box (no Home Assistant imports in this module).

The box's front door is a plain ws://host:81/ws socket, one JSON command per
line, every command echoed with an "id" the caller picks. This client holds ONE
socket for the integration's life. It speaks: hello (greeting), patstat (the
engine state), drv? (box status, stamped with our clock so the box's schedule
runs on local time), cycle? (stored brightness and the per-pattern dwell/speed
tables), cloudpat (start/stop/pattern, brightness b on a start, and the live
dwell+spd table update) and sched (the two schedule windows). Reconnects are
the caller's problem.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from .const import (
    BOX_B_MAX,
    BOX_B_MIN,
    DEFAULT_PORT,
    DEFAULT_POLL,
    DWELL_MAX,
    DWELL_MIN,
    MINUTES_PER_DAY,
    SPEED_MAX,
    SPEED_MIN,
)

LOGGER = logging.getLogger(__package__)

GREETING_BUILD = "ha-sparkled"

# The engine answers {cmd:'patstat'} with the LAST COMPLETED paint window plus
# its age in ms. While the engine paints, age stays small (a window closes
# every ~5 s). Once the engine is stopped, age grows without bound. This
# threshold is twice a healthy poll cycle: "running" means we saw fresh windows.
AGE_RUNNING_MS = DEFAULT_POLL * 2000


def _csv_ints(raw: Any) -> list[int]:
    """cycle? d / s arrive as comma-joined int strings; a trailing comma is ignored."""
    return [int(x) for x in str(raw).split(",") if x != ""]


class LedWallHub:
    """One box: one socket. Commands are awaited by id; polls fill the state."""

    def __init__(self, host: str, port: int = DEFAULT_PORT) -> None:
        self._host = host
        self._port = port
        self._url = f"ws://{host}:{port}/ws"
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._waiters: dict[int, asyncio.Future] = {}
        self._id = 0

        # State the light entity reads. rig carries the hello's shape fields.
        self.rig: dict[str, Any] = {}
        self.pattern_id: int = -1
        self.window_age: int | None = None
        self.hz: int | None = None
        self.lamps: int | None = None
        self.lit: int | None = None

        # The last pattern this integration left painting: a plain turn-on
        # resumes it instead of restarting the controller's cycle at its first
        # pattern. Cleared by nothing but a new pattern command (ponytail: if
        # the panel stops the wall itself, an HA on still resumes this; the
        # upgrade needs a wire surface that says who stopped or what changed).
        self.last_pat: int | None = None

        # Brightness in the box's own 5..180 scale, seeded from cycle? on
        # connect and updated by our own commands. Today's firmware takes b
        # only on a start command and does not report it in patstat, so this is
        # the commanded value (cycle? b is sPatB, the box's live copy of it).
        self.brightness: int | None = None
        # The box's stored 23-slot per-pattern tables (cycle? d / s); the box
        # owns them, speed/dwell edits are read-modify-write against cycle?.
        self.dwell: list[int] = []
        self.speeds: list[int] = []
        # The box's two schedule windows from drv? sch: [[on, start, stop] x2],
        # minutes since local midnight, None until the first drv? reply.
        self.schedule: list[list[int]] | None = None
        # HA's local UTC offset in minutes; the integration sets it so every
        # drv? poll can seed the box's clock (it has no RTC).
        self.tz_minutes: int = 0
        # What the last command drove: "pat" (one pattern), "cycle" (the box's
        # stored set) or None when stopped. Brightness changes re-issue it.
        self._mode: str | None = None
        # Whether this box accepts the live-brightness message ({cloudpat, b}):
        # None = not probed yet on this connection, True = yes, False = old
        # firmware refused it, stop probing until the next connect.
        self._live_b: bool | None = None
        # Table edits are refresh-cycle? + edit + send; without a lock two
        # concurrent writes would each edit a read taken before the other's
        # edit and the second send would silently revert the first on the box.
        self._table_lock = asyncio.Lock()

        # Commanded-state overlay. The box obeys cloudpat on:0/cyc:1/pat:N at
        # once, but its last COMPLETED paint window keeps reading the OLD
        # state (fresh, and with the OLD pattern id) for a few seconds
        # afterwards, and with the read rule alone HA flips the light back on
        # before the age grows past the threshold (the operator's on/off
        # bounce, 8 Dec). So: the last command wins until the window
        # observation agrees with it, or until this TTL lapses.
        self._cmd_pending: str | None = None  # "on" | "off"
        self._cmd_pat: int | None = None  # the pattern a pattern command chose
        self._cmd_at: float = 0.0
        self.pending_ttl: float = 12.0  # two polls plus slack at the 5 s default

    # ------------------------------------------------------------------ socket

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> dict[str, Any]:
        """Open the socket, greet the box, return its hello reply shape."""
        if self._session is None:
            self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(self._url, heartbeat=15)
        self._reader = asyncio.create_task(self._reader_loop())
        hello = await self.send({"cmd": "hello", "build": GREETING_BUILD})
        if not hello.get("ok"):
            raise ConnectionError(f"no hello: {hello}")
        self.rig = {k: hello.get(k) for k in ("px", "nStr", "nPerStr", "nStrSel", "ap", "bld")}
        LOGGER.debug("hello: %s", hello)
        self._live_b = None  # a new connection probes the live-brightness shape again
        # seed the stored brightness and the cycle tables from the box; a box
        # that cannot answer this must still connect, the values refresh later
        try:
            await self.refresh_cycle()
        except Exception:  # noqa: BLE001: the extra read is a seed, not a gate
            LOGGER.warning("cycle? seed failed on connect", exc_info=True)
        return hello

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._session is not None:
            await self._session.close()
            self._session = None
        self._ws = None

    async def _reader_loop(self) -> None:
        assert self._ws is not None
        async for msg in self._ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            rid = data.get("id")
            waiter = self._waiters.pop(rid, None) if rid is not None else None
            if waiter is not None and not waiter.done():
                waiter.set_result(data)
            if "ps" in data:
                self._absorb_ps(data["ps"])
        for waiter in self._waiters.values():
            if not waiter.done():
                waiter.set_exception(ConnectionError("socket closed"))
        self._waiters.clear()

    def _absorb_ps(self, ps: dict[str, Any]) -> None:
        """A patstat window: pattern id + age tell running from stopped."""
        self.pattern_id = int(ps.get("pat", -1))
        self.window_age = int(ps.get("age", -1)) if ps.get("age") is not None else None
        self.hz = ps.get("hz")
        self.lamps = ps.get("lamps")
        self.lit = ps.get("lit")
    # ------------------------------------------------------------------ send

    async def send(self, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
        if not self.connected:
            raise ConnectionError("led wall socket is down")
        self._id += 1
        payload = dict(payload, id=self._id)
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._waiters[payload["id"]] = fut
        await self._ws.send_str(json.dumps(payload))
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._waiters.pop(payload["id"], None)
            raise ConnectionError(f"no ack for {payload.get('cmd')} in {timeout}s")

    # ------------------------------------------------------------------ polls

    async def poll(self) -> dict[str, Any]:
        """One engine-state poll plus box status. Runs inside the coordinator every cycle."""
        await self.send({"cmd": "patstat"})
        # the box has no RTC: every drv? carries our clock seed, the same trick
        # the phone page uses, and its sch reply keeps the schedule entities true
        now = time.time()
        drv = await self.send(
            {"cmd": "drv?", "e": int(now), "ems": int(now * 1000), "tz": int(self.tz_minutes)}
        )
        self._absorb_drv(drv)
        return self.state

    def _absorb_drv(self, reply: dict[str, Any]) -> None:
        """A drv? reply: its sch is [[on, start, stop] x2], minutes local midnight."""
        sch = reply.get("sch")
        if isinstance(sch, list) and len(sch) == 2 and all(isinstance(row, list) and len(row) >= 3 for row in sch):
            self.schedule = [[int(v) for v in row[:3]] for row in sch]

    async def refresh_cycle(self, *, with_brightness: bool = True) -> None:
        """Read the box's stored cycle description: brightness and the dwell/speed tables."""
        reply = await self.send({"cmd": "cycle?"})
        cyc = reply.get("cyc") or {}
        if with_brightness and isinstance(cyc.get("b"), int):
            self.brightness = max(BOX_B_MIN, min(BOX_B_MAX, int(cyc["b"])))
        # cycle? d / s arrive as comma-joined int strings, one slot per wire id
        self.dwell = _csv_ints(cyc.get("d", ""))
        self.speeds = _csv_ints(cyc.get("s", ""))

    @property
    def running(self) -> bool:
        """pat id valid AND its window is fresh: age only grows when stopped.

        The commanded-state overlay sits on top: until the window observation
        agrees with the last command (or the TTL lapses), the last command is
        what the light reports, so HA never bounces the toggle. A pattern
        command also demands the window's pattern id match: a fresh window of
        the OLD pattern is not yet an agreement (the stale-pattern bounce)."""
        observed = (self.pattern_id is not None and self.pattern_id >= 0
                    and self.window_age is not None and self.window_age <= AGE_RUNNING_MS)
        if self._cmd_pending is not None:
            if self._window_agrees(observed) or time.monotonic() - self._cmd_at > self.pending_ttl:
                self._cmd_pending = None
                self._cmd_pat = None
                return observed
            return self._cmd_pending == "on"
        return observed

    def _window_agrees(self, observed: bool) -> bool:
        if self._cmd_pending == "off":
            return not observed
        if not observed:
            return False
        return self._cmd_pat is None or self.pattern_id == self._cmd_pat

    @property
    def shown_pattern(self) -> int | None:
        """The pattern the wall should be painting, lag-filtered like running.

        While a pattern command is pending, the window still reports the OLD
        pattern, so the commanded id is what the entity shows; once the
        observation confirms it (or the TTL lapses) the read-back takes over."""
        if not self.running:
            return None
        if self._cmd_pending == "on" and self._cmd_pat is not None:
            return self._cmd_pat
        # -1 is the wire's "no pattern": after a cycle start from stopped the
        # overlay says running while the last window still reports no pattern
        return self.pattern_id if self.pattern_id >= 0 else None

    @property
    def state(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "pattern_id": self.shown_pattern,
            "hz": self.hz,
            "lamps": self.lamps,
            "lit": self.lit,
            "window_age": self.window_age,
        }

    # ------------------------------------------------------------------ control

    # COMMAND SURFACE: on/off = cloudpat cyc:1 / on:0, patterns = cloudpat
    # pat:N; a start carries the known brightness as b. Per-pattern speed and
    # dwell ride the dwell+spd arrays (live, no restart); schedule rides sched.

    def _with_b(self, payload: dict[str, Any]) -> dict[str, Any]:
        """A start message carries our brightness when known (the box defaults to 180 without one)."""
        if self.brightness is not None:
            payload["b"] = self.brightness
        return payload

    def stage_brightness(self, box_b: int) -> None:
        """Store a brightness without commanding it: the next start will carry it."""
        self.brightness = max(BOX_B_MIN, min(BOX_B_MAX, int(box_b)))

    async def set_brightness(self, box_b: int) -> None:
        """Brightness change while on: live if the box takes it, else re-issue the last start.

        A box with the live-brightness branch (`cloudpat` carrying only b, see
        LED_Controller PR #5) applies the new level on the next frame with no
        restart. Older firmware refuses that message shape ("no cloud"); the
        first refusal falls back to re-issuing the last driven start (a single
        pattern restarts its phase, a cycle restarts at its first member, same
        as the phone page), and the probe result is remembered per connection.
        While off this only stores the value for the next start.
        """
        self.stage_brightness(box_b)
        if not self.running:
            return
        if self._live_b is not False:
            resp = await self.send({"cmd": "cloudpat", "b": self.brightness})
            if resp.get("ok") and "b" in resp:
                self._live_b = True
                return
            # old firmware: the b-only shape lands in the start branch and is refused
            LOGGER.info("live brightness refused (%s); falling back to a start re-issue", resp.get("err"))
            self._live_b = False
        if self._mode == "pat" and self.last_pat is not None:
            await self.set_pattern(self.last_pat)
        elif self._mode == "cycle":
            await self.resume_cycle()
        elif self.shown_pattern is not None:
            await self.set_pattern(self.shown_pattern)

    async def resume_cycle(self) -> None:
        """Turn the wall ON over the controller's OWN stored cycle: the panel's
        cycle machinery, schedule and stored pattern set stay box-owned."""
        await self.send(self._with_b({"cmd": "cloudpat", "cyc": 1}))
        self._mode = "cycle"
        self._cmd_pending = "on"
        self._cmd_pat = None  # the box picks the patterns; no commanded id to confirm
        self._cmd_at = time.monotonic()

    async def set_pattern(self, pat: int) -> None:
        """Start one cloud pattern by wire id (the engine runs on with that
        pattern, so a pattern command is also a turn-on)."""
        await self.send(self._with_b({"cmd": "cloudpat", "pat": pat}))
        self.last_pat = pat
        self._mode = "pat"
        self._cmd_pending = "on"
        self._cmd_pat = pat
        self._cmd_at = time.monotonic()

    async def resume(self) -> None:
        """Plain turn-on: back onto the pattern the integration last left
        painting; before HA has ever driven a pattern, the controller's OWN
        stored cycle (the panel's machinery stays box-owned then)."""
        if self.last_pat is not None:
            await self.set_pattern(self.last_pat)
        else:
            await self.resume_cycle()

    async def stop(self) -> None:
        """Stop the engine and clear the controller's stored intent: a HA off
        is a real off, not a suspended state."""
        await self.send({"cmd": "cloudpat", "on": 0})
        self._mode = None
        self._cmd_pending = "off"
        self._cmd_pat = None
        self._cmd_at = time.monotonic()

    # ------------------------------------------------- per-pattern speed/dwell

    def _slot(self, pat: int) -> bool:
        """True when the cycle tables hold a slot for wire id pat."""
        return 0 <= pat < len(self.dwell) and pat < len(self.speeds)

    def speed_for(self, pat: int) -> int | None:
        return self.speeds[pat] if self._slot(pat) else None

    def dwell_for(self, pat: int) -> int | None:
        return self.dwell[pat] if self._slot(pat) else None

    async def _send_tables(self) -> None:
        """Push both tables in the one message shape the box live-applies (no restart, no mask/order)."""
        await self.send({"cmd": "cloudpat", "dwell": self.dwell, "spd": self.speeds})

    async def _edit_table(self, table: str, pat: int, value: int, lo: int, hi: int) -> None:
        """Read-modify-write one slot of the box's dwell or speed table, live.

        Locked: concurrent edits would otherwise clobber each other's slot on the
        box (each sends the whole table from a read taken before the other edit).
        The refresh skips brightness: a table edit must not re-seed a value the
        commanded-brightness model owns.
        """
        async with self._table_lock:
            await self.refresh_cycle(with_brightness=False)
            if not self._slot(pat):
                raise ValueError(f"pattern {pat} has no cycle slot on the box")
            target = self.speeds if table == "speed" else self.dwell
            target[pat] = max(lo, min(hi, int(value)))
            await self._send_tables()

    async def set_pattern_speed(self, pat: int, pct: int) -> None:
        """Speed percent (0..400, factor = pct*0.08): fresh read, edit one slot, live write."""
        await self._edit_table("speed", pat, pct, SPEED_MIN, SPEED_MAX)

    async def set_pattern_dwell(self, pat: int, secs: int) -> None:
        """Dwell seconds (1..600): fresh read, edit one slot, live write."""
        await self._edit_table("dwell", pat, secs, DWELL_MIN, DWELL_MAX)

    # ------------------------------------------------------------- schedule

    async def set_schedule(
        self,
        idx: int,
        *,
        on: bool | None = None,
        start: int | None = None,
        stop: int | None = None,
    ) -> None:
        """Write one schedule window's changed fields; the box persists and acks.

        Minutes are since local midnight; the box's schedule is only trustworthy
        because every poll seeds its clock (see poll()).
        """
        if idx not in (0, 1):
            raise ValueError(f"schedule window {idx} does not exist")
        # wire key -> column in drv? sch rows [on, start, stop]
        columns = {"on": 0, "start": 1, "stop": 2}
        changes: dict[str, int] = {}
        if on is not None:
            changes["on"] = 1 if on else 0
        if start is not None:
            changes["start"] = int(start) % MINUTES_PER_DAY
        if stop is not None:
            changes["stop"] = int(stop) % MINUTES_PER_DAY
        await self.send({"cmd": "sched", "idx": idx, **changes})
        # optimistic local copy; the next drv? poll confirms the box's version. An
        # unknown schedule stays unknown rather than inventing 00:00 windows.
        if self.schedule is not None:
            for key, value in changes.items():
                self.schedule[idx][columns[key]] = value

