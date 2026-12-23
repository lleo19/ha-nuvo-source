#!/usr/bin/env python3
"""Fake NuvoNet Adapter for testing the nuvo_source bridge.

Speaks the Source Communication Protocol for NNA (rev 0.5) over TCP,
so the bridge can be tested with socket://host:port without hardware.

Behaviour:
  - on connect: sends #RESTART"Bridge" (source must re-identify)
  - every 10 s: sends #PING, expects *PING reply within 10 s
  - answers every *command with #OK (except *VER and *PING per spec)
  - logs all traffic to stdout

Test injection: drop files named after triggers into TRIGGER_DIR
(default /opt/ha/tools/triggers/); each is sent once to all connected
clients, then removed. Triggers:
  restart            -> #RESTART"Bridge"
  ping               -> #PING
  ver                -> waits for *VER, then answers (automatic anyway)
  button_1..4        -> real-hardware format: DOWN(1)+UP(2) action pair,
                        e.g. #Z1S1BUTTON2,1,0,0,0 then ,2,
                        (OK also gets the hex 0xFFFFFFFF menuid like FWv1.08)
  buttonx_2..4       -> FWv1.08 "BUTTONTWO" token variant, e.g.
                        #Z1S1BUTTONTWO2,1,0,0,0 (+UP pair)
  menureq            -> #Z1S1MENUREQ 0,0,0,0
  menuactive          -> #Z1S1MENUACTIVE 0,1
  favorite            -> #S1FAVORITE 1234

  Any trigger may carry a "_s{N}" suffix to target a different source
  number, e.g. button_2_s3 -> #Z1S3BUTTON2,... / favorite_s5 ->
  #S5FAVORITE (multisource routing tests, plan §18.6).

Usage: fake_nna.py [port]        (default 10003)
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 10003
TRIGGER_DIR = os.environ.get("NNA_TRIGGER_DIR", "/opt/ha/tools/triggers")
PING_INTERVAL = 10.0
PING_TIMEOUT = 10.0

def _pair(btn: int, menuid: str, s: int) -> list[str]:
    """Real FWv1.08 sends every press as DOWN(action=1) + UP(action=2)."""
    return [
        f"#Z1S{s}BUTTON{btn},1,{menuid},0,0",
        f"#Z1S{s}BUTTON{btn},2,{menuid},0,0",
    ]


def _pairx(btn: int, s: int) -> list[str]:
    """FWv1.08 "BUTTONTWO" token variant (+UP pair)."""
    return [f"#Z1S{s}BUTTONTWO{btn},{a},0,0,0" for a in (1, 2)]


def trigger_messages(key: str) -> list[str] | None:
    """Build the wire messages for a trigger key.

    Keys may carry a "_s{N}" suffix to target source number N (default 1),
    e.g. "button_2_s3" -> #Z1S3BUTTON2,... (multisource routing tests).
    """
    s = 1
    m = re.search(r"_s(\d+)$", key)
    if m:
        s = int(m.group(1))
        key = key[: m.start()]

    if key == "restart":
        return ['#RESTART"Bridge"']
    if key == "ping":
        return ["#PING"]
    if key in ("button_1", "buttonx_1"):
        return _pair(1, "0xFFFFFFFF", s) if key == "button_1" else [
            f"#Z1S{s}BUTTONTWO1,{a},0xFFFFFFFF,2,3" for a in (1, 2)
        ]
    if key in ("button_2", "button_3", "button_4"):
        return _pair(int(key[-1]), "0", s)
    if key in ("buttonx_2", "buttonx_3", "buttonx_4"):
        return _pairx(int(key[-1]), s)
    if key == "menureq":
        return [f"#Z1S{s}MENUREQ 0,0,0,0"]
    if key == "menuactive":
        return [f"#Z1S{s}MENUACTIVE 0,1"]
    if key == "favorite":
        return [f"#S{s}FAVORITE 1234"]
    return None


def split_lines(buf: bytes) -> tuple[list[str], bytes]:
    """Split buffer into complete lines; CR, LF and CRLF all terminate."""
    lines: list[str] = []
    while buf:
        # find first terminator
        idx_cr = buf.find(b"\r")
        idx_lf = buf.find(b"\n")
        if idx_cr == -1 and idx_lf == -1:
            break
        if idx_cr == -1 or (idx_lf != -1 and idx_lf < idx_cr):
            end, term_len = idx_lf, 1
        else:
            end, term_len = idx_cr, 1
            # consume paired CRLF
            if idx_lf == idx_cr + 1:
                term_len = 2
        lines.append(buf[:end].decode("latin-1"))
        buf = buf[end + term_len:]
    return lines, buf


class FakeNNA:
    def __init__(self) -> None:
        self.clients: set[asyncio.StreamWriter] = set()
        self.last_ping_reply: float = 0.0

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        print(f"[+] client connected: {peer}", flush=True)
        self.clients.add(writer)

        # NNA tells the source to re-identify (spec §3.2/§3.4)
        await self.send(writer, '#RESTART"Bridge"')

        buf = b""
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf += chunk
                lines, buf = split_lines(buf)
                for text in lines:
                    if not text:
                        continue
                    print(f"[<- {peer}] {text!r}", flush=True)
                    await self.respond(writer, text)
        except (ConnectionResetError, asyncio.IncompleteReadError):
            pass
        finally:
            self.clients.discard(writer)
            print(f"[-] client disconnected: {peer}", flush=True)
            try:
                writer.close()
            except Exception:
                pass

    async def respond(self, writer: asyncio.StreamWriter, text: str) -> None:
        if not text.startswith("*"):
            print(f"[!] non-command from source: {text!r}", flush=True)
            await self.send(writer, "#?")
            return
        if text == "*PING":
            self.last_ping_reply = time.time()
            return  # no response required per spec §3.5
        if text == "*VER":
            await self.send(writer, '#VER"NV-NNA FWv1.00 HWv0"')
            return
        await self.send(writer, "#OK")

    async def send(self, writer: asyncio.StreamWriter, msg: str) -> None:
        data = (msg + "\r\n").encode("latin-1")
        writer.write(data)
        await writer.drain()
        print(f"[->] {msg!r}", flush=True)

    async def ping_loop(self) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL)
            if not self.clients:
                continue
            print("[*] sending #PING to all clients", flush=True)
            dead = set()
            for writer in self.clients:
                try:
                    writer.write(b"#PING\r\n")
                    await writer.drain()
                except Exception:
                    dead.add(writer)
            self.clients -= dead
            # warn if a connected client missed a ping cycle
            if self.clients and self.last_ping_reply:
                age = time.time() - self.last_ping_reply
                if age > PING_INTERVAL * 1.5:
                    print(f"[!] last *PING reply {age:.1f}s ago", flush=True)

    async def trigger_loop(self) -> None:
        """Watch TRIGGER_DIR; each trigger file is sent once, then removed."""
        os.makedirs(TRIGGER_DIR, exist_ok=True)
        while True:
            await asyncio.sleep(1)
            if not self.clients:
                continue
            try:
                names = sorted(os.listdir(TRIGGER_DIR))
            except OSError:
                continue
            for name in names:
                path = os.path.join(TRIGGER_DIR, name)
                key = name.split(".")[0]
                msg = trigger_messages(key)
                try:
                    os.remove(path)
                except OSError:
                    continue
                if msg is None:
                    print(f"[?] unknown trigger: {name}", flush=True)
                    continue
                print(f"[T] trigger '{key}' -> {msg!r}", flush=True)
                dead = set()
                for writer in self.clients:
                    try:
                        for m in msg:
                            writer.write((m + "\r\n").encode("latin-1"))
                        await writer.drain()
                    except Exception:
                        dead.add(writer)
                self.clients -= dead


async def main() -> None:
    nna = FakeNNA()
    server = await asyncio.start_server(nna.handle_client, "0.0.0.0", PORT)
    print(f"[+] fake NNA listening on 0.0.0.0:{PORT}", flush=True)
    print(f"[+] trigger dir: {TRIGGER_DIR}", flush=True)
    asyncio.create_task(nna.ping_loop())
    asyncio.create_task(nna.trigger_loop())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass