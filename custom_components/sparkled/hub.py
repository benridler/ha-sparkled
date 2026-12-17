"""WebSocket client for the LED box (no Home Assistant imports in this module).

The box's front door is a plain ws://host:81/ws socket, one JSON command per
line, every command echoed with an "id" the caller picks. This client holds ONE
socket for the integration's life, handshakes with the page's own "hello"
message, answers polls ({cmd:'patstat'} for the engine state) and sends
{cmd:'cloudpat'} for pattern start/stop and {cmd:'all',off:1}/{cmd:'off'}? no:
stop is a cloudpat command. Reconnects are the caller's problem.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from .const import DEFAULT_PORT, DEFAULT_POLL

LOGGER = logging.getLogger(__package__)

GREETING_BUILD = "ha-sparkled"

# The engine answers {cmd:'patstat'} with the LAST COMPLETED paint window plus
# its age in ms. While the engine paints, age stays small (a window closes
# every ~5 s). Once the engine is stopped, age grows without bound. This
# threshold is twice a healthy poll cycle: "running" means we saw fresh windows.
AGE_RUNNING_MS = DEFAULT_POLL * 2000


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
        """One engine-state poll. Runs inside the coordinator every cycle."""
        await self.send({"cmd": "patstat"})
        return self.state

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
        return self.pattern_id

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
    # pat:N. Brightness ({'b':} rides on those commands later) is deliberately
    # not here and stays fenced out of the self-check's wire guards.

    async def resume_cycle(self) -> None:
        """Turn the wall ON over the controller's OWN stored cycle: the panel's
        cycle machinery, schedule and stored pattern set stay box-owned."""
        await self.send({"cmd": "cloudpat", "cyc": 1})
        self._cmd_pending = "on"
        self._cmd_pat = None  # the box picks the patterns; no commanded id to confirm
        self._cmd_at = time.monotonic()

    async def set_pattern(self, pat: int) -> None:
        """Start one cloud pattern by wire id (the engine runs on with that
        pattern, so a pattern command is also a turn-on)."""
        await self.send({"cmd": "cloudpat", "pat": pat})
        self.last_pat = pat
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
        self._cmd_pending = "off"
        self._cmd_pat = None
        self._cmd_at = time.monotonic()

