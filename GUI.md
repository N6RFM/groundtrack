# groundtrack GUI

`groundtrack_gui.py` is a Tkinter GUI over the existing command-line
tools - a way to see the whole fleet at a glance and manage satellites
with a click, without needing to remember every script's exact flags.

**It's a layer on top of the CLI tools, not a replacement for them.** If
it's ever abandoned, deleting `groundtrack_gui.py` undoes the entire
thing - nothing else in the repo depends on it, and nothing about how
the CLI tools work changes whether or not this GUI exists alongside
them.

## The one rule everything else follows

**The GUI never edits `satellites.yaml` (or any other config) directly,
and never reimplements a script's logic.** Every action is a real
subprocess call to the exact same script and flags you'd type at the
terminal yourself - one code path for "how do I add a satellite," not
two that can quietly drift apart from each other over time. The only
things the GUI does entirely on its own are read-only: parsing
`satellites.yaml` to build the table, and checking file existence/
modification times for the "Gaps found" column.

## Stations (only when `radios.yaml` exists)

With more than one radio/antenna system (see [Stations](docs/stations.md)), a
row across the top - **Active station** - switches the whole window between
them. It opens on `radios.yaml`'s default (the beam, in the examples) every time, never on
whatever you used last; `--radio NAME` opens it on another. The active
station is green and sunken, with a badge you can't miss: orange **BEAM
CONTROL ON (host:port)** if that station has a rotor, muted **no rotor -
antenna never moved** if not. A **●** marks any station whose `run_passes.py`
is running (re-read every few seconds - those runs live in terminals this
window doesn't control).

Switching changes the working folder, the table, the title (`[helix]`), and
clears the output pane. Switching to a station that's already running
`run_passes.py` tells you so - it only changes what this window shows; that
run carries on untouched - and **Start run_passes.py** on such a station is
refused up front rather than in a terminal that opens and immediately fails.
Every button below acts on the active station. With no `radios.yaml` none of
this appears and nothing changes.

**Sorting the table:** click a column heading to sort by it - Satellite alphabetically (GEOSCAN-2 before GEOSCAN-10), NORAD and Freq numerically, Enabled, Mode, and Gaps found by how many gaps. Click again to reverse (the arrow shows the direction), and a third time to return to the order in `satellites.yaml`. The choice is kept when the table refreshes; the order in the file is never changed.

## Satellite management

The buttons sit in three labeled rows: **Satellites** (Refresh, Add, Edit, View YAML, Enable, Disable and, last, Delete),
**Flowgraphs** (Build missing .grc, Regenerate, Vet, Vet --fix, Suggest extra_outputs) and **Share and back up**
(Export, Import, Backup settings). Buttons that work on rows act on the satellites selected in the table above:

| Button | What it actually runs |
|---|---|
| Refresh | (read-only - re-parses `satellites.yaml` and re-checks each satellite's files) |
| Add satellite... | `add_satellite.py --name ... --norad ... --freq ...` (plus `--record-only` if checked, plus `--producer-port`/`--consumer-port` if you've overridden the suggested defaults) - or, if Recording-only and "Also build its .grc from a template" are both checked, `new_record_only_satellite.py --name ... --norad ... --freq ... --template ... --yes` instead (plus `--record-iq-toggle` if checked), which builds the .grc, adds the entry, and compiles it in one step (the template box is a picker: the template whose own frequency is nearest to the downlink you typed is chosen for you, 2 m versus 70 cm, and a choice of your own sticks) |
| Edit selected | `edit_satellite.py NAME` with whichever fields you changed - see below |
| Enable / Disable | `toggle_satellite.py --enable/--disable NAME` |
| Regenerate .grc | `grcc flowgraphs/<name>.grc` |
| Vet .grc | `vet_grc.py flowgraphs/<name>.grc` - read-only, shown in the output pane |
| Vet --fix .grc | `vet_grc.py --fix flowgraphs/<name>.grc` - confirms first (this one writes to the `.grc`), then shows the diff in the output pane |
| Delete selected | `delete_satellite.py NAME --yes` |
| View YAML | shows the selected satellite's `satellites.yaml` entry (read-only) |
| Suggest extra_outputs | `suggest_extra_outputs.py` for the selected satellite, in its own window |

Both **Add satellite...** and **Edit selected** open a real form, not a
chain of popups - every field visible at once, and critically, **a
failure leaves the form open with everything you typed still there**
rather than losing your input. `run_cmd()` returns `(returncode,
output)` specifically so these dialogs can tell success from failure and
only close themselves on success.

## Editing a satellite

**Edit selected** opens with the satellite's current values pre-filled:
NORAD, frequency, min elevation, producer/consumer ports (if it uses the
relay), and an Enabled checkbox. **Save only ever writes to
`satellites.yaml` - it never touches the `.grc`.** If a change here (a
new frequency, a corrected NORAD) needs the `.grc` updated to match,
that's a separate, deliberate step you do yourself in GRC - `groundtrack`
doesn't automate `.grc` editing anywhere, after repeatedly finding that
kind of automation more fragile than doing it by hand (a stray internal
`id` field, blocks left unconfigured instead of removed, an orphaned
embedded-Python block left disconnected on the canvas - three separate
real bugs, across three separate satellites).

### extra_outputs

Some satellites have a second (or third) live output that a specific
downstream app connects to directly, bypassing `relay.py` entirely - see
[docs/adding-satellites.md](docs/adding-satellites.md) for the full rationale
(`relay.py` is a plain TCP byte-forwarder; a protocol like ZeroMQ
PUB/SUB already handles the connect/disconnect robustness it exists to
provide for raw TCP, so there's no reason to route it through the
relay).

The Edit dialog shows a live list of the satellite's current
`extra_outputs`, with **Add output...** and **Remove selected** buttons.
Each one is its own `edit_satellite.py` call and takes effect
immediately - separately from the **Save** button, which only covers the
fields above it (NORAD, frequency, ports, enabled). This is called out
directly in the dialog since it's a real, easy thing to miss otherwise.

**Add output...** opens a small sub-form: a name, a protocol dropdown
(`tcp_server` / `tcp_client` / `tcp_bridge` / `zeromq_pub`), the block's
exact name in the `.grc`, and a port-or-address field that relabels
itself and pre-fills a sensible default depending on which protocol is
selected. Choosing `tcp_bridge` also reveals a second field, **Bridge
port**, since that protocol needs both the flowgraph's own port and the
separate port the real downstream consumer should connect to - see [The tcp_bridge](docs/architecture.md) in the architecture doc for why a `TCP_SERVER` flowgraph needs this
extra step where the other three protocols don't.

At the top of that sub-form is a **"Copy from existing output"**
dropdown, listing every `extra_outputs` entry across every satellite
currently configured (e.g. `ASRTU-1_SSDV: ssdv_viewer (tcp_bridge, port
9985, bridge 19985)`). Picking one pre-fills protocol, block, and
port/address (and bridge port, for `tcp_bridge`) from that entry as a
starting point - the new output's own name is left blank, since that
should be specific to the satellite you're adding it to, not copied
verbatim. This exists because satellites that need `extra_outputs` tend
to come in families sharing the same downstream app and connection shape
(ASRTU-1_SSDV and BY70-4 both feed the same SSDV viewer and telemetry
upload agent, sharing the same `bridge_port` since only one of them is
ever actually transmitting at a time) - once one satellite's outputs are
set up correctly, the next one shouldn't need retyping protocol/block
conventions from scratch.

`edit_satellite.py --extra-output-name NAME ...` only ever touches
`satellites.yaml`. If the `.grc`'s actual block (its name, port, or
address) needs to change too, that's still a separate, manual edit to
the `.grc` itself - the script says so after any `extra_outputs` change.

## Why some buttons open a new terminal window instead

Three actions never exit on their own, or need real keyboard input the
GUI has no way to provide:

- **`relay.py`** - a persistent process, meant to be started once and
  left running for an entire session
- **`tcp_bridge.py`** - same reasoning, for satellites whose flowgraph
  runs its own `TCP_SERVER` instead of connecting out as a client
- **`run_passes.py`** - waits indefinitely for AOS and keeps running
  until you stop it
- **`plan_passes.py --interactive`** - prompts for a y/n answer per pass
  on stdin

Running any of these the same way as `preflight.py` (a blocking,
output-captured subprocess call) would freeze the entire GUI - Tkinter's
event loop can't do anything else while waiting on a process that never
finishes, and it has no way to type an answer into one that's waiting on
stdin. Instead, these four are launched as fully detached processes in
their own terminal window (`gnome-terminal`, `konsole`,
`xfce4-terminal`, `x-terminal-emulator`, or `xterm` - whichever is found
first), so you can watch live output and Ctrl-C them independently of
the GUI. If none of those terminal emulators are installed, the GUI
tells you the exact command to run by hand instead of failing silently.

Each of these is launched via a shared `spawn_in_terminal()` helper that
explicitly `cd`s to the repo root first and holds the window open after
the process exits, success or crash - without both of those, a terminal
emulator like `gnome-terminal` can silently start in the wrong directory
(its client/server model doesn't reliably inherit this process's cwd)
and close instantly the moment the command inside it exits, hiding any
real error before you can read it.

**Colours and title.** These windows are set to white on black and titled with the script and station (for
example `groundtrack: run_passes.py [helix]`), using the standard xterm escape sequences that every terminal
program listed above understands, so they look the same whatever colour scheme the terminal's own default profile
uses. To change them, edit `TERMINAL_BG` and `TERMINAL_FG` near the top of `groundtrack_gui.py`.

**The GUI has no idea what state these are in once launched.** It
doesn't know if `relay.py` is still running, crashed, or was closed -
that's a real limitation of the detached-process approach, traded
deliberately for never risking a frozen GUI. `doctor.py`'s own
process-detection (already built, already used from the CLI) would be
the natural way to surface "is this actually running" back in the GUI
later, if that becomes worth doing.

## TLE data, checks, and the pass scheduler

| Button | What it actually runs |
|---|---|
| Load TLE file... | Opens a file chooser and runs `update_tle.py --extra-tle FILE`: the normal SatNOGS update plus a by-name search of a Celestrak list you saved yourself - for when Celestrak is blocking this computer. Save Celestrak's "active" list (the JSON form, `https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=json`) from another network or a VPN, then pick the file here. A TLE file also works. The list is then reused for 12 hours, so "Run update_tle.py" doesn't ask Celestrak again |
| Run update_tle.py | `update_tle.py` with no flags - fetches every configured satellite's TLE from SatNOGS in one bulk download (including "temporary ID" satellites too new for Celestrak's official catalog), falling back to an individual Celestrak lookup per-satellite for anything SatNOGS doesn't have, and then to a by-name search of Celestrak's "active" list for any temporary-ID satellite still missing (the list is saved for 12 hours; the output shows each match) |
| Run preflight.py (full check) | exactly that, captured and shown in the output pane |
| Run doctor.py | exactly that |
| Run doctor.py --fix | actually removes/moves stray compiled files it finds, rather than just printing the commands |
| Open dashboard | opens the local dashboard (`http://127.0.0.1:8750`) in your browser; if it is not running, asks whether to start `dashboard.py` in its own window first |
| Clean old IQ files (new window) | `clean_iq.py --ask` in its own terminal: lists the old `.iq` files that would go, asks y/N, then moves them to the Trash. Never touches a file being recorded (open, written to in the last 15 minutes, or younger than 24 hours) |
| Build missing .grc... | for a satellite added **without** its flowgraph (the "Also build its .grc" box was not ticked): asks only which template to use (the nearest-frequency one is pre-selected), then runs `new_record_only_satellite.py --name ... --norad ... --freq ... --min-elev ... --template ... --yes` with the satellite's own values - nothing to retype, nothing to delete. Refused with an explanation for a relay satellite (build its flowgraph in GRC) or when the `.grc` already exists |
| Export to file... | asks where to save, then `share_satellite.py export NAME... --out FILE.gtsat` for the selected satellites (several can be selected): one file with their entries, flowgraphs and custom TLEs, to carry to another station or computer |
| Import from file... | asks for a `.gtsat` file, then `share_satellite.py import FILE` in its own terminal (it asks before replacing anything). New satellites arrive **disabled**, with this station's own SDR settings; click Refresh, review, then Enable selected |
| Backup settings... | opens a window to set how often automatic backups run (Off / Weekly / Daily / Monthly), how many to keep, which folder they go in and an optional machine to copy each one to; **Save** applies it, **Back up now** makes one immediately, **Restore...** shows what the newest backup would change and asks before restoring (replaced files kept as .bak), **Open folder** shows them. Same as `backup_state.py` |
| Show schedule | `show_queue.py` |
| Clear pass warnings | after a yes/no confirmation, `status.py --clear` for the current station: marks the failed or IQ-missing passes of the last 24 hours as seen, so the dashboard and `status.py` stop reporting them (the pass log is untouched) |
| Plan: auto-approve | asks for hours ahead and an optional minimum elevation (blank = each satellite's own; a number keeps only passes that climb at least that high), then `plan_passes.py --hours N [--min-elev DEG]` |
| Plan: interactive... | same dialog, then `plan_passes.py --hours N [--min-elev DEG] --interactive` in its own terminal: asks y/n for every pass, then about each overlap |
| Pair overlapping... | `pair_passes.py` in its own terminal: pair two overlapping passes on different receivers and choose whose TLE steers the beam (see [Stations](docs/stations.md#recording-two-satellites-at-once)) |
| Toggle IQ for pass... | `toggle_pass_record_iq.py` in its own terminal - needs real stdin for its interactive pass selection, same reasoning as everywhere else that prompts |
| Show pass log | `show_pass_log.py` |
| Start relay.py / Start tcp_bridge.py (new window) | `relay.py --verbose` / `tcp_bridge.py --verbose`, each in its own terminal |
| Start run_passes.py (new window) | prompts for the status line update interval (default 5s), then `run_passes.py --verbose --status-interval N`, plus `--no-preposition` and `--record-iq no` if their checkboxes are unchecked, in its own terminal |

Next to it, **Rotor settings...** opens a window for how far and how often the rotor moves while tracking: an azimuth step and an
elevation step in degrees, and a minimum number of seconds between commands (0 = no limit). A command is sent only when the
satellite has drifted at least the step AND the minimum time has passed, so larger values mean fewer, bigger moves and less wear on the motors.
Save writes only the `rot_*` lines of the station's `satellites.yaml` (the same as `set_rotor.py`); it applies the next time
run_passes.py starts. The button is greyed out on a station with no rotor.

Two checkboxes sit next to the Start button. **Pre-position rotor for next
pass** (checked by default) moves the rotor toward wherever the next
approved pass will rise as soon as the current one ends, instead of
leaving it wherever the pass happened to finish. On a station with no rotor
(no `rot_host`/`rot_port` in its config) it's greyed out and says so, and
`--no-preposition` is never passed for it; the tick you chose for the beam
station is still there when you switch back. **Record IQ** (checked
by default) only actually affects satellites whose `.grc` is wired for
the toggle (detected automatically) - see
[Adding a satellite](docs/adding-satellites.md)
for what that requires; every other satellite is unaffected regardless
of this checkbox's state.

Every captured (non-terminal) Python subprocess call runs with `-u`
(unbuffered), inserted automatically by `run_cmd()`. Without it, a
script's stdout switches from line-buffered to fully block-buffered the
moment it's a pipe rather than a real terminal - `doctor.py` calling
`preflight.py` as its own nested subprocess is exactly the case that
broke without this: the outer script's buffered output could sit
unflushed while the inner one ran, producing output that never
completed at all rather than just appearing out of order.

## The "Gaps found" column

A handful of cheap checks run automatically, done directly in Python
with no subprocess call at all, so they update instantly on every
refresh:

- does `flowgraphs/<name>.grc` exist?
- does `flowgraphs/<name>.py` exist? (has it ever been `grcc`'d?)
- is the `.py` *older* than the `.grc`? (stale - needs a fresh `grcc`)
- does the satellite have exactly one of `producer_port`/`consumer_port`
  rather than both or neither? (a malformed relay config)

These are deliberately narrow and not a replacement for `preflight.py`'s
full check (which also validates `extra_outputs`, decoder file paths,
TLE coverage, and frequency agreement between the `.grc` and
`satellites.yaml`) - they exist purely to make the table itself useful
without needing to click anything first. Any satellite showing gaps here
is worth a "Run preflight.py" click for the complete picture.

## The output pane

**Clear**, **Copy**, and **Save to file...** sit above the pane itself.
Copy and Save capture whatever's currently shown; Clear empties it.
There's no running log across multiple commands - each action replaces
what was there before.

## Known limitations

- No confirmation dialog before Enable/Disable fires - it runs the
  moment you click (Delete and removing an `extra_outputs` entry both
  do confirm first)
- No live *output* for anything launched in a new window (relay, execution,
  interactive planning) - see above. (With stations, the station bar does
  show whether a station's `run_passes.py` is running, via its lock file -
  but not what it's doing.)
- The table's slug-guessing (turning a satellite's `script:` field back
  into its likely `.grc`/`.py` names) is a rough approximation of
  `add_satellite.py`'s real slugify logic, close enough for display but
  not authoritative

## Running it

```
cd groundtrack
python3 groundtrack_gui.py
```

In the classic single-folder layout, run it from the repo root, since it
reads `satellites.yaml` there. With `radios.yaml` it works from anywhere:
it changes into the active station's folder itself, and launches every
other script by absolute path.
