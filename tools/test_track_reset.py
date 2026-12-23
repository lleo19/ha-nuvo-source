#!/usr/bin/env python3
"""Offline verification of the track-reset fix in bridge.py.

Stubs the homeassistant/serialx imports so NuvoBridge can run without HA,
then simulates media_player state-change events and checks the DISPINFO
position field the bridge sends:

  song 1 starts                -> position 0          (counter starts)
  same song, attrs-only change -> position 0xFFFFFFFF (no reset)
  NEXT pressed (song 2)        -> position 0          (THE FIX)
  same title, new content id   -> position 0          (dedupe bypass)
  identical repeat (same id)   -> position 0xFFFFFFFF (no false reset)
  seed-on-start: first event after start() with the
  already-playing song          -> NOT treated as new track

Run: python3 tools/test_track_reset.py   (no HA needed)
"""
from __future__ import annotations

import asyncio
import re
import sys
import types
from pathlib import Path

# ── Stub the HA / serialx modules bridge.py + nna_protocol.py import ──
def _mod(name: str, **attrs) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m

class _State:
    def __init__(self, state, attributes):
        self.state = state
        self.attributes = attributes

class _States:
    def __init__(self):
        self._s = None
    def set(self, state, attributes):
        self._s = _State(state, attributes)
    def get(self, entity_id):
        return self._s

class _Services:
    def __init__(self):
        self.calls = []
    async def async_call(self, domain, service, data=None, blocking=False):
        self.calls.append((domain, service, data))

class _Hass:
    def __init__(self):
        self.states = _States()
        self.services = _Services()
    def async_create_background_task(self, coro, name=None):
        return asyncio.ensure_future(coro)

# er.async_get(hass) -> entry with .platform (bridge __init__ uses it)
class _ER:
    def async_get(self, entity_id):
        return types.SimpleNamespace(platform="squeezebox")

_mod("homeassistant")
_mod("homeassistant.core", HomeAssistant=_Hass, Event=object,
     ServiceCall=object)
_mp = _mod("homeassistant.components.media_player",
           MediaPlayerState=types.SimpleNamespace(
               PLAYING="playing", PAUSED="paused", IDLE="idle"),
           DOMAIN="media_player")
_mod("homeassistant.components")
_mod("homeassistant.components.sensor", SensorEntity=object)
_mod("homeassistant.helpers")
_mod("homeassistant.helpers.entity_registry", async_get=lambda hass: _ER())
_mod("homeassistant.helpers.event",
     async_track_state_change_event=lambda hass, e, cb: (lambda: None))
_mod("homeassistant.config_entries", ConfigEntry=object)
_mod("homeassistant.const", Platform=types.SimpleNamespace(SENSOR="sensor"))
_mod("homeassistant.exceptions", ConfigEntryNotReady=Exception)
_mod("homeassistant.helpers.config_validation", string=str)
class _Vol:
    def __call__(self, *a, **k):
        return _Vol()
    def __getitem__(self, k):
        return None
_vol = types.ModuleType("voluptuous")
for _n in ("Schema", "Required", "Optional", "All", "Coerce", "Range", "In",
           "Length"):
    setattr(_vol, _n, _Vol())
sys.modules["voluptuous"] = _vol
_mod("homeassistant.helpers.entity", DeviceInfo=dict, EntityCategory=object)
_mod("serialx", Parity=types.SimpleNamespace(NONE=0),
     StopBits=types.SimpleNamespace(ONE=1),
     SerialException=ConnectionError)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent /
                       "custom_components"))
from nuvo_source import bridge as bridge_mod  # noqa: E402

# ── Fake protocol that records what the bridge sends ──────────────────
class FakeProtocol:
    def __init__(self):
        self.sent: list[str] = []
    async def send(self, command):
        self.sent.append(command)
    async def send_batch(self, commands):
        self.sent.extend(commands)

DISPINFO_RE = re.compile(r"\*S(\d+)DISPINFO(-?\d+),(-?\d+),(\d+)$")

def positions(sent: list[str]) -> list[int]:
    out = []
    for cmd in sent:
        m = DISPINFO_RE.match(cmd)
        if m:
            out.append(int(m.group(3)))
    return out

def attrs(content_id, title, artist="Artist", album="Album",
          duration=200, state="playing"):
    return {"media_content_id": content_id, "media_title": title,
            "media_artist": artist, "media_album_name": album,
            "media_duration": duration}

class FakeEvent:
    def __init__(self, state, attributes):
        self.data = {"new_state": _State(state, attributes)}

def check(label, got, want):
    ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}: got {got!r}, want {want!r}")
    return ok

async def main() -> int:
    hass = _Hass()
    proto = FakeProtocol()
    br = bridge_mod.NuvoBridge(
        hass=hass, protocol=proto, source_num=2,
        target_player="media_player.player_nemere_net",
        source_name="HA Test",
    )

    # Scenario 1 (the user's report): song 1 plays, NEXT at ~1:00
    print("Scenario 1: user report — next-track must reset counter")
    await br.start()  # no player state yet -> seed is None

    hass.states.set("playing", attrs("qid:1", "Song 1"))
    await br._on_player_state_change(FakeEvent("playing", attrs("qid:1", "Song 1")))
    check("song 1 start -> position 0", positions(proto.sent), [0])
    proto.sent.clear()

    # mid-song event with identical attrs -> debounce skips (no push at all)
    await br._on_player_state_change(FakeEvent("playing", attrs("qid:1", "Song 1")))
    check("same song, same attrs -> debounced (no push)", positions(proto.sent), [])
    proto.sent.clear()

    # pause/resume of the same song -> push happens, but position NOT reset
    hass.states.set("paused", attrs("qid:1", "Song 1", state="paused"))
    await br._on_player_state_change(FakeEvent("paused", attrs("qid:1", "Song 1")))
    check("pause same song -> position kept", positions(proto.sent), [0xFFFFFFFF])
    proto.sent.clear()

    # NEXT: new song -> must reset to 0 (this was the bug)
    await br._on_player_state_change(FakeEvent("playing", attrs("qid:2", "Song 2")))
    check("NEXT -> position 0 (reset)", positions(proto.sent), [0])
    proto.sent.clear()

    # Scenario 2: repeat-one style — same title/artist, new content id
    await br._on_player_state_change(FakeEvent("playing", attrs("qid:2", "Song 2")))
    check("repeat identical (same id) -> no false reset", positions(proto.sent), [])
    proto.sent.clear()

    await br._on_player_state_change(
        FakeEvent("playing", attrs("qid:3", "Song 2", artist="Other")))
    check("same title, new content id -> reset", positions(proto.sent), [0])
    proto.sent.clear()

    # Scenario 3: seed-on-start — HA restart mid-song must NOT reset
    print("Scenario 3: seed-on-start (no false reset on connect)")
    hass.states.set("playing", attrs("qid:9", "Mid-song"))
    br2 = bridge_mod.NuvoBridge(
        hass=hass, protocol=proto, source_num=2,
        target_player="media_player.player_nemere_net",
        source_name="HA Test",
    )
    await br2.start()
    # first event carries the SAME song that was already playing: a push
    # still happens (new bridge has no _last_state yet) but the position
    # must NOT reset — that's what seed-on-start guarantees
    await br2._on_player_state_change(FakeEvent("playing", attrs("qid:9", "Mid-song")))
    check("first event after start() -> no false reset",
          positions(proto.sent), [0xFFFFFFFF])
    proto.sent.clear()

    # and the *next* song still resets correctly
    await br2._on_player_state_change(FakeEvent("playing", attrs("qid:10", "Next")))
    check("following NEXT -> position 0", positions(proto.sent), [0])

    # Scenario 4: identify() still seeds with 0xFFFFFFFF (unchanged behaviour)
    print("Scenario 4: identify() unchanged")
    proto.sent.clear()
    br3 = bridge_mod.NuvoBridge(
        hass=hass, protocol=proto, source_num=2,
        target_player="media_player.player_nemere_net",
        source_name="HA Test",
    )
    await br3.identify()
    check("identify DISPINFO position", positions(proto.sent), [0xFFFFFFFF])

    print("\nDone.")
    return 0

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
