# Sparkled for Home Assistant

A Home Assistant integration for the Sparkled LED wall controller (a
standalone ESP32-C6 box: its own access point, a plain WebSocket front door on
port 81, a wall of RGB fairy lights driven as one canvas).

The wall turns on and off over the controller's own stored cycle, you can pick any of the controller's cloud patterns as an effect on the light entity, and the light carries a brightness (mapped onto the controller's own 5-180 range).
Pick no effect when turning on and the wall comes back on the pattern the integration itself last drove (the controller's own cycle only before HA has ever picked one); pick one and the engine runs it until you stop again or switch patterns.
A brightness change while the wall is playing goes live when the box firmware has the live-brightness message (`cloudpat` carrying only `b`): the new level lands on the next frame with no restart. On older firmware the hub falls back to re-issuing the last driven start command with the new brightness, which restarts the animation (a single pattern from its phase 0, a cycle at its first member); PRODUCT-0491 is still in that camp today.

## What you get

- Setup via a config flow: the controller's home-network address and port 81.
- `light.sparkled`: on = the wall resumes the pattern the integration last
  drove (the controller's own stored cycle before HA ever picked one); off =
  the engine stopped (the wall stays black through a power cycle, by design).
  Toggle state settles instantly: the last on/off command is what the light
  reports, and the controller's own freshly-completed engine window confirms
  it on the next poll (a stop leaves the last window reading valid for a few
  seconds; without this, HA would briefly bounce the toggle back on).
  Brightness: HA's 1-255 maps linearly onto the controller's 5-180; the value
  is seeded from the controller's stored brightness on connect.
- Effects on `light.sparkled`: the controller's 23 cloud patterns (wire ids
  0-22, cross-checked against the firmware) as an HA effect list. Turning on
  with an effect sends `{cmd:'cloudpat',pat:<id>,b:<brightness>}`; the light reports the
  commanded pattern immediately and the next engine window confirms it (the
  same lag-overlay as the toggle, since the window still says the OLD pattern
  for one poll after a switch).
- `number.sparkled_speed` and `number.sparkled_dwell`: the speed of the pattern
  currently showing, as a percentage of the box's normal pace (100 % = box 50,
  the page's 4.0x, in 50 % steps), and its dwell (1-600 s).
  Writes are a read-modify-write of the controller's own 23-slot tables via
  `cycle?` then a live table update, so the running pattern is not restarted.
  Both go unavailable while the light is off.
- `switch.sparkled_schedule_1` / `_2` and four time entities
  (`time.sparkled_schedule_1_start` etc.): the controller's own two on/off
  schedule windows, persisted on the box. The box has no clock: every poll
  carries HA's epoch and UTC offset so the box's schedule runs on HA's local
  time.
- Attributes on the light: `hz` (engine tick rate), `lamps`, `lit`,
  `window_age_s` (seconds since the last completed engine window; it grows
  while the engine is stopped), `build`, `ap` (the controller's AP name).

## Install

### HACS / Marketplace (recommended once this repo is public)

Add this repository as a custom repository of type "Integration" in HACS
(soon: Marketplace), then install "Sparkled". Restart Home Assistant.

### Manual

Copy `custom_components/sparkled/` (all files) into
`<HA config>/custom_components/sparkled/`, restart Home Assistant, then
Settings > Devices & Services > Add Integration > "Sparkled".

## Configure

| field | what | default |
|---|---|---|
| host | the controller's home-network address | required |
| name | what to call the device in HA | Sparkled |
| port | the plain WebSocket front door | 81 |
| poll | status-query interval in seconds (2-60) | 5 |

The port is deliberate: `81` is the plain entrance and the only one this
integration speaks; it never touches the TLS entrance or any certificate.

## How it talks to the controller

One WebSocket connection per configured box (`ws://<host>:81/ws`). On connect
it sends the controller's `hello` greeting and reads the stored brightness and
per-pattern tables with `cycle?`; on every poll it asks `patstat` and reads the
last completed engine window (pattern id, tick rate, lamp counts, window age),
then sends `drv?` stamped with HA's clock (epoch, milliseconds, UTC offset)
which also returns the two schedule windows. A fresh age plus a valid pattern
id means the engine is running; an age that grows without bound means it is
stopped.
- Light on: `{cmd:'cloudpat',pat:<id>,b:<b>}` for the pattern the integration
  last drove, or `{cmd:'cloudpat',cyc:1,b:<b>}` (resume the controller's own
  cycle) before HA has ever picked one.
- Light on with an effect: `{cmd:'cloudpat',pat:<id>,b:<b>}` (that pattern's wire id).
- Brightness change while on: `{cmd:'cloudpat',b:<b>}` (live, no restart) when the box has the live-b branch; on older firmware that shape is refused and the last start is re-issued with the new `b`.
- Light off: `{cmd:'cloudpat',on:0}` (stop; the wall stays dark after a
  power cycle, by controller design).
- Speed / dwell: `{cmd:'cloudpat',dwell:[23],spd:[23]}` (live update, no restart).
- Schedule: `{cmd:'sched',idx:0|1,on?,start?,stop?}` (minutes since local midnight).

## Self-check

`selfcheck_mockbox.py` spins a mock controller that speaks the same wire
shapes and drives the client through its handshake, turn-on, turn-off, pattern
switch, brightness changes, speed/dwell writes and schedule writes, asserting
every command the client puts on the wire and every state it reads back:

```
python3 selfcheck_mockbox.py
```

Exit 0 = pass. It needs only `aiohttp`.

## Licence

MIT: see `LICENSE`.
