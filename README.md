# Nuvo NuvoNet Source Bridge

A Home Assistant custom integration that connects **Nuvo Grand Concerto / Essentia E6G**
whole-home audio systems equipped with a NuvoNet adapter (NV-NNA or NV-MP) to third-party
Home Assistant media players, to share media metadata and bridge keypad buttons presses and menus.

The NuvoNet Adapter (NV-NNA or NV-MP) enables Nuvo Grand Concerto and Essentia G systems to 
seamlessly integrate the keypads with third-party media players. They expose a serial port
and use the "Source Communication Protocol" to translate between the NuvoNet proprietary RS-485 bus
and RS-232 serial port.

The **NuVo Grand Concerto / Essentia E6G** whole-home audio systems can be integrated
into Home Assistant using the **Nuvo multi-zone amplifier (serial)**, an excellent
custom integration created by @sprocket-9, also available in HACS/Marketplace. 
The **Nuvo NuvoNet Source Bridge** custom integration in most cases is used along the component created 
by @sprocket-9, but it is not dependent on it, and it does not replace it.

It is assumed that a Nuvo Grand Concerto or Essentia G system, the NuvoNet adapter, and any third-party
audio systems, for example the Lyrion Music Server (recommended) and its supported players, Music Assistant, Chromecast dongle,
or a standalone Spotify integration are all set up and functioning. The NuvoNet adapter must be configured
using the Nuvo Configurator software, with at least 1 or more, up to 6, sources configured as NuvoNet sources.
The serial port of the NuvoNet adapter must connected to Home Assistant directly or with a serial-to-ethernet
software or hardware device.

## How it works
The **Nuvo NuvoNet Source Bridge** is a stateless bridge which listens to messages and updates on the NuvoNet bus
and to the subscribed Home Assistant media_player device, and translates two-way between these.

```
Nuvo Grand Concerto keypad <──NuvoNet protocol──> NNA adapter <──serial──> Home Assistant(HA)
  buttons/menus/favorites                                                  │
                                                                           ▼
                                                                   media_player services
                                                                  (play/pause/next/prev,
                                                                shuffle, repeat, play_media)
                                                                           │
keypad display <─────────── DISPINFO / DISPLINES <────────────── HA player state changes
```

- **Keypad → HA:** button presses, menu selections and favorite picks are
  translated into `media_player` service calls against the target player
  configured for that source number.
- **HA → keypad:** player state changes push track/artist/album/title metadata
  and play-state to the Nuvo keypad display in real time.
- **Capability-aware menus:** menu items (Queue / Shuffle / Repeat / Playlists)
  are offered only when the selected target player actually supports them.
  
## Features

- **Multisource:** one NNA link, up to six source numbers, each with its own
  name (≤16 chars) and its own target `media_player`
- **Adaptive menus:** items appear/disappear live as the target's capabilities
  change (verified on Nuvo NNA firmware 1.08)
- **LMS (Squeezebox) support:** favorites (OPML-backed), playlists, queue
  browsing, shuffle/repeat cycling
- **Brand-agnostic targets:** capability detection is attribute-based, so any
  `media_player` works; Chromecast- and Spotify-shaped entities have been
  verified against HA core integration sources
- **Zone messages:** `nuvo_source.send_zone_message` service for text banners
  on keypads (info / warning / error / flash)
- **Diagnostics sensors:** connection status and NNA firmware version per entry
- **Options flow:** re-point sources at different players (e.g. after a hardware
  replacement) from the UI — no delete/re-add, no storage surgery

The Nuvo NuvoNet Source Bridge **does NOT**:
   - Control zones, volume, or mute (this is done by the component from sprocket-9)
   - Create a new MediaPlayer entity (the linked media_player device already exists in Home Assistant)
   - Implement an audio output

## Installation

### HACS (recommended)

1. HACS → ⋮ → **Custom repositories**
2. Add `https://github.com/lleo19/ha-nuvo-source` with category **Integration**
3. Install **Nuvo NuvoNet Source Bridge**, restart Home Assistant

### Manual

Copy `custom_components/nuvo_source/` into your HA config directory's
`custom_components/`, restart, then add the integration via the UI.

## Configuration

1. **Settings → Devices & Services → Add Integration → "Nuvo NuvoNet Source
   Bridge"**
2. Enter the **port URL**: a local serial device (`/dev/ttyUSB0`) or a network
   URL (`socket://host:port`, e.g. via ser2net or a serial-to-network adapter)
3. Add one or more **sources**: source number (1–6), display name (≤16 chars),
   and the target `media_player` entity. Tick "add another" to claim more source
   numbers on the same link.

The integration registers itself with the NNA on connect (source declaration,
menu declaration, initial metadata) and re-identifies automatically after an
NNA restart.

## Services

### `nuvo_source.send_zone_message`
(note: this functionality also exists in the component created by sprocket-9)

Send a text message to a Nuvo zone (or all zones) on a source:

| Field | Required | Description |
|---|---|---|
| `zone` | yes | Nuvo zone number (0–20; 0 = all zones on the source) |
| `message` | yes | Text to display |
| `importance` | no | `info` (default), `warning`, `error`, `flash` |

Example:

```yaml
service: nuvo_source.send_zone_message
data:
  zone: 6
  message: Front door opened
  importance: info
```

## Sensors

The config entry exposes two diagnostic sensors: **connection** (online /
offline, with auto-reconnect) and **NNA firmware version**.

## Known limitations

- **Cast app metadata:** Home Assistant core knowingly treats some Cast app
  media info (e.g. Netflix) as unreliable; keypad metadata for those apps may
  lag or be incomplete. This is a core-integration limitation, not this
  component.
- **Cold-start favorites:** on HA start the integration may briefly query LMS
  favorites before the Squeezebox integration is ready; a deferred refresh
  recovers within seconds (cosmetic log noise only).
- **Minimum HA version:** developed and hardware-verified on HA 2026.12;
  older 2025.x installs should work (repeat modes degrade gracefully via the
  capability guards).

## Development & testing
Development of this custom component for Home Assistant was orchestrated by using
**OpenCode**, an open-source coding agent, backed with a local open-source LLM.

The `tools/` directory contains hardware-free test aids:

- **`tools/fake_nna.py`** — a simulator of the NuvoNet Adapter (NNA protocol
  over TCP) for developing against the protocol without hardware
- **`tools/fake_targets/`** — a Home Assistant integration providing fake
  `media_player` entities that emulate Chromecast-, Spotify- and
  unavailable-shaped targets, for testing capability detection and menu
  adaptation

See `tools/README.md` for usage.

## License

MIT — see [LICENSE](LICENSE)
