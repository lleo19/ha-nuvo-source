# Development & test tools

These tools exist to develop and test the Nuvo NuvoNet Source Bridge
**without owning Nuvo hardware or Chromecast/Spotify devices**. They are not
part of the installed integration.

## fake_nna.py — NuvoNet Adapter simulator

A standalone TCP server that speaks the NuvoNet (NNA) protocol, mimicking a
real NNA firmware 1.08 adapter: it accepts source registrations
(`SNUMBERS`, source name/menu/favorite declarations), serves keypad button /
menu / favorite events, and logs everything the bridge sends.

Usage:

```bash
python3 tools/fake_nna.py            # listens on :4999 by default
```

Then point a nuvo_source config entry at `socket://<host>:4999` (or use a
ser2net-style setup). Trigger synthetic keypad events as configured in the
script's source-suffix conventions (`_s{N}` trigger names route events to
source N).

## fake_targets/ — fake brand-target harness

A small Home Assistant custom integration providing fake `media_player`
entities that reproduce the **entity contracts** of real integrations
(read from HA core sources):

- `cast` — dynamic supported_features matching the core `cast` integration
  (no shuffle/repeat ever; transport flags only while media is active)
- `spotify` — full Spotify flag set, with `shuffle`/`repeat` attributes
  dropped while idle (the real integration's behaviour)
- `unavailable` — permanently unavailable entity

Control services:

- `fake_targets.simulate` — drive a profile's mode/metadata
  (e.g. profile=`spotify`, mode=`playing`)
- `fake_targets.snapshot` — log each entity's state, supported features
  and attribute keys (ground truth for capability detection)

Install like any custom component (copy `fake_targets/` into your
`custom_components/` dir), add the integration, tick the profiles you want,
then drive it from Developer Tools → Actions.

## deploy.sh

Developer convenience script: rsyncs the integration + harness to a Home
Assistant dev box and restarts it. Contains a hardcoded dev password —
**edit or remove before using**; not needed by end users of the integration.