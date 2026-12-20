# groundtrack

Unattended GNU Radio ground station automation for tracking multiple
satellites on a single shared SDR and rotor. Originally built for the
GEOSCAN cubesat constellation; now satellite-agnostic - any mix of
decode-and-relay satellites (a live downstream decoder receives
continuously-updated telemetry frames during each pass, via
[gr-satellites](https://github.com/daniestevez/gr-satellites) and a
small relay process that keeps the connection open across passes) and
recording-only satellites (raw IQ capture, no decoder required) can
share the same schedule, the same hardware, and the same toolkit. Also
uses Hamlib and Skyfield.

Point it at your ground station's coordinates and SDR, and it predicts
upcoming passes for review/approval, then for each approved pass:
retunes for live Doppler shift via a Hamlib `rigctld`, points an antenna
rotor via `rotctld`, records an IQ file, and - for satellites configured
with a downstream decoder - forwards decoded KISS frames through a relay
that stays connected across every pass - no manual tuning, no
re-clicking "Engage" in Gpredict, no reconnecting your decoder every
AOS. Satellites with no decoder yet just record raw IQ for later
analysis; nothing else in the toolkit requires one.

**Works beside lorascan.** On a computer that also runs the [N6RFM/lorascan](https://github.com/N6RFM/lorascan) scanner, the two programs
share the radio between passes ([how](docs/stations.md#sharing-a-radio-with-a-lorascan-scanner)) and one Celestrak download of orbital
elements ([how](docs/stations.md#sharing-orbital-elements-with-lorascan)), so Celestrak is asked once, not twice. The same list can be read in Gpredict ([how](docs/stations.md#sharing-orbital-elements-with-lorascan)).

**What it assumes you already have:** GNU Radio 3.10+ with an SDR
supported by `gr-osmosdr` (developed against an Airspy), `gr-satellites`
installed (only needed for satellites that decode - recording-only
satellites don't need it), Hamlib (`rigctld`/`rotctld`), Python 3 with
`skyfield` and `pyyaml`, and (optionally) a Hamlib-compatible antenna
rotor and its serial interface.

**What it doesn't do:** demodulation/decoding itself (that's
`gr-satellites`, for satellites that use it), or drive a rotor/radio
that Hamlib doesn't already support.

## Quick start

```
git clone git@github.com:n6rfm/groundtrack.git
cd groundtrack
cp radios.example.yaml radios.yaml        # the repo ships in the multi-station layout
cp satellites.example.yaml beam/satellites.yaml
export GROUNDTRACK_STATION=beam             # one radio? set this once and forget it
python3 setup_station.py                  # your coordinates; points the station at the shared TLE folder
python3 doctor.py
```
Each radio/antenna system is a "station" - a folder of its own (`beam/` holds the
shipped example flowgraphs); with one radio you simply use `beam` (delete the `helix:`
block from `radios.yaml`). See [Stations](docs/stations.md).

See [Setup](docs/setup.md) for the full walkthrough, and
[Troubleshooting](docs/troubleshooting.md) if something doesn't come
back clean.

## Documentation

This README is deliberately short - everything else lives in `docs/`,
split by what you're actually trying to do:

| Doc | What's in it |
|---|---|
| [Setup](docs/setup.md) | One-time setup, from a fresh clone to a passing `doctor.py` |
| [Daily Workflow](docs/daily-workflow.md) | The actual session-to-session routine: TLE refresh, preflight, planning, execution |
| [Adding a Satellite](docs/adding-satellites.md) | Decode-and-relay vs. recording-only vs. `extra_outputs` (a satellite output that bypasses the relay and connects straight to its own downstream app), editing, enabling/disabling |
| [Architecture](docs/architecture.md) | How the pieces fit together, `kiss_encode_pdu`, folder layout |
| [Relay and Bridging](docs/relay-and-bridging.md) | `relay.py`, `tcp_bridge.py`, which one a satellite actually uses, port conventions |
| [Stations](docs/stations.md) | More than one radio/antenna system: a folder per station, the GUI's station switch, running them side by side, sharing one TLE file |
| [Tracking Control](docs/tracking-control.md) | Doppler control, antenna/rotor control, lead-ahead targeting, measuring and configuring your rotor's real limits |
| [Scripts Reference](docs/scripts-reference.md) | What every script does, including `doctor.py` in depth |
| [Testing](docs/testing.md) | The full end-to-end test recipe, sending test frames, verifying Doppler/rotor without a real pass |
| [Remote Dashboard](docs/remote-dashboard.md) | `dashboard.py` (live web page per computer), viewing the other computer's through your own server, and `--check` when it breaks |
| [Diagrams](docs/diagrams.md) | Three pictures: the schedule from orbital data to a checked recording, where the signal goes for each kind of satellite, and the dashboard tunnel |
| [Backup and restore](docs/backup.md) | `backup_state.py` / the GUI's **Backup settings...**: saving everything GitHub does not have, how often, and getting it back after a disk failure |
| [Troubleshooting](docs/troubleshooting.md) | Common problems and known caveats |
| [Environment](docs/environment.md) | What's actually confirmed working, and how to check your own versions live |
| [GUI.md](GUI.md) | The optional `groundtrack_gui.py` interface over these same CLI tools |

## GUI (optional)

`groundtrack_gui.py` gives you a table of every satellite plus buttons
for the actions documented above - add/edit/enable/disable/delete, run
checks, refresh TLEs, plan and execute passes. Click a column heading to sort the table (alphabetical or numerical; click again to reverse, a third time for file order). It's entirely optional:
every action is a real subprocess call to the exact same scripts and
flags documented here, so the CLI tools work identically whether or not
you ever open the GUI. See [GUI.md](GUI.md) for the full picture,
including why a few buttons open their own terminal window instead of
running inline, and how to manage `extra_outputs` (a satellite's
second output, bypassing the relay - see [Adding a
Satellite](docs/adding-satellites.md)) through the Edit dialog rather
than by hand-editing YAML.

```
python3 groundtrack_gui.py
```

## Authors

- N6RFM
- Claude (Anthropic)

## License

MIT - see LICENSE.
