# groundtrack: Scripts Reference

[← back to README](../README.md)

## What each script does

**`setup_station.py`** - one-time/occasional wizard for ground-station-level
settings (lat/lon/alt, TLE source, `rig_port`). Leaves your satellite list
untouched. Add a new satellite to the fleet with:
```
python3 plan_passes.py --add-satellite
```
(only adds the config entry - you still need to create its `flowgraphs/<name>.grc`).

**`plan_passes.py`** - predicts every pass for every configured satellite
over a lookahead window (`--hours`, default 24) using Skyfield, and writes
them to `schedule.yaml` with an `approved:` flag per pass:
```
python3 plan_passes.py --hours 24                # list + approve all by default
python3 plan_passes.py --hours 48 --interactive   # y/n prompt per pass
python3 plan_passes.py --hours 24 --min-elev 30   # only passes that climb to at least 30 degrees
```
`--min-elev` raises the minimum for this run only, for every satellite; it never goes below a satellite's own `min_elev_deg`
and changes nothing in `satellites.yaml`. (GUI: the **Plan** dialogs ask for it; leave it blank for each satellite's own.)
Or hand-edit `schedule.yaml` afterward, setting `approved: false` on
anything you don't want recorded. Nothing is ever recorded on a pass that
isn't in this approved list.

Note: if two satellites' approved passes overlap, only one can actually
record (single SDR, no pre-emption) - unless they're on different receivers
(an Airspy on 70 cm and an RTL-SDR on 2 m, say) and you pair them, so both
record with one of them steering the beam: see `pair_passes.py` below.
`plan_passes.py` detects overlaps automatically after you approve/reject, comparing
every pair of passes: with `--interactive` it prompts you to actively choose which one to
keep (or both, or neither - and, for passes on different receivers, to record them
together with one of them steering the beam); without it, it prints a clear warning
listing every conflict rather than staying silent, and leaves the existing
first-started-wins behavior in place.

**`run_passes.py`** - the executor. Reads `schedule.yaml`, and for each
approved pass: waits for wall-clock AOS, launches that satellite's
flowgraph, feeds it Doppler-corrected frequency and (if configured) points
the rotor, and stops the flowgraph at the scheduled LOS (or earlier, if
live elevation drops below `min_elev_deg` first - a safety net for TLE
drift since planning). It reads the TLE file when it starts and again at each pass start if the file changed, so an
`update_tle.py` run while it is running is picked up; a satellite with no TLE at all is skipped with a clear message
(logged as `skipped`, reason `no TLE`).

**Starting a recording before AOS.** A scheduled AOS is when the satellite rises above that satellite's `min_elev_deg`. To start a satellite's
flowgraph, and so its IQ recording, a few minutes earlier, add `record_lead_min` to its entry in `satellites.yaml`:

```yaml
  - name: Oceansat 3
    min_elev_deg: 15.0
    record_lead_min: 3        # start 3 minutes before the scheduled AOS (0 to 30; leave it out for none)
```

You can set it in the GUI (Edit satellite, "Record before AOS (min, 0 = off)") or with `python3 edit_satellite.py "Oceansat 3" --record-lead 3`
(`--record-lead 0` removes it). To start when the satellite rises through a given elevation instead of a fixed number of minutes before, use `record_from_elev_deg`, for example
`record_from_elev_deg: 0` to start at the horizon, whatever that pass's geometry (the time from 0 to `min_elev_deg` differs from pass to pass).
It must be from 0 up to (not including) the satellite's `min_elev_deg`. If both are set, whichever starts earlier wins.

These apply to that satellite only. From the early start the Doppler-corrected frequency is sent as usual; the elevation safety net is held off until the
scheduled AOS (the satellite is below `min_elev_deg` on purpose); and the rotor starts to follow the satellite as soon as it is above the horizon (with
`record_lead_min` alone, before that, it stays where it was pre-positioned for the pass). If the radio is still busy with the previous pass the early
start waits until it is free (and then starts late, as before). `plan_passes.py` still plans on the scheduled times, so it does not know about the extra
minutes when it looks for overlaps. `preflight.py` / `doctor.py` check the values.
Run with `--verbose` to print every update:
```
python3 run_passes.py --verbose
python3 run_passes.py --verbose --rot-threshold-deg 5 --rot-min-interval 5   # this run only: rotor moves after 5 degrees, at most every 5 s
```
How far and how often the rotor moves is set per station with `set_rotor.py` (below) or the GUI's **Rotor
settings...**; the two flags override it for one run. Refuses to start a second instance against the same folder (a
`run_passes.lock` file, checked against the running PID - a stale lock
left over from a crash is detected and cleared automatically). Set
`notify: true` in `satellites.yaml` for desktop notifications via
`notify-send` (silently does nothing if `notify-send` isn't available,
e.g. on a headless box) - fires at AOS (once per pass, not again on a
retry) and LOS, and on every failed launch attempt: a flowgraph exiting
early (the message says which attempt of 3, and when it's giving up) or
an error caught during tracking - not just on success.

**`set_rotor.py`** - how far and how often the antenna rotor moves while tracking, so it is not worked harder than needed:
```
python3 set_rotor.py --show                          # what is in effect
python3 set_rotor.py --step-deg 5 --min-interval 5   # move only after 5 degrees of drift AND at most every 5 seconds
python3 set_rotor.py --az-deg 8 --el-deg 4           # different steps per axis
python3 set_rotor.py --min-interval 0                # no time limit (the default)
python3 set_rotor.py --park 5 15                     # leave the antenna at azimuth 5, elevation 15 when no pass is due soon
python3 set_rotor.py --no-park                       # stop parking
```
Writes `rot_threshold_deg` / `rot_threshold_az_deg` / `rot_threshold_el_deg` / `rot_min_interval_s` / `rot_park_az` / `rot_park_el` at the top of the
station's `satellites.yaml` and changes nothing else in the file. Steps are above 0 and at most 45 degrees. Takes effect when
`run_passes.py` next starts. Explained in [Tracking control](tracking-control.md).

**`relay.py`** - persistent process, independent of any pass, that lets
your downstream KISS decoder hold one stable connection across every
AOS/LOS cycle instead of reconnecting every pass. Enables TCP keepalive
(`SO_KEEPALIVE`) on every consumer connection so a genuinely dead link
gets detected and cleaned up rather than left as a zombie. See "The
relay" below.

**`doctor.py`** - one command to check the environment (right folder,
stray processes, occupied ports) plus everything `preflight.py` checks.
See "doctor.py" above.

**`preflight.py`** - static config checks (freq/port/decoder-file
correctness) and an optional `--live` mode that briefly launches each
flowgraph for real. See "Preflight checks" above.

**`test_downstream.py`** - pushes frames through `relay.py` to your
connected decoder(s) for every satellite, automatically using real
captured frames if any exist yet or synthetic ones if not. See "Sending
test frames" above.

**`show_queue.py`** - reads `schedule.yaml` and prints the approved pass
queue (satellite, AOS, LOS, duration, max elevation), independent of
whether `run_passes.py` is running. See "Checking the pass queue" above. When any pass is
paired it adds a TOGETHER column: who steers the beam and who rides along.

**`set_doppler_ports.py`** - point every flowgraph's Doppler poller at the right rigctld port,
decided by which SDR the flowgraph opens, so two receivers on one antenna can't get mixed up:
```
python3 set_doppler_ports.py --radio BEAM --sdr airspy=4531 --sdr rtlsdr=4532 --dry-run
python3 set_doppler_ports.py --radio BEAM --sdr airspy=4531 --sdr rtlsdr=4532 --station-port 4531
```
Each `--sdr NAME=PORT` is a rule: a flowgraph whose SDR args contain NAME gets that port. One that
matches no rule, or several, or has no SDR or poller, is reported and left alone. `--station-port`
also sets the station's own `rig_port:` in `satellites.yaml`. It changes one line per `.grc` (the
poller's `rig_port`), rebuilds each changed flowgraph that already has a compiled script - the port is
baked into it (but never one whose flowgraph id belongs to a different file, such as a template that's a copy of a real
flowgraph - that would overwrite its compiled script) - refuses while that station's `run_passes.py` is running, checks every edit before
writing, and tells you which tracked files are safe to commit as they are and which already had
uncommitted edits of yours.

**`pair_passes.py`** - record two satellites at once. Lists the overlapping approved passes
that are on different receivers, and lets you pair them and say whose TLE steers the beam
(see [Stations](stations.md#recording-two-satellites-at-once)):
```
python3 pair_passes.py                           # list, then choose
python3 pair_passes.py --list
python3 pair_passes.py --pair 2 --leader 1       # the first satellite listed steers
python3 pair_passes.py --pair 2 --leader HADES-L # ... or name the one that does
python3 pair_passes.py --unpair 2                # or: --unpair all
```
It refuses pairings that can't work (the same receiver, an unapproved pass, a pass that's
already in another pair) and says why. `lanes.py` holds the rules - which receiver a satellite
is on, who may run alongside whom, who steers - shared by this, the planner, `run_passes.py` and
preflight so they can't disagree.

**`toggle_satellite.py`** - enable or disable a satellite without
deleting its config:
```
python3 toggle_satellite.py --list
python3 toggle_satellite.py --disable GEOSCAN-1
python3 toggle_satellite.py --enable SCIONX
```
A disabled satellite is skipped everywhere - `relay.py` won't bind its
ports, `run_passes.py`/`plan_passes.py` won't schedule or execute passes
for it, `preflight.py` reports it as skipped rather than checking it.
Its full entry stays in `satellites.yaml` untouched, so re-enabling it
later needs no reconfiguration at all. See "Adding a satellite" below.

**`update_tle.py`** - refreshes the TLE file, one bulk fetch from SatNOGS
covering every configured satellite (including "temporary ID" satellites
too new for Celestrak/Space-Track's official catalog yet), with
Celestrak consulted per-satellite only as a fallback for whatever
SatNOGS didn't have:
```
python3 update_tle.py
python3 update_tle.py --check-only    # report coverage/age, don't download
python3 update_tle.py --extra-tle ~/Downloads/celestrak-active.json  # name search in a Celestrak list you downloaded
```
When the shared Celestrak list (`~/satelements/`, read only, never downloaded for this) holds a satellite with a **newer epoch**
than SatNOGS's set, that set is used instead, so groundtrack and lorascan, which keeps the newest epoch per object, work from the same elements.
The run prints which satellites that applied to; an equal epoch (within 2 minutes) or an older one leaves SatNOGS's set alone, and a shared
file older than 72 hours is not looked at. `python3 check_alignment.py` checks that the two programs still share elements the same way.
**How rarely Celestrak is asked.** Celestrak blocks addresses that ask too often, so a run keeps its own requests to a minimum. The Active list comes through
the shared folder (at most one download per 2 h 5 min between groundtrack and lorascan). A satellite SatNOGS lacks is looked up in that shared list first;
when a list younger than 24 hours does not hold it, Celestrak has no active set for it and **nothing is asked**. Otherwise one request per satellite at most
every 12 hours (remembered in `tle/.celestrak_single.json`, written before the request so a hang still counts), at most two per run, one request each, and a
**disabled** satellite is never asked for.
Every request identifies itself with `User-Agent: groundtrack/0.1
(+https://github.com/N6RFM/groundtrack)` (the `USER_AGENT` constant in the
script) - SatNOGS blocks Python's default urllib agent.
Nothing to specify per-satellite - every satellite in `satellites.yaml`
is covered automatically (SatNOGS, then Celestrak, then a by-name search for temporary-ID satellites), so there's no flag to remember
to pass when a new one gets added. With `radios.yaml` (multi-station mode -
see `station.py` below) it covers every station's satellites in one run and
ignores `--radio`: the stations share one TLE file, and this rebuilds that
whole file from whichever satellites it's given (a satellite that can't be refreshed keeps its previous TLE for up to 14 days), so reading just one
station's list would drop the others' TLEs.

For a satellite too new for either source to have picked up at all (not
even a "temporary ID" entry yet), set `custom_tle_file` in
`satellites.yaml` to a file you maintain by hand - this script only ever
reads it (to avoid double-reporting a satellite as missing that it
already is), never writes to it. `--check-only` and the main fetch both
check it: a satellite covered there is never reported `MISSING`, and
during a real fetch, one not found in SatNOGS or Celestrak but present in
`custom_tle_file` is reported separately rather than failing the run.

**`custom_tle_file` always wins.** `plan_passes.py` and `run_passes.py` (which
actually use the TLE data, not this script) use the custom file's entry for any
NORAD listed there - whatever its epoch, and whatever name line it carries.
Only the catalog number on the TLE lines counts, and it must equal the
satellite's `norad` in its station's `satellites.yaml`; the name is never
compared. (This replaced an earlier "newest epoch wins" rule, which only let
your entry win until the catalog published something newer.) Because an
override never ages out on its own, every use prints a NOTE with the entry's
age, says so when the catalog has newer data, and warns once the entry is more
than 14 days old; `preflight.py` shows the same per satellite, as a `[warn]`.
When you'd rather follow the catalog again, delete the entry from your custom
file. The rule itself lives in `tle_util.py`, shared by `plan_passes.py`,
`run_passes.py` and `preflight.py` so they can't disagree.
Validates the download before overwriting the real file, and reports
exactly which configured satellites are missing afterward rather than
failing silently later inside `plan_passes.py`.

**`vet_grc.py`** - vets a `.grc` for the specific bugs this project has
actually hit, all stemming from hand-editing in GRC (especially
copy/paste, which GRC handles by silently appending `_0`, `_0_0`, etc.
to avoid a name collision, without warning you it happened):
```
python3 vet_grc.py                          # every flowgraphs/*.grc
python3 vet_grc.py flowgraphs/asrtussdv.grc  # one specific file
python3 vet_grc.py --fix flowgraphs/asrtussdv.grc
```
Checks for: a block type that should only ever appear once existing
twice; a block carrying GRC's double-suffix copy/paste signature even
when only one instance survives; `gpredict_doppler` present anywhere
(always wrong for this toolkit, see below); `rig_freq_poller` missing
when live Doppler tracking is expected; `osmosdr_source` re-tuning real
hardware instead of holding a fixed frequency; `options.id` not matching
the filename; a leftover Qt waterfall. `--fix` only ever applies to the
first two - pure renames, nothing structural - and always shows a diff
before writing plus keeps a `.bak` of the original; everything else
still means opening GRC. See [Adding a satellite](adding-satellites.md) for why this stays this narrowly scoped.

**`tcp_bridge.py`** - `relay.py`'s mirror-image, for a satellite whose
flowgraph runs its own `TCP_SERVER` instead of connecting out as a
client (see [The tcp_bridge](relay-and-bridging.md) for the full picture):
```
python3 tcp_bridge.py --verbose
```
Same ownership rules as `relay.py` - standalone, never auto-started,
start once and leave running for a session. Skips disabled satellites.
Multiple satellites sharing one downstream app can share one
`bridge_port`; each still gets its own independent, self-retrying
upstream connection.

## doctor.py - one command to check the environment

Run this first, any time something feels off, or as a habit before a
session:
```
python3 doctor.py
```
It checks, in order: which folder you're actually running from (and flags
if it's inside Trash - a real issue we hit once), whether duplicate copies
of this project folder exist elsewhere on disk (a folder holding the scripts and at
least one `satellites.yaml`, in either layout), which fleet-related
processes are currently running and from where, which of the fleet's
ports are free vs. already occupied (and by what; read from your configuration -
every station's rigctld/rotctld port and each enabled satellite's relay/bridge
ports - with a station's own running `run_passes.py` recognized as expected), whether any compiled
flowgraph files have landed at the repo root instead of `flowgraphs/` -
`grcc` always writes its output to the current directory, ignoring the
`.grc`'s own folder, for both the main flowgraph and a separate companion
file per embedded Python block - and a live snapshot of what's actually
installed (Python, OS, GNU Radio, gr-satellites, pyyaml, skyfield,
Hamlib) - see [Environment](environment.md) for what's actually confirmed
working, since none of these are checked against a required minimum
here. It then runs `preflight.py`'s full config checks automatically -
so `doctor.py` is a strict superset of `preflight.py`; you can run
either, but `doctor.py` catches a wider class of problems (like an
orphaned process from a since-deleted folder silently holding a port,
which `preflight.py` alone has no way to see).

The stray-compile check specifically isn't something you need to remember
to ask for, though: `preflight.py` runs it automatically, always
fixing (not just reporting) anything it finds, before its own other
checks - a stray left by a manual `grcc` run outside any tool here gets
caught the next time *anything* runs `preflight.py`, not only via
`doctor.py --fix`. `new_record_only_satellite.py` and the GUI's
"Regenerate .grc" do the same immediately after their own
`grcc` calls, as a safety net: both pass `-o`, which should keep everything
in `flowgraphs/`, but if any generated file (an embedded block's module, say)
lands in the current directory anyway it's moved to where the flowgraph imports
it from - never deleted. `preflight.py` also checks, for every enabled
satellite, that the embedded-block modules its compiled script imports
(`rig_freq_poller`'s, for instance) sit next to it: a compiled flowgraph needs
them at launch, and a missing one otherwise only shows up as a
`ModuleNotFoundError` mid-pass.

```
python3 doctor.py --fix
```
Actually moves the stray compiled files it finds into place - the main
flowgraph `.py` and each embedded block's module (a compiled flowgraph
imports these at launch, so one is required beside it, never disposable) -
dropping a stray only when `flowgraphs/` already has an equal-or-newer copy of
that same file. Safe regardless: nothing else in
this toolkit ever reads these files from the repo root, so cleaning them
up can't break anything that was working. `--fix` is stripped out before
anything else is passed through to `preflight.py`, so it won't cause an
"unrecognized arguments" error there.

Anything else after `doctor.py` on the command line is passed straight
through to `preflight.py`, so `python3 doctor.py --live` works too.

For a quick glance instead of the full report - TLE age, whether
rigctld/rotctld/relay.py are up, and time until the next approved pass:
```
python3 doctor.py --status
```

## edit_satellite.py

Updates fields on an already-configured satellite - see
[Adding a satellite](adding-satellites.md) for the
full picture, including `extra_outputs` and `record_iq_toggle`. It changes
`satellites.yaml`, and only the specific fields you actually pass. The one
exception is the frequency, which also lives in the satellite's `.grc`
(see below):
```
python3 edit_satellite.py GEOSCAN-1 --freq 435970000
python3 edit_satellite.py GEOSCAN-1 --sync-grc        # make the .grc's freq / nfreq equal freq_hz now
python3 edit_satellite.py GEOSCAN-1 --enabled
python3 edit_satellite.py GEOSCAN-1 --priority 5      # wins overlaps with lower-priority satellites on the same receiver
python3 edit_satellite.py ASRTU-1_SSDV --record-iq-toggle
```
**The frequency follows into the flowgraph.** `satellites.yaml` `freq_hz` is what `run_passes` uses for the Doppler correction; the flowgraph tunes
to the `freq` and `nfreq` variables inside its `.grc`. GRC's Generate and the GUI's Regenerate .grc only recompile what the `.grc` already holds, so they never
carried a changed frequency across. `--freq` (and the GUI's Edit satellite) now also sets `freq` and `nfreq` in the `.grc` to the same number and recompiles
it with `grcc`; `--no-grc` skips that. `--sync-grc` does it without changing the yaml, to repair a flowgraph that has drifted, which is what the Flowgraphs > Sync .grc frequency menu item in the GUI does for the selected satellite, and what the doctor check
"freq in .grc matches satellites.yaml freq_hz" reports (its message names the command). Only a plain number is changed, by editing that one line of the
file; a variable that is an expression such as `nfreq + 5000`, or a layout it doesn't recognise, is left alone and reported so you can set it in GRC. If `grcc`
isn't installed on that computer the `.grc` is still updated and the message says to recompile (Regenerate .grc in the GUI). The code is `grc_freq.py`.

**The queue follows the edit.** Changing a satellite's NORAD, its minimum elevation, or enabling or disabling it
also updates `schedule.yaml` for you: passes that no longer apply are removed and the new ones are planned (over
the stretch of time the queue already covers, at least 24 hours), approved as usual. Every other pass, its approval
and any pairing stay exactly as they were. `toggle_satellite.py` and `delete_satellite.py` do the same. You never
need to run `plan_passes.py` just to repair the queue after an edit; it is only for planning a fresh window. A
change that does not affect passes (frequency, ports, extra outputs) leaves the schedule alone. If there is no
`schedule.yaml` yet, nothing is written. If the new satellite has no TLE, the message says to run
`update_tle.py` first. The logic lives in `schedule_sync.py`.

`--record-iq-toggle` is the one flag that also *reads* the satellite's
`.grc` (never writes it): it checks that the `.grc` is genuinely wired for
the toggle - an Advanced File Sink whose Record On Start uses `record_iq`,
and an enabled `record_iq` Parameter block - and refuses, changing nothing,
if it isn't. Declaring the capability without the wiring isn't harmless: the
flag gets passed to a flowgraph that doesn't accept it, and every launch of
that satellite dies immediately. The checks match `preflight.py`'s, so the
two can't disagree. If it refuses because the `.grc` isn't wired, the next
tool is `wire_record_iq.py`, below.

## wire_record_iq.py

Wires a satellite's `.grc` for the per-run IQ recording toggle in one step -
the GRC work that has to exist before `record_iq_toggle` means anything. That
work is two things: a `record_iq` Parameter block (what makes the compiled
script accept a `--record-iq` option at all) and the Advanced File Sink's
Record On Start set to `bool(record_iq)` instead of a fixed `True`/`False`.
Accepts several names at once:
```
python3 wire_record_iq.py BY70-4 JAMX-01
python3 wire_record_iq.py BY70-4 --dry-run
python3 wire_record_iq.py BY70-4 --yes
./regen_all.sh
python3 edit_satellite.py BY70-4 --record-iq-toggle
```
Nothing changes about a satellite's behavior until something passes
`--record-iq`: the new parameter's default is taken from what Record On Start
was (`True` gives 1, `False` gives 0), so a flowgraph that always recorded
still always records. One of three narrow tools that write to a `.grc` (see
[Adding a satellite](adding-satellites.md)), and the most careful: it edits the
file as raw text - one line changed, one block inserted, nothing reformatted;
shows a diff and asks before writing (`--yes` skips the question, `--dry-run`
only shows the diff); keeps a `.bak` next to the file (never overwriting an
earlier one); re-checks its own result and restores the original if the check
fails; and does nothing if the flowgraph is already wired. It refuses, changing
nothing, when a human has to decide something: Record On Start is some other
expression than a plain `True`/`False`, a block named `record_iq` exists but
isn't a Parameter block or is disabled, there's no Advanced File Sink, or the
file isn't laid out the way GRC writes it. It does not recompile and does not
touch `satellites.yaml`. Its own output ends with the exact commands to run
next. If the flowgraph is open in GRC, close it without saving first and
reopen it afterwards - GRC doesn't notice a file changing on disk, and
saving from the stale window would silently undo the change (see "Known
caveats" in [Troubleshooting](troubleshooting.md)).

## suggest_extra_outputs.py

Scans a satellite's real `.grc` for `network_socket_pdu` blocks not yet
claimed by an `extra_outputs` entry, and drives `edit_satellite.py` to
add them - using the block's actual name and port read straight from
the file, never hand-typed. Correctly excludes the satellite's primary
relay connection (`producer_port`), if it has one, since that's not an
"extra" output. `zeromq_pub_msg_sink` blocks are never suggested here -
see [Adding a satellite](adding-satellites.md) for why they don't need
tracking in `satellites.yaml` at all. The only things this ever asks
for are a name and, for `tcp_bridge`, a `bridge_port` - the two things
that genuinely can't be read from the `.grc` itself:
```
python3 suggest_extra_outputs.py ASRTU-1_HYBRID
python3 suggest_extra_outputs.py ASRTU-1_HYBRID --dry-run   # print the
    # edit_satellite.py commands it would run, without running them
```
Run this after building or editing a `.grc` with a new network-facing
block, before hand-writing any `edit_satellite.py --extra-output-*`
command - every `extra_outputs` bug found in one real session (a typo'd
address, a block name that didn't match, two entries sharing one name,
a port that didn't match the `.grc`) came from transcribing these
values by hand, which this tool exists specifically to eliminate.

## new_record_only_satellite.py

Generates a record-only satellite's `.grc` from a template, adds it to
`satellites.yaml` (`add_satellite.py --record-only`), and compiles it -
one command instead of building the `.grc` by hand, running
`add_satellite.py`, and running `grcc` separately. Worth it specifically
when a batch of satellites' `.grc` files would be identical except for
name, frequency, and NORAD (not present in the `.grc` at all - it's a
`satellites.yaml`-only, TLE-lookup concept):
```
cp flowgraphs/scionx.grc flowgraphs/_record_only_template.grc   # once
python3 new_record_only_satellite.py --name NEWSAT-7 --norad 12345 --freq 437500000
python3 new_record_only_satellite.py --name NEWSAT-7 --norad 12345 --freq 437500000 --dry-run
```
**This computer's own radio.** Device strings (`driver=airspy,soapy=0,serial=...`) differ per computer, but
the committed templates carry whichever computer wrote them. Tell the toolkit once, in a file git never
sees, instead of editing templates:
```
python3 set_sdr.py --from flowgraphs/jamx01.grc       # learn it from a flowgraph that works here
python3 set_sdr.py --set rtlsdr "driver=rtlsdr,serial=00000002"
python3 set_sdr.py --show                             # what is set, and what every flowgraph opens
```
This writes `sdr.local.yaml` in the station folder (gitignored), one device string per SDR driver.
`new_record_only_satellite.py` then writes it into every new flowgraph whatever the template says, and
`preflight.py` warns when a flowgraph opens a different device for the same driver.

**It finishes the job without hand repairs.** After compiling it fetches TLEs (`update_tle.py`) and,
if the satellite now has one, **enables it** - "added" means ready. Specifically:

- **Recording is always switched on in the result.** If the template's Record On Start was reset to `False`
  (GRC does that when saved with a stale block cache), the new flowgraph is built with `bool(record_iq)`
  (or plain `True` for a template without the switch) and the tool says so; the template itself is
  never edited.
- **Safe to re-run.** If the satellite's `satellites.yaml` entry already exists (same name, NORAD and
  frequency) and only its flowgraph is missing, the flowgraph is rebuilt and **no second entry is added**.
  Same name with a different NORAD or frequency is refused, pointing at `edit_satellite.py`;
  `add_satellite.py` also refuses a duplicate name outright.
- **No TLE yet** (not in SatNOGS or Celestrak, as with a brand-new object): the satellite is added and
  compiled but left disabled, with the exact commands for when a TLE appears.
- `--no-enable` leaves it disabled either way; `--no-tle-refresh` skips the TLE fetch and check (offline).

Uses `flowgraphs/_record_only_template.grc` if it exists, else
`flowgraphs/scionx.grc` directly (with a suggestion to save a dedicated
copy - editing `scionx.grc` later for its own reasons would otherwise
silently change what every future satellite is built from). Six fields
change: the flowgraph's internal id/title, the recording filename prefix,
the waterfall's display name, and the frequency (written once, read by
both `freq` and `nfreq`, which must match in the template - the normal
state for one sitting at its own downlink frequency - or the tool refuses
rather than guess which should change). The frequency can be written the
way GRC writes it either way - `437.500e6`, or a quoted integer such as
`'400500000'` - and the new one is written back in the same form. A template
with no waterfall display (a flowgraph saved from a decode setup, say) simply has
no display name to change; one whose waterfall block has a different name is found
by its type.

**More than one template.** A station can hold several - `_record_only_template.grc`
(the default) plus `_record_only_template_<anything>.grc`, say `_record_only_template_2m.grc`
for a second SDR on another band. With no `--template`, the tool picks the one whose own
frequency is nearest to `--freq`, says which and what the others were, and refuses a
frequency exactly between two rather than guess. A template that can't be read as one is
skipped. `--template PATH` always wins, and the GUI's Add dialog does the same thing in its
template picker.

`--list-templates` shows what you have, changing nothing - each template's own
frequency and band, the SDR it opens, its sample rate, any that can't be used and why -
and warns about two on the same band (frequency can't tell those apart, so the nearer one
wins). Add `--freq HZ` to see which one that frequency would pick:
```
python3 new_record_only_satellite.py --radio BEAM --list-templates
python3 new_record_only_satellite.py --radio BEAM --list-templates --freq 145900000
``` Nothing else - every block,
connection, and other parameter is copied from the template exactly as
`vet_grc.py --fix` and `wire_record_iq.py` already do, `--yes`/`--dry-run`
work the same way, and it never overwrites an existing satellite's `.grc`.

This is a narrower, more deliberate version of the auto-generation
`add_satellite.py` used to do and stopped doing - see "Why nothing here
touches `.grc` files" in [Adding a satellite](adding-satellites.md) for
that history, and for why a record-only flowgraph's much simpler, fixed
shape (no decoder, no relay block, no `kiss_encode_pdu`) means the
specific bugs that happened there don't apply here. `--record-iq-toggle`
passes through to `add_satellite.py`; if the template isn't itself wired
for the toggle, the tool says so and names `wire_record_iq.py` as the
next step.

## plan_passes.py

Computes upcoming passes for every enabled satellite from their TLEs,
shows them for review, and writes the approved ones to `schedule.yaml` -
the step between having satellites configured and `run_passes.py` having
anything to actually execute:
```
python3 plan_passes.py
python3 plan_passes.py --hours 48
python3 plan_passes.py --interactive   # prompt y/n per pass instead of approving all
python3 plan_passes.py --ask-overlaps  # approve every pass; ask only where two passes overlap and priority hasn't decided
python3 plan_passes.py --add-satellite # interactively append a new satellite, then exit
```
Each pass's listing includes its peak angular rate (`peak deg/s`) - the
fastest the rotor would need to track during that specific pass, sampled
every 2 seconds from AOS to LOS. If `rot_max_deg_per_sec` is set in
`satellites.yaml` (see [Tracking Control](tracking-control.md) for how to
measure it), any pass whose peak rate would exceed it is flagged
`!! EXCEEDS rotor max` right in the listing, before you approve it - real,
physical hardware limits surfaced as advance information instead of
something noticed mid-pass. A flagged pass isn't blocked; it's still your
call whether to approve it.

**Local time.** Times in `schedule.yaml` and in the listings are UTC (they are the same on every computer). The plan listing, `show_queue.py` and `run_passes.py`'s "Next pass" line also show the AOS on this computer's own clock, for example `Thu 22:16`, so there is nothing to convert when comparing with GPredict or a clock. `status.py` already did.

**Pass details.** Each pass also records where it goes in the sky, as informational fields in `schedule.yaml`:
`aos_az` (where it rises), `max_az` (the compass direction at its highest point, closest approach), `los_az` (where
it sets) and `direction` - `ascending` when the satellite is heading north over you, `descending` when heading south.
The planner prints them in a last column, e.g. `ASC  SE 135 > E 82 > NE 40` (rises south-east at 135 degrees, peaks in the
east, sets north-east, heading north), `show_queue.py` shows the same column, and `run_passes.py`'s "Next pass" line
ends with it. They never affect what is recorded. A schedule planned before this existed simply has no column until
you plan again.

**Overlaps and priority.** Two approved passes that overlap on the same receiver can't both record (no pre-emption). Give the one you care about more a higher `priority:` (default 0) and `plan_passes.py` keeps it and skips the other without asking:
```
python3 edit_satellite.py JAMX01 --priority 5
```
**Changing priorities.** Priority is per satellite, and the higher number wins any overlap on the same receiver. Any whole numbers work, so you can rank several (`--priority 9` over `--priority 5` over the default 0), and `--priority 0` removes it. Changing one re-decides the overlaps already in the queue straight away (it says which passes are now skipped and which are recorded again); nothing is recomputed and unrelated passes are untouched. Passes you have paired are left alone. Priority is the same for every pass of a satellite; to prefer a different one for just one pass, set that pass's `approved: false` in `schedule.yaml` by hand, or use `plan_passes.py --interactive`, which asks about every overlap that priority has not settled.

**To be asked each time instead:** leave every satellite at the default priority 0 (`--priority 0` removes one) and plan with `python3 plan_passes.py --ask-overlaps` (the GUI's "Plan passes (ask about overlaps)" button). Every pass is approved, and you are asked only about each overlap on the same receiver, with no per-pass questions. The automatic updates after editing, enabling or disabling a satellite cannot ask, so an overlap they find at equal priority stays recorded as both with a warning; run the ask-about-overlaps plan to settle it.

Equal priorities behave as before (a warning, or the `--interactive` question). Overlaps between different receivers are never settled by priority - both can be recorded.

## run_passes.py

The actual execution engine - waits for each approved pass in
`schedule.yaml`, launches that satellite's flowgraph at AOS, retunes for
Doppler via `rigctld`, steers the rotor via `rotctld`, and stops the
flowgraph at LOS. Runs indefinitely; Ctrl-C to stop.

It starts one `rigctld` for the station's `rig_port` and one more for each other Doppler port
that an approved satellite's flowgraph polls (a second receiver on the same antenna), and
feeds each pass's Doppler to its own. Passes you've paired with `pair_passes.py` run together,
the leader's TLE steering the rotor; every other overlap behaves as it always has. With one
receiver and no pairings its output is exactly what it was.
```
python3 run_passes.py --verbose
python3 run_passes.py --verbose --status-interval 10
python3 run_passes.py --no-preposition
python3 run_passes.py --record-iq no
```
`--verbose` prints a live el/az/freq/Doppler line while a pass is
active - `--status-interval` (default `5`) controls how often that line
actually redraws; Doppler correction itself still recomputes every
second regardless, but the rotor only gets a new command when the
satellite has actually drifted enough to warrant one (lead-ahead
targeting - see [Tracking Control](tracking-control.md) - not a fixed cadence).
Only the printed line is throttled by this flag, since a
real terminal session copied to a log file can otherwise look like a
flood of scrolling lines even though only one line was ever changing in
place. By default, when a pass ends (however it ends - normal LOS, an
elevation safety-net, or the flowgraph crashing early), the rotor is
pre-positioned toward wherever the *next* approved pass will actually
rise, rather than left wherever the finished pass happened to end -
`--no-preposition` disables this. `--record-iq {yes,no}` (default
`yes`) is the session-wide default, affecting only satellites whose `.grc` is wired for
the toggle (detected automatically; an explicit `record_iq_toggle: true`/`false`
in `satellites.yaml` overrides) - see
[Adding a satellite](adding-satellites.md)
for what that requires. Every other satellite launches exactly as
before, regardless of this flag. A pass can override this session
default individually - see `toggle_pass_record_iq.py` below - which
takes priority over `--record-iq` for that one pass only. Before the run
starts, `run_passes.py` asks each toggle-capable satellite that has a queued pass
whether its compiled script actually accepts
`--record-iq` (via the script's own `--help`, which exits before touching any
hardware); if not, it prints a warning and launches that satellite without
the flag rather than crashing it every pass. A flowgraph that exits early at
launch is retried at most 3 times, 15 seconds apart, and then given up on for
that pass - the rotor is only pre-positioned toward the next pass once it has
stopped trying. A pass that ends normally (including by the elevation safety
net, which can fire before the scheduled LOS) is never relaunched. Every real
pass's actual outcome (started/completed/crashed/error, and which
`record_iq` value was actually used) is appended to `pass_log.jsonl` -
see `show_pass_log.py` below. `notify: true` in `satellites.yaml` also
triggers a desktop notification on each failed launch attempt, not just
on AOS/LOS.

**Checks around every pass.** When it starts, `run_passes.py` looks over everything queued ("Pre-pass check ...")
and checks each pass again just before launching it (`passcheck.py`): the compiled flowgraph exists, its Record On
Start isn't frozen to `False` (the stale-GRC-cache trap), the IQ folder is writable, there is enough disk for the
whole pass, and the TLE isn't older than 14 days. Anything wrong prints as `PRE-PASS WARNING` (and raises a
desktop notification if `notify: true`) and the pass still launches, because the decoder side can work when
recording can't; only a missing flowgraph file skips a pass. `--strict-precheck` skips a pass on any warning.
When a pass ends it checks the result: did an IQ file appear in the sink's folder (whatever its name), and is
it a sensible size for how long the pass ran? One line prints - `IQ check: OK`, `SHORT`, `MISSING`, or `SKIPPED`
when recording was off - and an `iq_check` record goes to `pass_log.jsonl`. `show_pass_log.py` shows it in an
"IQ file" column and `--failures-only` lists MISSING/SHORT passes too.

**Timestamps in the console.** When a pass starts, `run_passes.py` prints a banner line with the exact time on this computer's clock and in UTC, then the satellite, its peak elevation, its LOS and its track, for example:
```
=== 2026-10-24 23:44:58 EDT (03:44:58Z)  OSSIE-D pass starting - max el 48.6 deg, LOS 2026-10-25T03:50:46Z, ASC  S 182 > W 261 > NNW 340 ===
```
and the LOS line carries its time too (`LOS (scheduled) at 2026-10-24 23:50:46 EDT (03:50:46Z)`), so a decoder's log or a recording can be lined up with the console afterwards.

## toggle_pass_record_iq.py

Toggles IQ recording on or off for specific upcoming passes in the
queue - a per-pass-instance override, independent of which satellite it
is, distinct from both the per-satellite capability (read from the
`.grc`) and `run_passes.py`'s own `--record-iq` (the session-wide
default). Takes priority over the session default for that one pass
only, when set - unset, that pass just falls back to whatever
`--record-iq` says:
```
python3 toggle_pass_record_iq.py
```
Interactive: lists every upcoming approved pass with its current
override state and whether the satellite is even capable of being
toggled at all, then prompts for which pass number(s) to change and
whether to turn recording on, off, or clear back to no override. Skips
(with a clear explanation) any selected pass whose satellite isn't
toggle-capable, since a per-pass override would have no
effect there. Only ever writes to `schedule.yaml`, never `satellites.yaml`
or any `.grc`. `show_queue.py`'s own listing shows each pass's current
`record_iq` state (`ON`/`OFF`/`(default)`/`n/a`) for a quick look without
needing to run this interactively.

## show_pass_log.py

Human-readable summary of `pass_log.jsonl` - `run_passes.py`'s
persistent, append-only record of what actually happened during each
real pass, as opposed to `schedule.yaml`'s record of what was predicted
or approved. One JSON object per line: a `started` record for each
launch attempt (with its `attempt` number and the `record_iq` value
actually used), then how that attempt ended - `crashed` (exit code,
`attempt`, and `will_retry`), `error`, or, for a pass that ran to its end,
`completed` (with why: the scheduled LOS, or the elevation safety net). A pass also gets an `iq_check` record (OK, SHORT, MISSING, SKIPPED), a `precheck` record when the pre-pass check found something, and a `skipped` record if it was never launched.
This tool correlates them by satellite and AOS time into one row per real
pass, showing how it finally ended:
```
python3 show_pass_log.py
python3 show_pass_log.py --last 20
python3 show_pass_log.py --failures-only
```
A pass that needed more than one launch attempt shows the count (e.g.
`3 launch attempts`). A pass with a `started` record but no matching
outcome is called out explicitly rather than silently dropped - it usually
means `run_passes.py` itself was killed mid-pass, not just the flowgraph
crashing (which would have logged its own `crashed` outcome).
`pass_log.jsonl` is local run data and is gitignored.

## test_rotor_throttle.py

**Historical, superseded - kept for reference, not for verifying current
behavior.** This was the standalone test for the very first rotor
throttle design (`min_move_deg`/`min_interval_s` on `Rotctld.point()`
directly), before that design was replaced entirely by the lead-ahead
targeting `test_rotor_leadahead.py` (below) actually tests. It has its
own *copy* of the old `Rotctld` class, not an import from
`run_passes.py`, so running it today exercises code that no longer
matches what's actually deployed at all - `Rotctld.point()` in the real
`run_passes.py` no longer has `min_move_deg`/`min_interval_s` parameters
to test. Use `test_rotor_leadahead.py` for anything about actual, current
rotor behavior; this one only remains useful if you want to see how the
design's very first iteration behaved.

## test_rotor_leadahead.py

Standalone verification for the lead-ahead rotor logic - imports
`Rotctld`, `find_lead_ahead_target`, and `maybe_update_rotor` directly
from `run_passes.py` by file path (not a reimplementation), so it tests
the actual deployed code. Drives your real, already-running `rotctld`
with synthetic, constant-velocity motion (not a real TLE), so expected
behavior can be worked out by hand rather than depending on whatever a
real satellite happens to be doing right now:
```
python3 test_rotor_leadahead.py
python3 test_rotor_leadahead.py --host 127.0.0.1 --port 4533
```
This will physically move the antenna, same as a real pass. Runs a fast
slew and a slow slew, each printing every actual `SENT` command (with
whether it was a genuine lead-ahead target ahead of the current
position) plus an independent `rotctld` position query every 10
seconds - useful for watching the rotor's own physical digital display
against what the script separately reads back, to build real confidence
the two agree. No pass, schedule, or TLE needed - useful any time, not
just while waiting for a real satellite.

## measure_rotor_speed.py

Empirically measures your rotor's actual max slew rate - a clean,
isolated point-to-point timed move (no lead-ahead/threshold tracking
logic involved at all), the real basis `rot_max_deg_per_sec` should come
from rather than a guess or a spec sheet number. See [Tracking
Control](tracking-control.md) for the full rationale, including a real,
hard-learned lesson about why the `--tolerance` setting matters more than
it might seem:
```
python3 measure_rotor_speed.py
python3 measure_rotor_speed.py --tolerance 2.0
python3 measure_rotor_speed.py --distances 20 60 120
```
Tests several move distances and suggests a `rot_max_deg_per_sec` value
with a safety margin already applied, based on the *slowest* measured
rate - a real pass involves sustained tracking much more like a long
test move than a short burst, so the slowest result is the more
representative, trustworthy basis for the suggestion. This WILL
physically move the antenna.

## check_alignment.py

Read-only. Compares this repository with a lorascan folder (default `~/lorascan`, or `--lorascan DIR`) to see that the two still share orbital
elements the same way: `shared_elements.py` byte for byte, the same Celestrak list (Active, JSON), how long each reuses the shared file, that
both download only through `shared_elements.get_active`, and that both keep the newest epoch per object. Run it after changing either
repository; `ci_check.py` runs the same checks when it finds a lorascan folder (`~/lorascan`, or `$LORASCAN_DIR`) and says nothing when there is none:
```
python3 check_alignment.py
python3 check_alignment.py --lorascan ~/src/lorascan
```
Exit code 0 when everything agrees, 1 when something differs (each line says what), 2 when no lorascan folder is found.

## ci_check.py

The subset of `preflight.py`'s checks that can actually run on a bare CI
runner - no GNU Radio, no Hamlib, no real TLE file needed. Checks: every
`.py` file compiles (catches a genuine syntax error before anyone runs
anything), `satellites.example.yaml` parses and each entry's basics are
present, its `freq`/`nfreq` match the corresponding `.grc`,
`network_socket_pdu` hasn't reverted to `TCP_SERVER` where a client
connection was intended, and no port collisions across the fleet. Exists
because these are exactly the classes of bug that have actually shipped
before - catching them here means before a PR merges, not after someone
runs `preflight.py` on real hardware and wonders why:
```
python3 ci_check.py
```

## locate_decoders.py

Searches a directory tree for a satellite's decoder `.yml` (matched by
NORAD ID or name appearing in the filename) and patches the matching
`satellites_satellite_decoder` block's `file` parameter in that
satellite's `.grc` directly - see [Adding a
Satellite](adding-satellites.md) for why this is one of only two
narrow, deliberate exceptions to "nothing here touches `.grc` files":
```
python3 locate_decoders.py ~/Launches
python3 locate_decoders.py ~/Launches --dry-run
```
Skips ambiguous cases (more than one plausible match) rather than
guessing, printing every candidate so you can patch that one by hand
instead. Worth knowing before running it for real: this round-trips the
whole `.grc` through PyYAML (load, modify, dump), unlike `vet_grc.py
--fix`'s careful raw-text editing - it will reformat the file's
structure as a side effect, so review the diff before committing, same
as any other `.grc` change. Remember to `grcc` the `.grc` afterward, same
as any other manual edit - this only ever touches the file on disk, not
the compiled `.py`.

## send_test_frames.py

Sends real KISS frames through `relay.py` to your downstream decoder
without waiting for an actual pass - useful for confirming the whole
decode pipeline works before ever pointing an antenna at anything.
Connects to the satellite's `producer_port` as if it were the flowgraph
itself, so it exercises the exact same path a real pass uses; `relay.py`
must already be running. Two modes:
```
python3 send_test_frames.py --satellite GEOSCAN-2 --replay geoscan2.kss
python3 send_test_frames.py --satellite GEOSCAN-2 --synthetic 5
```
`--replay` sends real frames captured during a past pass (from
`satellites_kiss_file_sink_0`'s own output file) - these decode
meaningfully, since it's genuine data. `--synthetic N` sends `N`
garbage-payload frames purely to prove the relay/decoder connection and
KISS framing work at all; your decoder will likely flag CRC/parse errors
on these, which is expected - the point is confirming frames arrive,
not that they mean anything. `--count`/`--delay` control how many frames
and how far apart, for either mode.

## station.py and radios.yaml

For a ground station with more than one SDR/antenna system running
independently - say a beam-steered receiver and a fixed helix one, often at
the same time. Each system is a **station**: a complete folder of its own
(`satellites.yaml`, `flowgraphs/`, `schedule.yaml`, `pass_log.jsonl`, and
`run_passes.lock` while it's tracking), while the scripts themselves live
once, in the project root, and are never duplicated. Every script acts on
one station at a time, and two copies of `run_passes.py` - one per station -
run side by side sharing nothing but the TLE file.

`radios.yaml` (copy `radios.example.yaml`) lists the stations and which one
the GUI opens on. A script picks its station, changes into that folder, and
from then on runs exactly as it always has - every relative path it already
used just resolves inside the station. Choosing one:
```
python3 run_passes.py --radio helix
GROUNDTRACK_STATION=helix python3 run_passes.py
python3 run_passes.py          # at a terminal: asks which station
```
`--radio` wins over the environment variable, which wins over being asked;
there is deliberately never a silent default, since starting the wrong
radio's tracking is worth one extra keystroke. With no terminal and no
choice made, a script refuses and says how to choose. `--help` works without
choosing. With no `radios.yaml` at all, nothing changes: the classic
single-folder layout works exactly as before.

What differs between radios lives in that station's own files, not in
`radios.yaml`: `rig_port`, `rot_host`/`rot_port` (leave those two out and
the rotor is never touched for that station - the same existing mechanism
as running with no rotor at all), and the SDR device string inside each of
its `.grc` files. For record-only satellites, keep a
`_record_only_template.grc` in each station's `flowgraphs/` carrying that
radio's device string, and `new_record_only_satellite.py --radio ...` uses
the right one automatically.

The one thing stations share is the TLE file: point every station's
`tle_file` (and `custom_tle_file`, if used) at the same path, e.g.
`../tle/amateur.txt`. `update_tle.py` is the one script that spans stations
- it refuses, rather than guess, if two stations name different TLE files.

`python3 station.py --list` shows what's configured; `--shell` prints the
`export`/`cd` lines `regen_all.sh` evals. The GUI switches station while
running (`station.switch()`) instead of choosing once at start-up, and
`preflight.py` inside a station also runs `station.cross_station_conflicts()`:
`rig_port`, rotor and relay/bridge ports must not be shared with another
station, and warns (`station.cross_station_norad_clashes()`) when enabled satellites
in two stations share a NORAD number under different names. Automatic "next free port" (`add_satellite.py`, the GUI's Add
dialog, `plan_passes.py --add-satellite`) likewise avoids every other
station's ports.

## migrate_to_stations.py

The one-time move from the classic single-folder layout to multi-station mode
(see [Stations](stations.md) for the whole picture): your current fleet
becomes the first station, a new empty one is created beside it, and
`radios.yaml` is written.
```
python3 migrate_to_stations.py --second-rig-port 4534 --dry-run
python3 migrate_to_stations.py --second-rig-port 4534 \
    --first-label "Beam (Az/El)" --second-label "Helix (fixed)" \
    --second-template ~/my_working_mini_flowgraph.grc
```
`flowgraphs/` moves with `git mv` (history follows the files; compiled and
untracked files travel too), `satellites.yaml`/`schedule.yaml`/
`pass_log.jsonl` move alongside, and the only edit inside a moved file is
prefixing `../` to a relative `tle_file`/`custom_tle_file`, done as a plain
line edit so comments and quote style survive. Every precondition is checked
first and all problems reported at once: a live `run_passes.py`, compiled
flowgraphs stranded in the project root (`doctor.py --fix` first), a station
folder that already exists, a `rig_port` clash, an unusable template. The
files git doesn't track are copied to `.pre_stations_backup/` first, and if
any step fails the ones already done are undone. `--dry-run` changes nothing.

`--second-template` installs a flowgraph you already run on the second radio
as its `_record_only_template.grc`, after proving `new_record_only_satellite.py`
can actually generate from it. It's deliberately not derived from the first
station's flowgraph - the radios differ in more than a device string.

## NORAD numbers of 100000 and up (Alpha-5)

A TLE has five digits for the catalog number, so objects numbered 100000+ write
it as a letter plus four digits: `A0470` is 100470, `B1234` is 111234 (A=10 ...
H=17, J=18 ... N=22, P=23 ... Z=33; no I or O). In `satellites.yaml` always use
the plain number (`norad: 100470`). Wherever you type a NORAD (the GUI's Add and Edit dialogs, `--norad` on `add_satellite.py`, `edit_satellite.py` and `new_record_only_satellite.py`) you may write either form - `100470` or `A0470` - and it is stored as the plain number. preflight's SatNOGS number check stays quiet for a number SatNOGS doesn't list when a TLE for it is already on file, since SatNOGS doesn't number every object. `tle_number.py` does the decoding for
`update_tle.py`, `preflight.py` and the station code; Skyfield (sgp4 2.23+)
decodes it for pass planning. For these objects `update_tle.py`'s Celestrak fallback asks for OMM/JSON
(the only form Celestrak has) and converts it to an `A0470`-style TLE itself. If a satellite shows as missing from a TLE file
that clearly has it, check that the TLE's line 1 starts `1 A0470U` (a six-digit number is read as the Alpha-5 form, but the file is best tidied).

## Mistakes in custom_tle_file are named, not skipped

A custom entry is matched to a satellite **only by the catalog number inside TLE line 1**, never by the name line
above it, and the number has to equal the satellite's `norad:` in that station's `satellites.yaml`. Before, an entry
that did not match (a digit typo, a six-digit number, lost spaces) was simply skipped with no message. Now
`plan_passes.py`, `run_passes.py`, `update_tle.py` and `preflight.py` (as a warning) say what is wrong, for example:

```
WARNING: custom_tle_file: entry 'UTNH-Sat' has catalog number 100933 (A0933), but UTNH-Sat is configured as
100993 - the name is never compared, only the number. One of the two is wrong (check for swapped digits);
UTNH-Sat will not use this entry
```
It names: a number that matches no satellite configured here, a name whose number disagrees with the configured one
(the swapped-digits case), a line that is not 69 characters long (spaces lost in copying), a failed checksum, and
lines that do not follow the name / `1 ` / `2 ` layout. A catalog number written with six digits (`100933`) is now
read correctly as `A0933`, and the warning tells you what to write to tidy the file. `update_tle.py` judges entries
against every station's satellites together, because the TLE file is shared.

## tle_util.py

Not run directly. The one place that decides which TLE a satellite uses, imported by
`plan_passes.py`, `run_passes.py` and `preflight.py` so the three can never
disagree: the catalog's entry from `tle_file`, replaced by `custom_tle_file`'s
for any NORAD listed there, always (see `custom_tle_file` under `update_tle.py`
above). It also produces the age/staleness notes those scripts print for a custom
entry that's in use.

## rename_station.py

Renames a station: its name in `radios.yaml`, the `default:` if it named it, and its folder
(`git mv` when tracked, so history follows). See [Stations](stations.md) for what it
checks and what to change afterwards.
```
python3 rename_station.py r2 BEAM
python3 rename_station.py mini HELIX --label "Helix (fixed, no rotor)"
python3 rename_station.py r2 BEAM --dry-run
```
It edits `radios.yaml` as plain text (comments survive; the old file is kept as
`radios.yaml.bak`), refuses while the station's `run_passes.py` is running, and undoes
itself if any step fails.

### SatNOGS temporary IDs (98xxx): the name search

When a satellite with a temporary ID (98000 and up) is found in neither SatNOGS nor Celestrak *by number* - which happens
once the satellite has been given its real catalog number and SatNOGS no longer lists it under the temporary one -
`update_tle.py` searches Celestrak's "active" list **by name** (downloaded automatically, or the file you give with
`--extra-tle`) and relabels what it finds to the ID in `satellites.yaml`, the same as for the SatNOGS case below. Each match
is printed with the real catalog number, international designator and age, so you can check it:

```
Searching by name for satellites with a temporary ID ...
  Bro-23: matched by name to 'BRO-23' (catalog 100885, 26227C, epoch 1.5 days old) - relabelled to 98234
```

It is deliberately strict, so it cannot attach another satellite's TLE: only temporary-ID satellites; an exact name match
(ignoring case, spaces, punctuation and a bracketed note such as `(AO-130)`), or - as a looser second try - one trailing letter
after a digit (`MOI-1` finds `MOI-1A`) when that is the only candidate and numbered 100000 or more; data older than 14 days is
refused; two entries with the same name are never guessed between (the output says so). Anything still not found is reported
as before, and can be given in `custom_tle_file`. To get the list yourself (for example if this computer can't reach Celestrak, or it
answers `503`), open this address in a browser, save the page as a file, and pass it with `--extra-tle`:

```
https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=json
python3 update_tle.py --extra-tle ~/Downloads/celestrak-active.json
```

Use the JSON form, not Celestrak's plain TLE list: a TLE has only five digits for the catalog number, so that list
leaves out every object numbered 100000 and up - the newest satellites, which are the ones this search is for. A TLE
file made by another tool that does include them is also accepted. The list is also only good for 14 days of matching,
so download a fresh one when it ages out. If Celestrak is unreachable, a
satellite that couldn't be refreshed keeps the TLE it had in the previous `tle/amateur.txt` (the run says `kept the previous TLE
(epoch N days old)`) as long as that is no older than 14 days; older ones are dropped, because a stale orbit points the
antenna and Doppler at the wrong place. Repeat the run, or use `--extra-tle`, when you have a fresh list.

Celestrak limits how many downloads it allows per day, so `update_tle.py` asks it as little as possible: temporary-ID
satellites are not looked up one by one (Celestrak never has them under those numbers), and the active list (fetched as JSON and
converted, because Celestrak's plain TLE list leaves out every object numbered 100000 and up) is **shared with
[lorascan](https://github.com/N6RFM/lorascan) through one folder, `~/satelements/`** (or the folder named in `$SATELEMENTS_DIR`). See
"Sharing orbital elements with lorascan" in [stations.md](stations.md#sharing-orbital-elements-with-lorascan).

- The file is reused for 12 hours, however it got there. Whichever program runs first downloads it and the other reads it, so a
  computer that runs both never asks Celestrak twice.
- A refusal is remembered in the shared folder and holds both programs back: 24 hours after a `403 Forbidden` or `429` (Celestrak is
  limiting the address), 6 hours after other failures of the list download. A `404` for a single satellite only means Celestrak
  does not have it and blocks nobody.
- Celestrak is never asked again within 2 h 5 min of the last request, nor after 60 MB in 24 hours.
- Each run prints how old the shared file is and which program fetched it; if nothing can be read or downloaded, the script says so
  and uses what it has (matches still have to be under 14 days old).
- A list you give with `--extra-tle` (the JSON form) is placed in the shared folder too, dated as the file is, so a later plain
  run, the GUI button and lorascan reuse it instead of asking Celestrak again. Download the list once a day at most, from one
  computer, and use `--extra-tle` on the other.
- A **temporary** set from SatNOGS (ID 98xxx) is an estimate. The run labels it `TEMPORARY` with its epoch age and warns when it
  is older than 1.5 days; as soon as the shared Celestrak list holds the object by name, the official set replaces it. The shared
  list is only read for this, never downloaded for it.

`python3 -c "import shared_elements as s; print(s.describe())"` shows the file's age and who fetched it. The same line is in `doctor.py`, `status.py` and the dashboard. `shared_elements.py` is
the same standard-library file as in lorascan; neither program imports the other.

### SatNOGS temporary IDs (98xxx): relabelling

SatNOGS gives a brand-new satellite a temporary catalog ID (for example Luca is
98449) while its TLE carries the real NORAD number (67287). `update_tle.py`
accepts either number in `satellites.yaml`: when the SatNOGS ID differs from the
number inside the TLE it relabels the TLE (checksums recomputed) to match the number
you configured, and says so in its output. A satellite configured with the real
NORAD number is found too.

## Pass-time checks: passcheck.py, test_passcheck.py

`passcheck.py` holds the checks `run_passes.py` makes before and after each pass (see run_passes.py above); it
is a library, with nothing to run. `python3 test_passcheck.py` is its offline self-test (also covers the
name matcher and the overlap-priority rule); it touches no radio, network or station files.

After a pass the IQ check looks in the sink's folder for files written during the pass. The Advanced File Sink names its file
`<basefile>_<rate>SPS_<freq>Hz_<date>.<extension>` with an extension that follows the Input Type it is set to (`.iq`, `.sc16`, `.sc8`, ...), so any file with that
naming counts, whatever its extension, as does any file with a known IQ suffix; notes and scripts in the same folder do not. The size it expects assumes
8 bytes per sample, so a 16-bit recording is about half of that; the check calls a file SHORT only below 10% of it.

`run_passes.py` reads `passcheck.py` again from disk for every pre- and post-pass check, so an installed fix to the checks applies to the next pass with no restart.
For any other file it has loaded, it notices when the file changes on disk after it started: it prints a NOTE, writes the names to `run_passes.stale` in the
station folder, and `status.py` and the dashboard then show "old code, restart" as a problem until it is restarted (do that when no pass is running).
`update_computer.py` mentions it too when it installs while a `run_passes.py` is running.

## satnogs_name.py - does this NORAD number belong to this name?

One mistyped digit (BEE-1012 entered as 98917, not 98197) gives a satellite that never gets a TLE, with
nothing saying why. When you add a satellite, and in `preflight.py`, the number is looked up in SatNOGS' database and
compared with the name; a mismatch or an unknown number prints a warning with SatNOGS' answer. It never blocks
anything and is silent when offline. Answers are cached for 30 days in `.satnogs_names.json` (not committed).
`preflight.py` also warns when a flowgraph's IQ `basefile` looks nothing like its satellite (a template leftover or a typo).

## status.py - one screen for "what's next, what recorded, is anything wrong"

```
python3 status.py                 # every station that runs on this computer
python3 status.py --radio helix   # one station
python3 status.py --hours 48      # look further back than the default 24 hours
python3 status.py --radios        # also look for the SDRs on USB (a few seconds)
python3 status.py --clear         # mark the failed passes now reported as seen, so they stop showing as problems
```
For each station it shows whether `run_passes.py` is running, the next pass (countdown, local time, the
rise > peak > set track), how many approved passes are queued, the passes of the last 24 hours with their
predicted peak elevation and IQ result (the peak comes from `pass_log.jsonl`, which carries it for passes run from now on; for older ones it is taken
from the matching entry in `schedule.yaml` while that is still there, otherwise it shows as `-`), the TLE age and the free space in the IQ folder - then a **PROBLEMS** list, or "all clear".
It reports a problem when nothing is queued (or the queue ends within 3 hours), when a pass is within an hour but
`run_passes.py` is not running, when a recent pass crashed or its IQ file is MISSING or SHORT, when a TLE is over
14 days old, when the IQ disk is nearly full, or when a compiled flowgraph has Record On Start frozen to False.
**Clearing a warning.** A failed or IQ-missing pass keeps being reported for 24 hours. When you have looked at it (or it was a false alarm, such
as a file moved during the pass), `python3 status.py --clear` (GUI: **Clear pass warnings**) marks the passes now reported as seen. They stay
in the Last 24 h list marked `cleared (...)`, but no longer count as a problem. The choice is kept in `pass_ack.json` in the station folder (not
committed, per computer); `pass_log.jsonl` is never edited. Only passes that exist now are cleared: a later failure is reported as usual.
Apart from `--clear`, it only reads files and never changes anything, so it is safe while `run_passes.py` is tracking; it exits 1 on a
problem and 0 otherwise. Which stations count as "on this computer" comes from `computer.local.yaml` (see
`update_computer.py`); with none saved it reports all of them. Each computer reports only itself - run it on both.

## share_satellite.py - move satellites between stations or computers

```
python3 share_satellite.py export                                         # no names: lists this station's satellites
python3 share_satellite.py export GBSAT UTNH-Sat --out helix_set.gtsat    # on the source station
python3 share_satellite.py list helix_set.gtsat                           # look inside (changes nothing)
python3 share_satellite.py import helix_set.gtsat                         # on the destination station
python3 share_satellite.py import helix_set.gtsat --replace               # overwrite ones that already exist
```
(GUI: **Export to file...** and **Import from file...** in Satellite management.)

A bundle is one small `.gtsat` file (a zip) with each satellite's `satellites.yaml` entry, its `.grc` flowgraph and its custom TLE, if any.
Carry it any way you like - RustDesk file transfer, `scp`, USB, email; GitHub is not involved. It holds no coordinates, host names,
IQ folders or SDR serial numbers.

**Different radios on each computer.** Two Airspy Minis never share a serial number, and their soapy settings can differ. On export the serial is
stripped from the flowgraph's SDR block. On import the block is set from the destination station's own `sdr.local.yaml` (the same file
`set_sdr.py` writes and `preflight.py` checks), so the destination's serial and soapy string are used. If that file has no entry for the driver, the
flowgraph opens the first radio of that type and you are told to run `set_sdr.py`. Gains, sample rate and filter settings in the flowgraph travel as
they are - they are part of how the satellite is received.

**Safety.** New satellites arrive **disabled**; review them, run `preflight.py`, then enable. Nothing is overwritten silently: a satellite or
flowgraph that already exists is skipped unless you answer "replace" at the prompt or give `--replace`, and the old files are kept as `.bak-<time>`
copies (a replaced satellite keeps its own enabled/priority). Relay ports that clash with this station's are renumbered in both the entry and the
flowgraph. A custom TLE is added to this station's `custom_tle_file` unless the same NORAD is already there (yours is kept). The importer runs
`grcc` on each imported flowgraph when it is installed. It warns about paths in a flowgraph that point into the other computer's home folder
(a decoder script, say) so you can fix them.

## backup_state.py - back up what GitHub does not have

Everything below can be set in the GUI: **Backup settings...** (how often, how many to keep, folder, optional copy to another machine, Back up now, Restore).

```
python3 backup_state.py                              # back up now (into ~/groundtrack-backups)
python3 backup_state.py --schedule                   # ...and automatically every Sunday (systemd user timer, ~03:30); --schedule daily / monthly
python3 backup_state.py --check                      # newest backup, last run, whether the schedule is on
python3 backup_state.py --list                       # backups here; --list FILE.zip shows one's contents
python3 backup_state.py --restore                    # what restoring the newest backup would do (changes nothing)
python3 backup_state.py --restore --yes              # do it; replaced files are kept as <name>.bak-<time>
python3 backup_state.py --scp user@host:dir/ --remember   # also copy each new backup to a machine of yours
```
Saves `radios.yaml`, `computer.local.yaml`, `sdr.local.yaml`, each station's `satellites.yaml`, `schedule.yaml`, `pass_ack.json`,
`pass_log.jsonl` and every `.grc` flowgraph, and `tle/`. It does not save the program files (GitHub has them), compiled
flowgraphs (rebuilt from the `.grc`) or IQ recordings. A backup identical to the newest one is skipped, and the newest 5
(`--keep`) are kept. The backup holds your station coordinates: it is readable by you only, `*.zip` is ignored by git, and it
must never go to GitHub - copy it only to machines you own (`--scp` uses `~/.ssh/id_ed25519_groundtrack` when it exists;
the destination is saved in `backup.local.yaml`, which is not committed).

(Full guide: [Backup and restore](backup.md).)

**After a disk failure:** reinstall, `git clone` the repository, copy a backup file into `~/groundtrack-backups`, then
`python3 backup_state.py --restore` (look), `--restore --yes` (do it), `./regen_all.sh` to rebuild the compiled flowgraphs and
`python3 preflight.py`. Restoring onto a different computer leaves `sdr.local.yaml` and `computer.local.yaml` alone, since they
describe the other computer's radios; run `python3 update_computer.py` to set those for this one.

## clean_iq.py - clear out old IQ recordings safely

```
python3 clean_iq.py                          # show what would go (changes nothing)
python3 clean_iq.py --ask                    # show it, then ask y/N (what the GUI button runs)
python3 clean_iq.py --yes                    # move those files to the Trash
python3 clean_iq.py --yes --archive ~/old_iq # ...or to another folder
python3 clean_iq.py --yes --delete           # ...or delete them for good
python3 clean_iq.py --older-than 72          # only files older than 72 hours (default 24)
```
Looks in the IQ folder(s) of this station's flowgraphs (add more with `--dir`) at `.iq` files, and leaves a file alone when
a program still has it open, when it was written to in the last `--min-idle` minutes (default 15), or when it is newer
than `--older-than` hours. A recording in progress can therefore never be removed. Use it instead of clearing the
folder by hand: moving a file that is being recorded into the Trash lets the recorder keep writing there, and the
after-pass check then reports **IQ MISSING** although the data was recorded (see
[Troubleshooting](troubleshooting.md)). The Trash option needs the `gio` command (present on normal desktops);
otherwise use `--archive` or `--delete`.

## dashboard.py - the same report as a live web page

```
python3 dashboard.py             # then open http://127.0.0.1:8750 in a browser
python3 dashboard.py --port 9000
```
Everything `status.py` reports, as a page that refreshes itself every 30 seconds: per station whether
`run_passes.py` is running, the next pass with a live countdown, the upcoming queue (local time, max elevation,
rise > peak > set track), the last 24 hours of recordings with their maximum elevation (`-` for a pass logged before that was recorded) and IQ result, TLE age, IQ disk space, and the
problem list. The heading and tab title show this computer's name (`site:` in `computer.local.yaml`, else the host name) and each station's grid square. It is read-only and listens on 127.0.0.1 only: nothing leaves this computer, nothing goes through
GitHub, and it shows only the stations on this computer (run it on each). Leave it running in a terminal and keep a
browser tab open; it works on a phone only if you tunnel to the computer yourself. It also serves the raw data as
JSON at `/api/status`. Stop it with Ctrl+C.

**After an update, restart it.** Like `run_passes.py` and the GUI, the dashboard keeps the code it started with, so a new column or
check does not appear until it is restarted. If it runs as the user service from [Remote dashboard](remote-dashboard.md):
`systemctl --user restart groundtrack-dashboard.service`. If you started it by hand: stop it (`ps -eo pid,lstart,args | grep "[d]ashboard.py"`, then `kill PID`) and start it
again with the same arguments. Do not leave a hand-started copy running beside the service: it holds port 8750 and the service then cannot start.

To see the other computer's dashboard through your own server, and what to do when that breaks, see
[Remote dashboard](remote-dashboard.md) (`python3 setup_dashboard_tunnel.py --check` tests the whole chain).

## update_computer.py - bring any computer up to date

For a repository used from more than one computer (or just to avoid the checklist):
```
python3 update_computer.py
```
It works out which stations run on this computer (asked once; remembered in the untracked `computer.local.yaml`;
`--ask-again` to change), pulls from GitHub, finds the SDRs plugged in (`SoapySDRUtil --find`) and records each
station's device strings in `sdr.local.yaml` (asking only where it can't tell which is which), runs preflight for
each local station (clearing GRC's stale block cache and recompiling if a flowgraph can't record), and restarts the
GUI. Safe to repeat. `--repo`, `--no-radios` and `--no-gui` are described by `--help`.
