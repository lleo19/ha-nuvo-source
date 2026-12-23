"""Async protocol engine for the NuvoNet Adapter source-side protocol.

Implements the Source Communication Protocol for NNA v0.5 [1].

Connection resilience follows the reference nuvo-serial AsyncConnection
pattern (plan §9): a streaming reader task, a background reconnect loop
with backoff, and senders that await reconnection instead of failing.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import serialx

from .const import (
    BAUD_RATE,
    CMD_END,
    ERROR_RESPONSE,
    NNA_FWUPDATE,
    NNA_PING,
    NNA_RESTART,
)

_LOGGER = logging.getLogger(__name__)

# ── Parsed event types ───────────────────────────────────────
@dataclass
class NNAEvent:
    """A parsed event from the NNA."""
    type: str          # "ping", "restart", "fwupdate", "button",
                       # "menu_req", "menu_active", "favorite",
                       # "ok", "error", "version"
    zone: int | None = None
    source: int | None = None
    raw: str = ""
    data: dict = field(default_factory=dict)


# ── Callback types ────────────────────────────────────────────
EventCallback = Callable[[NNAEvent], Awaitable[None]]
StatusCallback = Callable[[bool], None]


def _to_int(s: str) -> int:
    """Parse a protocol integer field; accepts decimal and 0x hex.

    Real hardware (FWv1.08) sends menuid as hex 0xFFFFFFFF (the spec's
    own usage example does too), while the fake/tests use decimal.
    """
    s = s.strip()
    if s.lower().startswith("0x"):
        return int(s, 16)
    return int(s)


def _esc(s: str) -> str:
    """Escape double-quotes and asterisks per spec §2.0 [1]."""
    return s.replace('\\', '\\\\').replace('"', '\\"').replace('*', '\\*')


# ── Command builders (Source → NNA) ──────────────────────────
# All commands start with "*", end with CR [1]. They live here
# (beside the parse side) so the whole wire format is in one module.

def cmd_ping():
    return "*PING"

def cmd_snumbers(used: set[int] | frozenset[int]) -> str:
    """Declare which of source numbers 1-6 this device uses [1].

    Emits six comma-separated 0/1 slots, e.g. cmd_snumbers({1}) ->
    "*SNUMBERS1,0,0,0,0,0".
    """
    slots = ",".join("1" if i in used else "0" for i in range(1, 7))
    return f"*SNUMBERS{slots}"

def cmd_sname(source: int, name: str):
    """Set the source name (max 16 chars) [1]."""
    return f'*S{source}NAME"{_esc(name)}"'

def cmd_smenu(source: int, count: int):
    """Declare top-level menu size (max 10) [1]."""
    return f"*S{source}MENU{count}"

def cmd_smenuitem(source: int, item_id: int, item_type: int,
                  albumart_id: int, desc: str):
    """Define a top-level menu item (max 40 char desc) [1]."""
    return f'*S{source}MENUITEM{item_id},{item_type},{albumart_id},"{_esc(desc)}"'

def cmd_dispinfo(source: int, duration_100ms: int, position_100ms: int, mode: int):
    """Track status: duration/position in 10ths of seconds, play mode [1]."""
    return f"*S{source}DISPINFO{duration_100ms},{position_100ms},{mode}"

def cmd_displines(source: int, layout1: int, layout2: int, layout3: int,
                  s1: str, s2: str, s3: str = "", s4: str = ""):
    """Now-playing metadata for the control pad display [1]."""
    return (
        f'*S{source}DISPLINES{layout1},{layout2},{layout3},'
        f'"{_esc(s1)}","{_esc(s2)}","{_esc(s3)}","{_esc(s4)}"'
    )

def cmd_sfavorites(source: int, count: int, *alts: int):
    """Declare favorites (max 20) with alternate source sharing [1]."""
    alts = ",".join(str(a) for a in alts[:6])
    return f"*S{source}FAVORITES{count},{alts}"

def cmd_sfavitem(source: int, item_id: int, item_type: int,
                  albumart_id: int, desc: str):
    """Define a favorite item [1]."""
    return (
        f'*S{source}FAVORITESITEM{item_id},{item_type},'
        f'{albumart_id},"{_esc(desc)}"'
    )

def cmd_zone_menu(source: int, zone: int, menu_id: int, timeout: int,
                  albumart_id: int, menu_size: int, sel_index: int,
                  first_block: int, block_size: int, desc: str):
    """Respond to a zone menu request [1]."""
    return (
        f'*S{source}Z{zone}MENU{menu_id},{timeout},{albumart_id},'
        f'{menu_size},{sel_index},{first_block},{block_size},"{_esc(desc)}"'
    )

def cmd_zone_menuitem(source: int, zone: int, item_id: int, item_type: int,
                      albumart_id: int, desc: str):
    """A single item in a zone menu response [1]."""
    return (
        f'*S{source}Z{zone}MENUITEM{item_id},{item_type},'
        f'{albumart_id},"{_esc(desc)}"'
    )

def cmd_zone_msg(source: int, zone: int, msg: str,
                  importance: int = 0, dwell: int = 0):
    """Send a text message to a zone (0 = all zones) [1]."""
    return f'*S{source}Z{zone}MSG"{_esc(msg)}",{importance},{dwell}'

def cmd_ver():
    """Query NNA firmware/hardware version [1]."""
    return "*VER"

def cmd_disable_ping():
    """Development only — disable 10-second ping requirement [1]."""
    return "*_DISABLEPING"


class NNAProtocol:
    """Manages the async serial connection to the NuvoNet Adapter."""

    RECONNECT_DELAY_START = 1.0
    RECONNECT_DELAY_MAX = 30.0

    def __init__(self, port: str, source_number: int):
        self._port = port
        self._source = source_number
        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._running = False
        self._connected = False
        self._read_task: asyncio.Task | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._reconnect_delay = self.RECONNECT_DELAY_START
        self._conn_future: asyncio.Future | None = None
        self._write_lock = asyncio.Lock()
        self._event_cb: EventCallback | None = None
        self.on_status: StatusCallback | None = None
        self._buffer = ""

    @property
    def connected(self) -> bool:
        return self._connected

    # ── Connection management ────────────────────────────────
    async def connect(self, event_cb: EventCallback | None = None) -> None:
        """Open the serial port and start the reader loop.

        Raises on failure: initial setup lets HA retry via
        ConfigEntryNotReady; link loss *after* a successful connect
        triggers the background reconnect loop instead.
        """
        if event_cb is not None:
            self._event_cb = event_cb
        self._running = True

        # Open at 57600 8N1 [1]. serialx accepts /dev/... and socket:// URLs.
        reader, writer = await serialx.open_serial_connection(
            url=self._port,
            baudrate=BAUD_RATE,
            parity=serialx.Parity.NONE,
            stopbits=serialx.StopBits.ONE,
            byte_size=8,
            exclusive=True,
        )
        self._reader = reader
        self._writer = writer
        self._connected = True
        self._reconnect_delay = self.RECONNECT_DELAY_START
        self._resolve_conn_future()
        self._fire_status()
        _LOGGER.info("Connected to NNA on %s", self._port)

        self._read_task = asyncio.create_task(
            self._read_loop(), name="nuvo_source-read"
        )

    def _resolve_conn_future(self) -> None:
        if self._conn_future is None or self._conn_future.done():
            return
        self._conn_future.set_result(True)

    def _new_conn_future(self) -> None:
        self._conn_future = asyncio.get_running_loop().create_future()

    def _fire_status(self) -> None:
        if self.on_status is None:
            return
        try:
            self.on_status(self._connected)
        except Exception:
            _LOGGER.exception("Error in NNA status callback")

    def _link_lost(self, reason: str) -> None:
        """Called when the read loop detects a dead connection."""
        if not self._running:
            return
        _LOGGER.warning("NNA link lost (%s); reconnecting", reason)
        self._connected = False
        self._new_conn_future()
        self._fire_status()
        self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(
                self._reconnect_loop(), name="nuvo_source-reconnect"
            )

    async def _reconnect_loop(self) -> None:
        """Retry connect() with exponential backoff until successful."""
        while self._running:
            try:
                await self.connect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _LOGGER.warning(
                    "NNA reconnect failed (%s); retrying in %.0f s",
                    exc, self._reconnect_delay,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, self.RECONNECT_DELAY_MAX
                )
            else:
                _LOGGER.info("NNA reconnected on %s", self._port)
                return

    # ── Reading ──────────────────────────────────────────────
    async def _read_loop(self) -> None:
        """Continuously read lines from the NNA and dispatch events."""
        assert self._reader
        while self._running:
            try:
                # NNA responses end with CR LF [1]
                line = await self._reader.readline()
            except asyncio.CancelledError:
                raise
            except (serialx.SerialException, OSError) as exc:
                self._link_lost(repr(exc))
                return
            except Exception:
                _LOGGER.exception("Unexpected error in NNA read loop")
                self._link_lost("unexpected error")
                return

            if not line:
                self._link_lost("EOF")
                return

            text = line.decode("latin-1").strip()
            if not text:
                continue

            # Error response [1]
            if text.startswith(ERROR_RESPONSE):
                _LOGGER.warning("NNA error response: %s", text)
                continue

            try:
                event = self._parse(text)
            except Exception:
                _LOGGER.exception("Error parsing NNA line: %r", text)
                continue
            if event and self._event_cb:
                try:
                    await self._event_cb(event)
                except Exception:
                    _LOGGER.exception(
                        "Error handling NNA event %s", event.type
                    )

    def _parse(self, line: str) -> NNAEvent | None:
        """Parse a single NNA response line into an NNAEvent."""
        # #OK [1]
        if line == "#OK":
            return NNAEvent(type="ok", raw=line)

        # #VER"NV-NNA FWv1.00 HWv0" [1]
        if line.startswith("#VER"):
            return NNAEvent(
                type="version", raw=line,
                data={"payload": line[4:].strip('"')},
            )

        # #PING [1]
        if line == NNA_PING:
            return NNAEvent(type="ping", raw=line)

        # #RESTART"NuvoNet" or #RESTART"Bridge" [1]
        if line.startswith(NNA_RESTART):
            return NNAEvent(type="restart", raw=line)

        # #FWUPDATE [1]
        if line == NNA_FWUPDATE:
            return NNAEvent(type="fwupdate", raw=line)

        # #ZzSsBUTTON b,action,menuid,itemid,itemindex [1]
        # Real FWv1.08 hardware inserts a constant "TWO" token after
        # "BUTTON" (#Z2S2BUTTONTWO2,1,0,0,0) and sends menuid as hex
        # (0xFFFFFFFF); tolerate both.
        m = re.match(r"#Z(\d+)S(\d+)BUTTON\D*(.*)$", line)
        if m:
            z, s = int(m.group(1)), int(m.group(2))
            fields = m.group(3).split(",")
            vals = []
            for f in fields[:5]:
                try:
                    vals.append(_to_int(f))
                except ValueError:
                    vals.append(0)
            while len(vals) < 5:
                vals.append(0)
            btn, action, menuid, itemid, itemindex = vals
            return NNAEvent(
                type="button", zone=z, source=s, raw=line,
                data={
                    "button": btn,
                    "action": action,
                    "menuid": menuid,
                    "itemid": itemid,
                    "itemindex": itemindex,
                },
            )

        # #ZzSsMENUREQ menuid,up,location,itemindex,... [1]
        m = re.match(
            r"#Z(\d+)S(\d+)MENUREQ\s*(.+)", line
        )
        if m:
            z, s = int(m.group(1)), int(m.group(2))
            args = m.group(3).split(",")
            def _arg(i: int) -> int:
                try:
                    return _to_int(args[i])
                except (ValueError, IndexError):
                    return 0
            return NNAEvent(
                type="menu_req", zone=z, source=s, raw=line,
                data={
                    "menuid": _arg(0),
                    "up": _arg(1),
                    "location": _arg(2),
                    "itemindex": _arg(3),
                },
            )

        # #ZzSsMENUACTIVE menuid,exit [1] — menuid may be hex (0x00000001)
        m = re.match(r"#Z(\d+)S(\d+)MENUACTIVE\s*(0[xX][0-9a-fA-F]+|\d+),(\d+)", line)
        if m:
            z, s = int(m.group(1)), int(m.group(2))
            return NNAEvent(
                type="menu_active", zone=z, source=s, raw=line,
                data={"menuid": _to_int(m.group(3)),
                      "exit": _to_int(m.group(4))},
            )

        # #SsFAVORITE favoriteid [1]
        m = re.match(r"#S(\d+)FAVORITE\s*(\S+)", line)
        if m:
            s = int(m.group(1))
            try:
                fav = _to_int(m.group(2))
            except ValueError:
                fav = 0
            return NNAEvent(
                type="favorite", source=s, raw=line,
                data={"favoriteid": fav},
            )

        _LOGGER.debug("Unparsed NNA line: %s", repr(line))
        return None

    # ── Writing ──────────────────────────────────────────────
    async def send(self, command: str) -> None:
        """Send a command to the NNA (appends CR per spec [1]).

        If the link is down, waits for the reconnect loop to restore it
        (reference AsyncConnection behaviour) instead of failing.
        """
        if not self._running:
            raise RuntimeError("NNA protocol is not running")
        if not self._connected:
            if self._conn_future is None:
                self._new_conn_future()
            _LOGGER.debug("NNA not connected; awaiting reconnect to send")
            await self._conn_future
        async with self._write_lock:
            if self._writer is None:
                raise serialx.SerialException("NNA not connected")
            # Branch cp1250: Central+Eastern European encoding instead of the
            # spec's latin-1. The NNA firmware decodes as latin-1, so Hungarian
            # ő/ű (CP1250 bytes F5/FB) render as õ/û — visible, one diacritic
            # short (user-confirmed on hardware 2026-12-23). Trade-off: 47
            # Western latin-1 letters (ñ à ð þ ÿ…) are unencodable in cp1250
            # and degrade to '?'. errors="replace" keeps the send crash-free.
            data = (command + CMD_END).encode("cp1250", errors="replace")
            self._writer.write(data)
            await self._writer.drain()
            _LOGGER.debug("→ %s", command)

    async def send_batch(self, commands: list[str]) -> None:
        """Send multiple commands in sequence (e.g. re-identify after RESTART)."""
        for cmd in commands:
            await self.send(cmd)
            await asyncio.sleep(0.05)  # small inter-command gap

    async def close(self) -> None:
        """Shut down the connection."""
        self._running = False
        self._connected = False
        for task in (self._read_task, self._reconnect_task):
            if task is not None and not task.done():
                task.cancel()
        if self._conn_future is not None and not self._conn_future.done():
            self._conn_future.cancel()
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
        self._fire_status()
        _LOGGER.info("NNA connection closed")
