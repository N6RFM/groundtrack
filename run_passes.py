#!/usr/bin/env python3
"""
GEOSCAN fleet pass EXECUTOR.

Unlike the earlier version, this no longer decides on its own which passes
to record - it only acts on schedule.yaml, which plan_passes.py generates
and which you (or --interactive) have approved in advance. For each
approved pass it:

  - waits for wall-clock time to reach `aos`
  - launches the matching flowgraph subprocess
  - feeds it live Doppler-corrected frequency via the shared rigctld
  - stops it at `los` (or earlier, as a safety net, if the satellite's
    actual elevation drops back below min_elev_deg first - e.g. because
    the TLE has drifted since planning)

Run `python3 plan_passes.py` first to (re)generate schedule.yaml.
"""

import subprocess
import socket
import time
import sys
import atexit
import argparse
import shutil
import yaml
import os
import errno
import json
import urllib.request
from passinfo import stamp, track_text
from datetime import datetime, timedelta, timezone
from skyfield.api import load, wgs84, EarthSatellite

CONFIG_PATH = "satellites.yaml"
SCHEDULE_PATH = "schedule.yaml"
PASS_LOG_PATH = "pass_log.jsonl"
SPEED_OF_LIGHT = 299792458.0
LOCK_PATH = "run_passes.lock"
STALE_PATH = "run_passes.stale"     # names of repo files that changed on disk after this process started (status.py / the dashboard read it)


def notify(title, message):
    """Best-effort desktop notification - silently does nothing if
    notify-send isn't available (e.g. a headless/remote box with no
    display), or if notifications aren't enabled in satellites.yaml."""
    try:
        subprocess.run(["notify-send", title, message], timeout=2,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass


def log_pass_event(event, sat_cfg, pass_info, **extra):
    """Appends one JSON record per line to pass_log.jsonl - a persistent,
    append-only history of what actually happened during each pass, not
    just what was predicted. Never raises - a logging failure should
    never take down the actual tracking loop, so any error here is
    swallowed rather than propagated.

    JSONL (one JSON object per line) rather than a single YAML/JSON
    document: safely appendable without re-reading or re-writing the
    whole file, and trivially parseable later with any tool, including
    a one-liner with jq or a simple Python loop - no special log-reading
    code needed in this project itself. events: "started" (AOS, one per
    pass), and exactly one of "completed" / "crashed" / "error" (how it
    ended). pass_info needs norad, aos_dt, los_dt - both `active_pass`
    and a raw schedule.yaml pass dict already have these, so either can
    be passed directly."""
    try:
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "satellite": sat_cfg["name"],
            "norad": pass_info["norad"],
            "aos": pass_info["aos_dt"].isoformat(),
            "los": pass_info["los_dt"].isoformat(),
        }
        try:
            peak = pass_info.get("max_elevation_deg")
        except AttributeError:
            peak = None
        if peak is not None:
            record["max_el"] = peak          # the predicted peak elevation, so a past pass can be listed with it
        record.update(extra)
        with open(PASS_LOG_PATH, "a") as f:
            f.write(json.dumps(record) + "\n")
    except Exception:
        pass  # a logging problem must never take down the tracking loop


# A flowgraph that dies at launch used to be relaunched on the very next
# loop tick for the whole pass window - nothing remembered that the pass
# had already failed - producing hundreds of crash/relaunch cycles (and,
# with logging and notifications on, hundreds of log lines and desktop
# notifications) for a single bad pass. A launch failure can be genuinely
# transient (SDR briefly busy), so a few spaced-out retries are allowed,
# but bounded: after MAX_LAUNCH_ATTEMPTS the pass is given up on for good.
MAX_LAUNCH_ATTEMPTS = 3
LAUNCH_RETRY_DELAY_S = 15


def pass_key(p):
    """Identity of one queued pass - (norad, aos), the same pairing
    show_pass_log.py correlates on."""
    return (p["norad"], p["aos_dt"])


MAX_RECORD_LEAD_MIN = 30


def lead_seconds(sat_cfg):
    """How many seconds before the scheduled AOS this satellite's flowgraph starts: its `record_lead_min` in satellites.yaml
    (0 when absent, not a number, negative, or more than 30 minutes - those are ignored rather than trusted)."""
    try:
        m = float(sat_cfg.get("record_lead_min") or 0)
    except (TypeError, ValueError):
        return 0.0
    return m * 60.0 if 0 < m <= MAX_RECORD_LEAD_MIN else 0.0


def start_elevation(sat_cfg):
    """`record_from_elev_deg` in satellites.yaml: start recording when the satellite reaches this elevation, below the
    min_elev_deg the pass is scheduled at (0 = at the horizon). None when absent or not a number from 0 up to min_elev_deg."""
    v = sat_cfg.get("record_from_elev_deg")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    top = sat_cfg.get("min_elev_deg")
    return float(v) if v >= 0 and (not isinstance(top, (int, float)) or v < top) else None


def early_start_dt(p, sat_cfg, sat, observer, ts):
    """When this pass's flowgraph may start: record_lead_min before the scheduled AOS, or the moment the satellite rises through
    record_from_elev_deg, whichever is earlier. Never later than the scheduled AOS."""
    start = p["aos_dt"] - timedelta(seconds=lead_seconds(sat_cfg))
    elev = start_elevation(sat_cfg)
    if elev is not None and sat is not None:
        try:
            t0 = ts.from_datetime(p["aos_dt"] - timedelta(minutes=45))
            t1 = ts.from_datetime(p["aos_dt"])
            times, events = sat.find_events(observer, t0, t1, altitude_degrees=elev)
            rises = [t.utc_datetime() for t, ev in zip(times, events) if ev == 0]
            if rises:
                start = min(start, rises[-1])
        except Exception:
            pass
    return start


def in_launch_window(p, sat_cfg, now, start_dt=None):
    """True from the early start (`start_dt`, else `record_lead_min` before the scheduled AOS) until LOS."""
    start = start_dt or p["aos_dt"] - timedelta(seconds=lead_seconds(sat_cfg or {}))
    return start <= now < p["los_dt"]


def below_min_elevation(el_deg, sat_cfg, p, now):
    """The elevation safety net: below the satellite's min_elev_deg ends a pass - but never during an early start,
    when it is below that elevation on purpose."""
    return el_deg < sat_cfg["min_elev_deg"] and now >= p["aos_dt"]


def launch_allowed(key, now, launch_attempts, finished_passes):
    """False if this pass already ended (normally, or was given up on),
    has used up its attempts, or is still inside the retry delay after a
    recent failed launch."""
    if key in finished_passes:
        return False
    state = launch_attempts.get(key)
    if state is None:
        return True
    if state["count"] >= MAX_LAUNCH_ATTEMPTS:
        return False
    return (now - state["last"]).total_seconds() >= LAUNCH_RETRY_DELAY_S


def note_launch(key, now, launch_attempts):
    """Records a launch attempt; returns which attempt number this is."""
    state = launch_attempts.setdefault(key, {"count": 0, "last": now})
    state["count"] += 1
    state["last"] = now
    return state["count"]


def crash_outcome(key, launch_attempts, finished_passes):
    """After a launch/early-exit failure: ('retry', n) if attempts remain,
    or ('give_up', n) - in which case the pass is marked finished so it's
    never launched again."""
    attempt = launch_attempts[key]["count"]
    if attempt >= MAX_LAUNCH_ATTEMPTS:
        finished_passes.add(key)
        return "give_up", attempt
    return "retry", attempt


def hold_wrapper(cmd, sat_cfg, cfg):
    """Run a pass's command under N6RFM/lorascan's tools/lorascan_hold.py, so the lorascan scanner lets go of the shared radio
    at AOS and takes it back after LOS. Off unless satellites.yaml names the wrapper:

        lorascan_hold_script: ~/lorascan/tools/lorascan_hold.py
        lorascan_url: http://127.0.0.1:8080          # optional: the scanner's web UI (this is the default)

    A satellite on a different radio than the scanner's sets `lorascan_hold: false` in its own entry. cmd is the list
    build_launch_command made: [python, -u, script, flags...]."""
    wrapper = cfg.get("lorascan_hold_script")
    if not wrapper or sat_cfg.get("lorascan_hold") is False:
        return cmd
    out = [sys.executable, "-u", os.path.expanduser(str(wrapper))]
    if cfg.get("lorascan_url"):
        out += ["--scanner", str(cfg["lorascan_url"])]
    return out + ["--"] + list(cmd[2:])


def script_accepts_flag(script, flag, timeout_s=60):
    """Asks the compiled flowgraph itself, via its own --help, whether it
    accepts a flag - the only check that reflects what will actually
    execute (a .grc can be rewired without the .py being recompiled, or
    the reverse). GRC-generated scripts parse arguments before creating
    any Qt/SDR objects, so --help exits without touching hardware.
    Returns True/False, or None if it couldn't be determined."""
    try:
        out = subprocess.run([sys.executable, script, "--help"],
                              capture_output=True, text=True, timeout=timeout_s)
    except (subprocess.TimeoutExpired, OSError):
        return None
    text = out.stdout + out.stderr
    if "usage:" not in text:
        return None
    return flag in text


def verify_record_iq(sat_cfgs, passes, iq_capable):
    """{norad: ok} for every toggle-capable satellite with something queued: does its
    COMPILED flowgraph really accept --record-iq? A satellite can be capable (its .grc
    is wired, or record_iq_toggle: true) while the compiled script isn't - never
    recompiled after being wired. Passing the flag anyway makes every launch die
    instantly on an argparse error, so ask each script directly before the run starts
    and, if it doesn't accept the flag, launch without it (the .grc's own baked-in
    default applies) rather than crash on every pass."""
    record_iq_ok = {}
    for norad, c in sat_cfgs.items():
        if not iq_capable.get(norad):
            continue
        if not any(p["norad"] == norad for p in passes):
            continue  # nothing queued for it, no need to check
        print(f"Verifying {c['script']} accepts --record-iq ...")
        ok = script_accepts_flag(c["script"], "--record-iq")
        record_iq_ok[norad] = ok is not False
        if ok is False:
            print(f"WARNING: {c['name']} supports the IQ toggle (its .grc is wired for it, or "
                  f"record_iq_toggle: true), but {c['script']} doesn't accept --record-iq - most "
                  f"likely it wasn't recompiled after being wired: ./regen_all.sh. Launching it "
                  f"WITHOUT the flag meanwhile; its .grc's own record_iq default applies. (If the "
                  f".grc isn't actually wired: python3 wire_record_iq.py {c['name']}, or to stop "
                  f"treating it as toggle-capable: python3 edit_satellite.py {c['name']} "
                  f"--no-record-iq-toggle)")
        elif ok is None:
            print(f"NOTE: couldn't verify {c['script']}'s arguments (timed out or "
                  f"no usage text) - assuming it accepts --record-iq.")
    return record_iq_ok


def build_launch_command(sat_cfg, pass_rec, session_record_iq, iq_capable, record_iq_ok):
    """(command, record_iq value) for one pass. The value is None when --record-iq
    isn't being passed at all - which is every satellite that isn't toggle-capable,
    and any whose compiled flowgraph turned out not to accept it. A per-pass override
    in schedule.yaml (set via toggle_pass_record_iq.py) beats the session-wide
    --record-iq default."""
    cmd = [sys.executable, "-u", sat_cfg["script"]]
    record_iq_value = None
    norad = pass_rec["norad"]
    if iq_capable.get(norad, False) and record_iq_ok.get(norad, True):
        per_pass_override = pass_rec.get("record_iq")
        record_iq_value = (per_pass_override if per_pass_override is not None
                           else session_record_iq == "yes")
        cmd += ["--record-iq", "1" if record_iq_value else "0"]
    return cmd, record_iq_value


def precheck_pass(sat_cfg, pass_rec, record_iq_value, tle, strict, notify_enabled, announce=True):
    """Looks for anything that would spoil this pass before it starts (passcheck.pre_pass_problems), prints
    it, logs it to pass_log.jsonl and, if desktop notifications are on, raises one. Returns True when
    the pass may launch: always, unless a "block" problem was found - or, with --strict-precheck, any problem."""
    passcheck = fresh_passcheck()
    secs = (pass_rec["los_dt"] - pass_rec["aos_dt"]).total_seconds() + max(lead_seconds(sat_cfg), 600.0 if start_elevation(sat_cfg) is not None else 0.0)
    problems = passcheck.pre_pass_problems(sat_cfg, record_iq_value, secs, tle)
    for sev, msg in problems:
        print(f"[{sat_cfg['name']}] PRE-PASS {'BLOCKED' if sev == 'block' else 'WARNING'}: {msg}")
    if problems:
        log_pass_event("precheck", sat_cfg, pass_rec, problems=[m for _, m in problems])
        if notify_enabled:
            notify("Satellite pass may not record", f"{sat_cfg['name']}: {problems[0][1][:160]}")
    blocked = any(sev == "block" for sev, _ in problems) or (strict and problems)
    if blocked and strict and problems and not any(sev == "block" for sev, _ in problems):
        print(f"[{sat_cfg['name']}] --strict-precheck: skipping this pass because of the warning above.")
    return not blocked


_CODE_T0 = time.time()
_stale = {"checked": 0.0, "names": None}


def fresh_passcheck():
    """passcheck.py, read from disk again: an installed fix to the pre- and post-pass checks applies to the very next pass,
    without restarting a run_passes that has been up for days."""
    import importlib
    import passcheck
    return importlib.reload(passcheck)


def check_stale_code(now_ts=None, every_s=60.0):
    """Names of repo .py files this process has loaded that changed on disk since it started (they need a restart to take
    effect; passcheck.py is reloaded for each check and doesn't count). Prints a note when the set changes and keeps
    STALE_PATH in step so status.py and the dashboard can say so. Never raises."""
    now_ts = time.time() if now_ts is None else now_ts
    if now_ts - _stale["checked"] < every_s:
        return _stale["names"] or []
    _stale["checked"] = now_ts
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        names = []
        for mod in list(sys.modules.values()):
            f = getattr(mod, "__file__", None)
            if not f or not f.endswith(".py") or os.path.dirname(os.path.abspath(f)) != here:
                continue
            base = os.path.basename(f)
            if base == "passcheck.py":
                continue
            if os.path.getmtime(f) > _CODE_T0 + 1:
                names.append(base)
        names = sorted(set(names))
        if names != (_stale["names"] or []):
            if names:
                print(f"\nNOTE: {', '.join(names)} changed on disk after this run_passes started, so it is still running the old "
                      f"code. Restart it when no pass is running (the IQ check is already up to date: it is reloaded for every pass).")
                with open(STALE_PATH, "w") as fh:
                    fh.write("\n".join(names))
            elif os.path.exists(STALE_PATH):
                os.remove(STALE_PATH)
            _stale["names"] = names
        return names
    except Exception:
        return []


def verify_pass_iq(sat_cfg, pass_rec, record_iq_value, started_ts, notify_enabled):
    """After a pass: did the IQ really get written? Prints one line, logs an "iq_check" event, and
    raises a notification when it is MISSING or SHORT. Never raises."""
    try:
        passcheck = fresh_passcheck()
        res = passcheck.verify_iq(sat_cfg, record_iq_value, started_ts, time.time())
        name = sat_cfg["name"]
        if res["status"] in ("OK", "SKIPPED"):
            print(f"[{name}] IQ check: {res['status']} - {res['note']}")
        else:
            print(f"[{name}] IQ check: {res['status']} - {res['note']}. "
                  f"If this is unexpected: python3 preflight.py, and see docs/troubleshooting.md.")
            if notify_enabled:
                notify(f"Satellite IQ {res['status']}", f"{name}: {res['note']}")
        log_pass_event("iq_check", sat_cfg, pass_rec, status=res["status"], bytes=res["bytes"],
                       expected_bytes=res["expected"], files=res["files"], note=res["note"])
    except Exception as e:
        print(f"[{sat_cfg.get('name', '?')}] IQ check could not be made: {e!r}")


def acquire_lock():
    """Refuses to start a second run_passes.py against the same folder -
    two instances would fight over rigctld/rotctld and the SDR."""
    if os.path.exists(LOCK_PATH):
        with open(LOCK_PATH) as f:
            old_pid = f.read().strip()
        try:
            os.kill(int(old_pid), 0)  # signal 0: just checks it exists
            alive = True
        except (OSError, ValueError) as e:
            alive = isinstance(e, OSError) and e.errno == errno.EPERM
        if alive:
            sys.exit(f"run_passes.py already running (PID {old_pid}, lock file "
                      f"{LOCK_PATH}). Kill it first, or delete {LOCK_PATH} if it's "
                      f"stale (e.g. after a crash).")
        else:
            print(f"Stale lock file found (PID {old_pid} is not running) - removing it.")

    with open(LOCK_PATH, "w") as f:
        f.write(str(os.getpid()))
    atexit.register(lambda: os.path.exists(LOCK_PATH) and os.remove(LOCK_PATH))
    if os.path.exists(STALE_PATH):
        os.remove(STALE_PATH)      # a fresh process runs the code that is on disk now
    atexit.register(lambda: os.path.exists(STALE_PATH) and os.remove(STALE_PATH))


def load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)


def load_tles(cfg, wanted_norads):
    """Which TLE each satellite uses - decided in tle_util.py, shared with the other scripts
    so they can't disagree. A NORAD listed in custom_tle_file always uses that entry."""
    from tle_util import load_tles as pick
    return pick(cfg, wanted_norads)


def _tle_stamp(cfg):
    """(mtime of tle_file, mtime of custom_tle_file) - 0 for a file that isn't there."""
    out = []
    for key in ("tle_file", "custom_tle_file"):
        try:
            out.append(os.path.getmtime(cfg[key]) if cfg.get(key) else 0)
        except OSError:
            out.append(0)
    return tuple(out)


def refresh_tles_if_changed(tles, cfg, wanted_norads, state):
    """Re-read the TLE files into `tles` (in place) if either changed since they were last read.

    run_passes.py reads the TLEs once at start, so a TLE refresh made while it is running
    (update_tle.py) would otherwise be ignored - and a satellite whose TLE arrived after the
    start would have no orbit at all. Returns True if it reloaded. `state` is a dict holding the
    last-read stamp under "stamp"."""
    stamp = _tle_stamp(cfg)
    if stamp == state.get("stamp"):
        return False
    state["stamp"] = stamp
    fresh = load_tles(cfg, wanted_norads)
    tles.clear()
    tles.update(fresh)
    return True


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def format_countdown(td):
    total = int(td.total_seconds())
    if total < 0:
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}:{mins:02d}:{secs:02d}"
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def clear_line():
    # \x1b[K clears from cursor to end of line regardless of terminal width -
    # avoids the wrapping artifacts a fixed-width space-padded clear causes
    # when the terminal is narrower than the padding.
    sys.stdout.write("\r\x1b[K")


def write_status(text):
    cols = shutil.get_terminal_size(fallback=(100, 24)).columns
    sys.stdout.write("\r" + text[:cols - 1] + "\x1b[K")
    sys.stdout.flush()


def elevation_deg(sat, observer, t):
    el, az, _ = (sat - observer).at(t).altaz()
    return el.degrees, az.degrees


def preposition_for_next_pass(rot, passes, tles, sat_cfgs, ts, observer, now):
    """Called whenever a pass ends, for any reason - point the rotor at
    where the NEXT approved pass will actually rise, rather than leaving
    it wherever the just-finished pass happened to end. Otherwise the
    rotor has to slew from scratch right at the start of the next pass,
    exactly when signal is weakest (low elevation) and every second of
    mispointing costs the most. One-shot: doesn't track anything, just
    moves once and stops - the real tracking loop takes over normally
    once that satellite's own AOS actually arrives."""
    if rot is None:
        return
    upcoming = [p for p in passes if p["aos_dt"] > now]
    if not upcoming:
        return
    nxt = upcoming[0]
    sat = tles.get(nxt["norad"])
    if sat is None:
        return
    sat_cfg = sat_cfgs[nxt["norad"]]
    t_aos = ts.from_datetime(nxt["aos_dt"])
    el_deg, az_deg = elevation_deg(sat, observer, t_aos)
    rot.point(az_deg, el_deg)
    print(f"[{sat_cfg['name']}] pre-positioning rotor to az={az_deg:.1f} "
          f"el={el_deg:.1f} for its AOS in {format_countdown(nxt['aos_dt'] - now)}")


def scanner_parks(cfg, timeout=1.5):
    """True when the lorascan scanner is running, steers this rotor and has a park position: it parks the antenna itself
    after a pass (Investigations page), so groundtrack leaves that to it. Only asked when satellites.yaml names
    lorascan_hold_script; an unreachable scanner counts as not running."""
    if not cfg.get("lorascan_hold_script"):
        return False
    url = str(cfg.get("lorascan_url") or "http://127.0.0.1:8080").rstrip("/")
    try:
        with urllib.request.urlopen(url + "/api/investigate?hours=1", timeout=timeout) as r:
            d = json.load(r)
    except Exception:
        return False
    return bool(d.get("rotor_on")) and bool(d.get("park"))


def after_pass_action(park, gap_min, next_aos, now, scanner_parks_it):
    """What to do with the rotor when a pass has ended and none is running: 'park' (go to the park position) or
    'preposition' (point at where the next pass rises, as always). It parks only when a park position is set, the
    lorascan scanner is not doing that itself, and the next pass is more than gap_min minutes away (or there is none)."""
    if not park or scanner_parks_it:
        return "preposition"
    if next_aos is None or (next_aos - now).total_seconds() > gap_min * 60.0:
        return "park"
    return "preposition"


def rest_after_pass(rot, cfg, passes, tles, sat_cfgs, ts, observer, now):
    """Called where preposition_for_next_pass used to be: park the antenna (rot_park_az / rot_park_el in
    satellites.yaml) when the next pass is far off, else point it at the next pass as before."""
    if rot is None:
        return
    import rotor_settings
    park = rotor_settings.park_position(cfg)
    nxt = next((p["aos_dt"] for p in passes if p["aos_dt"] > now), None)
    if park and after_pass_action(park, rotor_settings.park_gap_min(cfg), nxt, now, False) == "park" and not scanner_parks(cfg):
        rot.point(park[0], park[1])
        print(f"Rotor parked at az={park[0]:g} el={park[1]:g} (the next pass is "
              + (f"in {format_countdown(nxt - now)}" if nxt else "not scheduled") + ")")
        return
    preposition_for_next_pass(rot, passes, tles, sat_cfgs, ts, observer, now)


def range_km(sat, observer, t):
    return (sat - observer).at(t).distance().km


def doppler_hz(sat, observer, t, freq_hz, dt=0.5):
    ts = load.timescale()
    t2 = ts.tt_jd(t.tt + dt / 86400.0)
    range_rate_km_s = (range_km(sat, observer, t2) - range_km(sat, observer, t)) / dt
    return -freq_hz * (range_rate_km_s * 1000.0) / SPEED_OF_LIGHT


class Rotctld:
    """Client for a rotctld YOU start separately, pointed at your real rotor
    (or its Dummy backend for testing). This class does not launch rotctld -
    unlike rigctld's Dummy backend, a rotor daemon needs your actual serial
    port and rotor model, which only you can supply.

    Pure I/O - no throttling or lead-ahead logic here at all. That logic
    needs satellite/orbital data this class has no business knowing about,
    so it lives in find_lead_ahead_target() and maybe_update_rotor()
    instead, matching gtk-rot-ctrl.c's own separation: gpredict's rotor
    controller decides WHAT position to send, a plain rotctld client just
    sends whatever it's told."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.sock = None
        self.last = None  # (az, el) last commanded, so callers can compare drift
        self.last_track_t = None  # time.monotonic() of the last TRACKING command (set by maybe_update_rotor; pre-positioning does not count)

    def _connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=3)

    def point(self, az_deg, el_deg):
        """Sends unconditionally - callers decide whether a send is
        warranted before calling this at all."""
        try:
            if self.sock is None:
                self._connect()
            self.sock.sendall(f"P {az_deg:.1f} {el_deg:.1f}\n".encode())
            self.sock.settimeout(0.5)
            self.sock.recv(64)
            self.last = (az_deg, el_deg)
        except OSError:
            self.sock = None  # reconnect next call

    def get_pos(self):
        """Queries the rotor's own actual, physical position via rotctld's
        'p' command - a genuine, separate connection from point()'s own
        persistent send socket, matching gtk-rot-ctrl.c's real design: it
        compares against the rotor's LIVE reported position, not wherever
        it was last commanded to go. This matters because a rotor that's
        still catching up from a previous command sits somewhere between
        its old and new targets - comparing against the stale commanded
        value instead compounds the lead-ahead offset on every single
        trigger, roughly doubling the effective step size. Returns (az,
        el) as floats, or None on any error - callers should fall back to
        self.last if this fails, rather than skip the update entirely."""
        try:
            with socket.create_connection((self.host, self.port), timeout=2) as s:
                s.sendall(b"p\n")
                s.settimeout(1)
                data = s.recv(256).decode(errors="replace")
            parts = data.split()
            return float(parts[0]), float(parts[1])
        except (OSError, ValueError, IndexError):
            return None


def find_lead_ahead_target(sat, observer, ts, now_dt, cur_az, cur_el,
                            threshold_deg, los_dt, threshold_az_deg=None, threshold_el_deg=None):
    """Ported from gtk-rot-ctrl.c (N6RFM/Gpredict_K4KDR_N6RFM), a proven,
    working implementation - binary-searches for the FURTHEST future time
    (up to los_dt) where the satellite's position still sits within
    threshold_deg of its CURRENT position (cur_az/cur_el), rather than
    sending the satellite's instantaneous current position. The comment
    in the original explains why directly: "try to lead the satellite
    some so we are not always chasing it." Sending a rotor toward a real
    lead-ahead destination gives it something to travel toward
    continuously, instead of repeatedly being redirected toward a target
    that's already slightly stale by the time each command lands - which
    is exactly the "too many commands" pattern this replaces.

    The anchor MUST be the satellite's current position, not wherever the
    rotor was last commanded - anchoring to a stale, already-passed
    position gives the search nothing meaningful to converge on, since
    every future point is monotonically further from a point already
    behind the satellite's motion.

    Bounded by los_dt (search never looks past the end of the current
    pass) or a 20-minute fallback window, matching the original's own
    choice when no pass end time is known."""
    az_limit = threshold_deg if threshold_az_deg is None else threshold_az_deg   # each axis may have its own step
    el_limit = threshold_deg if threshold_el_deg is None else threshold_el_deg
    max_lookahead_s = (los_dt - now_dt).total_seconds() if los_dt else 1200.0
    max_lookahead_s = max(max_lookahead_s, 1.0)
    time_delta_s = max_lookahead_s
    step_s = time_delta_s / 2.0
    min_step_s = 1.0  # matches the main loop's own 1-second cadence
    if step_s < min_step_s:
        step_s = min_step_s
    az_deg = cur_az
    el_deg = cur_el
    while step_s > min_step_s / 4.0:
        t_future = ts.from_datetime(now_dt + timedelta(seconds=time_delta_s))
        el_deg, az_deg = elevation_deg(sat, observer, t_future)
        daz = abs(az_deg - cur_az)
        delv = abs(el_deg - cur_el)
        exceeds = el_deg < 0 or daz > az_limit or delv > el_limit
        if exceeds:
            time_delta_s -= step_s
        else:
            time_delta_s += step_s
        step_s /= 2.0
    return az_deg, el_deg


def maybe_update_rotor(rot, sat, observer, ts, now_dt, cur_az, cur_el,
                        los_dt, threshold_deg=5.0, threshold_az_deg=None, threshold_el_deg=None,
                        min_interval_s=0.0, now_mono=None):
    """The actual decision gpredict's threshold check makes: has the
    satellite drifted more than threshold_deg from the rotor's OWN LIVE
    reported position - not wherever it was last commanded to go? If not,
    do nothing at all - no time-based forced send exists here, matching
    the reference implementation exactly. If so, compute a lead-ahead
    target and send that instead of cur_az/cur_el.

    Comparing against a live-queried position (rather than the stale
    last-commanded value) matters concretely: a rotor still catching up
    from a previous command sits somewhere between its old and new
    targets, and comparing against the stale commanded value instead
    compounds the lead-ahead offset on every trigger - roughly doubling
    the real, physical step size the rotor actually takes between
    commands. Falls back to rot.last only if the live query fails (or
    there's no previous command yet), rather than skipping the update.

    Two limits keep the motors from being worked harder than needed: the drift must exceed the step for its axis
    (threshold_az_deg / threshold_el_deg, each defaulting to threshold_deg), AND at least min_interval_s seconds
    must have passed since the last tracking command (0 = no time limit). Both have to hold for a command to be sent;
    the time limit is a ceiling on how often, never a reason to send. Waiting longer only means the satellite has
    drifted a little further by the time the lead-ahead target is worked out, which it already accounts for."""
    if rot is None:
        return
    az_limit = threshold_deg if threshold_az_deg is None else threshold_az_deg
    el_limit = threshold_deg if threshold_el_deg is None else threshold_el_deg
    now_mono = time.monotonic() if now_mono is None else now_mono
    last_t = getattr(rot, "last_track_t", None)
    if min_interval_s > 0 and last_t is not None and now_mono - last_t < min_interval_s:
        return          # too soon after the last command - and no need to even ask the rotor where it is
    reference = rot.get_pos() or rot.last
    if reference is not None:
        daz = abs(cur_az - reference[0])
        delv = abs(cur_el - reference[1])
        if daz <= az_limit and delv <= el_limit:
            return
        target_az, target_el = find_lead_ahead_target(
            sat, observer, ts, now_dt, cur_az, cur_el,
            threshold_deg, los_dt, az_limit, el_limit)
    else:
        target_az, target_el = cur_az, cur_el  # first command - just go there
    rot.point(target_az, target_el)
    rot.last_track_t = now_mono



class Rigctld:
    def __init__(self, port):
        self.port = port
        self.proc = subprocess.Popen(["rigctld", "-m", "1", "-t", str(port)])
        atexit.register(self.stop)
        time.sleep(1)
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)

    def set_freq(self, freq_hz):
        try:
            self.sock.sendall(f"F {int(round(freq_hz))}\n".encode())
            self.sock.settimeout(0.5)
            self.sock.recv(64)
        except OSError:
            self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.sock.sendall(f"F {int(round(freq_hz))}\n".encode())

    def stop(self):
        try:
            self.sock.close()
        except OSError:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def main():
    import station
    station.enter()
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true",
                     help="print each Doppler/rotor update while a pass is active")
    ap.add_argument("--status-interval", type=float, default=5.0, metavar="SECONDS",
                     help="how often to print the verbose status line during a pass "
                          "(default: 5s) - Doppler correction itself still recomputes "
                          "every second regardless; the rotor only moves when it's "
                          "actually drifted enough (lead-ahead targeting, not a fixed "
                          "cadence). Only the printed line is throttled by this flag")
    ap.add_argument("--rot-threshold-deg", type=float, default=None, metavar="DEG",
                     help="rotor: only move once the satellite has drifted this many degrees, both axes, for this run "
                          "(overrides satellites.yaml's rot_threshold_deg / rot_threshold_az_deg / rot_threshold_el_deg; "
                          "set them permanently with set_rotor.py or the GUI's Rotor settings)")
    ap.add_argument("--rot-min-interval", type=float, default=None, metavar="SECONDS",
                     help="rotor: never send a new command sooner than this after the last one, for this run "
                          "(overrides rot_min_interval_s; 0 = no limit)")
    ap.add_argument("--no-preposition", action="store_true",
                     help="don't pre-position the rotor toward the next approved pass "
                          "when the current one ends - leave it wherever the pass "
                          "finished instead")
    ap.add_argument("--record-iq", choices=["yes", "no"], default="yes",
                     help="session-wide default for whether to record IQ data "
                          "(default: yes) - only actually affects satellites whose "
                          "satellites.yaml entry has record_iq_toggle: true, meaning "
                          "their .grc has a record_iq Parameter block wired up; every "
                          "other satellite launches exactly as before, unaffected")
    ap.add_argument("--strict-precheck", action="store_true",
                     help="skip a pass when the pre-pass check finds ANY problem with it (default: warn loudly "
                          "and launch anyway, since the decoder side of a pass can still work when recording can't; "
                          "a missing flowgraph file always skips it)")
    args = ap.parse_args()

    acquire_lock()

    cfg = load_yaml(CONFIG_PATH)
    notify_enabled = bool(cfg.get("notify", False))
    schedule = load_yaml(SCHEDULE_PATH)
    gs = cfg["ground_station"]
    observer = wgs84.latlon(gs["lat"], gs["lon"], gs["alt_m"])
    sat_cfgs = {c["norad"]: c for c in cfg["satellites"] if c.get("enabled", True)}
    for norad, sc in sat_cfgs.items():
        try:
            sc["freq_hz"] = float(sc["freq_hz"])
        except (TypeError, ValueError):
            sys.exit(f"satellites.yaml: {sc['name']}'s freq_hz ({sc['freq_hz']!r}) "
                      f"isn't a valid number - check for stray quotes around it.")
    tles = load_tles(cfg, set(sat_cfgs))
    tle_state = {"stamp": _tle_stamp(cfg)}

    passes = [p for p in schedule["passes"]
              if p.get("approved") and p["norad"] in sat_cfgs]
    for p in passes:
        p["aos_dt"] = parse_iso(p["aos"])
        p["los_dt"] = parse_iso(p["los"])
    passes.sort(key=lambda p: p["aos_dt"])

    print(f"{len(passes)} approved pass(es) loaded from {SCHEDULE_PATH}.")
    if not passes:
        print("Nothing approved - run plan_passes.py (optionally --interactive) first.")
        return

    # One rigctld per receiver the schedule needs: this station's own, plus one for any satellite
    # whose flowgraph polls a different port (a second SDR on the same antenna - see lanes.py).
    # Which port a satellite's flowgraph polls is read from its .grc, so nothing has to be declared.
    import lanes
    station_lane = cfg["rig_port"]
    sat_lane = {norad: lanes.doppler_port(c, station_lane) for norad, c in sat_cfgs.items()}
    lane_of = lambda p: sat_lane[p["norad"]]
    by_ref = {lanes.pass_ref(p): p for p in passes}
    rigs = {}
    for port in [station_lane] + sorted({lane_of(p) for p in passes} - {station_lane}):
        try:
            rigs[port] = Rigctld(port)
        except OSError as e:
            sys.exit(f"Couldn't start rigctld on port {port} ({e}) - is something else already "
                     f"using it? python3 doctor.py shows who holds each port.")
    if len(rigs) > 1:
        print("Doppler channels, one per receiver: " + ", ".join(
            f"{port}" + (" (this station's main)" if port == station_lane else "") for port in rigs))
    for p in passes:
        lead = lanes.leader_of(p, by_ref, lane_of)
        if lead is not None:
            print(f"Paired: {sat_cfgs[lead['norad']]['name']} {lead['aos']} steers the beam, and "
                  f"{sat_cfgs[p['norad']]['name']} {p['aos']} records alongside it on its own receiver.")
    rot = None
    import rotor_settings
    for flag, v, ok in (("--rot-threshold-deg", args.rot_threshold_deg, lambda x: 0 < x <= 45),
                        ("--rot-min-interval", args.rot_min_interval, lambda x: 0 <= x <= 3600)):
        if v is not None and not ok(v):
            sys.exit(f"{flag} {v:g} is out of range")
    rot_limits = rotor_settings.effective(cfg, args.rot_threshold_deg, args.rot_min_interval)
    if "rot_host" in cfg and "rot_port" in cfg:
        rot = Rotctld(cfg["rot_host"], cfg["rot_port"])
        print(f"Antenna control enabled: rotctld at {cfg['rot_host']}:{cfg['rot_port']}")
        steps = (f"{rot_limits['az']:g} deg" if rot_limits["az"] == rot_limits["el"]
                 else f"az {rot_limits['az']:g} deg / el {rot_limits['el']:g} deg")
        print(f"Rotor moves only after {steps} of drift"
              + (f", and at most once every {rot_limits['interval']:g} s" if rot_limits["interval"] > 0 else "") + ".")
    else:
        print("No rot_host/rot_port in satellites.yaml - antenna will not be steered.")
    ts = load.timescale()

    launch_attempts = {}      # pass_key -> {"count", "last"} - crash-retry accounting
    finished_passes = set()   # pass_keys that ended (or were given up on): never relaunch
    pass_t0 = {}              # pass_key -> wall-clock time of its first launch, for the after-pass IQ check

    # which satellites may be handed --record-iq (explicit record_iq_toggle, else read from
    # the .grc), and for those with something queued whether the compiled flowgraph really
    # accepts it - see verify_record_iq
    from edit_satellite import record_iq_capable   # imported here, not at module level: this file stays loadable on its own
    iq_capable = {norad: record_iq_capable(c) for norad, c in sat_cfgs.items()}
    record_iq_ok = verify_record_iq(sat_cfgs, passes, iq_capable)

    # first look at everything queued, so a problem is seen now rather than at the pass; each pass is
    # checked again just before it launches
    print("Pre-pass check of everything queued ...")
    flagged = 0
    for norad in sorted({p["norad"] for p in passes}):
        first = next(p for p in passes if p["norad"] == norad)
        _, value = build_launch_command(sat_cfgs[norad], first, args.record_iq, iq_capable, record_iq_ok)
        n_before = flagged
        import passcheck
        secs = (first["los_dt"] - first["aos_dt"]).total_seconds() + max(lead_seconds(sat_cfgs[norad]), 600.0 if start_elevation(sat_cfgs[norad]) is not None else 0.0)
        for sev, msg in passcheck.pre_pass_problems(sat_cfgs[norad], value, secs, tles.get(norad)):
            print(f"  {'BLOCKED' if sev == 'block' else 'WARNING'}: {msg}")
            flagged += 1
    print("  all clear." if not flagged else f"  {flagged} problem(s) above - fix them before the pass, or it may not record.")

    launch_at = {}   # pass_key -> when its flowgraph may start (before the scheduled AOS for record_lead_min / record_from_elev_deg)
    active = {}   # pass_key -> {"pass", "proc", "lane"}, in the order they started
    is_tty = sys.stdout.isatty()
    last_pass_status_print = None   # throttle for the during-pass tracking line
    last_idle_status_print = None   # throttle for the "waiting for next pass" line

    print("Executor running. Ctrl-C to stop.")
    try:
        while True:
            now = datetime.now(timezone.utc)
            t = ts.now()
            crashed = False
            status_parts = []
            running = [a["pass"] for a in active.values()]
            # the rotor follows ONE pass: the leader of a pair while it runs, else whichever is running
            steer = lanes.steering_pass(running, by_ref, lane_of) if running else None

            for key in list(active):
                a = active[key]
                p, proc = a["pass"], a["proc"]
                sat_cfg = sat_cfgs[p["norad"]]
                sat = tles.get(p["norad"])
                try:
                    if proc.poll() is not None:
                        if is_tty:
                            clear_line()
                        rc = proc.returncode
                        outcome, attempt = crash_outcome(key, launch_attempts, finished_passes)
                        will_retry = outcome == "retry"
                        print(f"[{sat_cfg['name']}] flowgraph exited early \
"
                              f"(code {rc}) - check its output above. "
                              + (f"Attempt {attempt}/{MAX_LAUNCH_ATTEMPTS}; retrying in "
                                 f"{LAUNCH_RETRY_DELAY_S}s." if will_retry else
                                 f"Attempt {attempt}/{MAX_LAUNCH_ATTEMPTS}; giving up on "
                                 f"this pass - rotor/Doppler stopped for it."))
                        if notify_enabled:
                            notify("Satellite pass FAILED",
                                   f"{sat_cfg['name']} - flowgraph exited early "
                                   f"(code {rc}), attempt {attempt}/{MAX_LAUNCH_ATTEMPTS}"
                                   + ("" if will_retry else " - giving up"))
                        log_pass_event("crashed", sat_cfg, p, exit_code=rc,
                                       attempt=attempt, will_retry=will_retry)
                        del active[key]
                        if not will_retry:
                            verify_pass_iq(sat_cfg, p, a.get("record_iq"), pass_t0.get(key, time.time()), notify_enabled)
                        # only move the rotor toward the NEXT pass once we've stopped trying
                        # this one - pre-positioning away and then back on every retry would
                        # be pointless motion - and not while another pass is still running
                        if not will_retry and not active and not args.no_preposition:
                            rest_after_pass(rot, cfg, passes, tles, sat_cfgs, ts, observer, now)
                        crashed = True
                        continue

                    el_deg, az_deg = elevation_deg(sat, observer, t)
                    past_los = now >= p["los_dt"]
                    below_elev = below_min_elevation(el_deg, sat_cfg, p, now)
                    if past_los or below_elev:
                        if is_tty:
                            clear_line()
                        print(f"[{sat_cfg['name']}] LOS ({'scheduled' if past_los else 'elevation safety net'}) at {stamp()}")
                        if notify_enabled:
                            notify("Satellite pass ended", f"{sat_cfg['name']} - LOS")
                        log_pass_event("completed", sat_cfg, p,
                                       reason="scheduled" if past_los else "elevation_safety_net")
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        # this pass is over - without this, an elevation safety-net LOS (which
                        # fires BEFORE the scheduled window closes) would see the pass still
                        # "in window" and relaunch it immediately
                        finished_passes.add(key)
                        verify_pass_iq(sat_cfg, p, a.get("record_iq"), pass_t0.get(key, time.time()), notify_enabled)
                        del active[key]
                        if not active and not args.no_preposition:
                            rest_after_pass(rot, cfg, passes, tles, sat_cfgs, ts, observer, now)
                    else:
                        dop = doppler_hz(sat, observer, t, sat_cfg["freq_hz"])
                        corrected = sat_cfg["freq_hz"] + dop
                        rigs[a["lane"]].set_freq(corrected)       # this pass's own Doppler, on its own receiver
                        if p is steer and (now >= p["aos_dt"] or el_deg >= 0.0):   # an early start steers once it is above the horizon
                            maybe_update_rotor(rot, sat, observer, ts, now,
                                                az_deg, el_deg, p["los_dt"],
                                                threshold_deg=rot_limits["az"],
                                                threshold_az_deg=rot_limits["az"],
                                                threshold_el_deg=rot_limits["el"],
                                                min_interval_s=rot_limits["interval"])
                        if args.verbose:
                            remaining = format_countdown(p["los_dt"] - now)
                            role = ("" if len(running) < 2 else
                                    "  (steers the beam)" if p is steer else "  (rides along)")
                            status_parts.append(
                                f"[{sat_cfg['name']}] el={el_deg:5.1f} az={az_deg:5.1f}  "
                                f"freq={corrected:,.0f} Hz (doppler {dop:+.0f} Hz)  "
                                f"LOS in {remaining}{role}")
                except Exception as e:
                    if is_tty:
                        clear_line()
                    print(f"[{sat_cfg['name']}] ERROR during pass ({e!r}) - "
                          f"abandoning this pass rather than crashing the scheduler. "
                          f"Killing its flowgraph so it doesn't record silently forever.")
                    if notify_enabled:
                        notify("Satellite pass FAILED",
                               f"{sat_cfg['name']} - error during tracking: {e!r}")
                    log_pass_event("error", sat_cfg, p, error=repr(e))
                    # an exception in the tracking code isn't something a blind relaunch
                    # fixes - treat the pass as finished so it can't loop
                    finished_passes.add(key)
                    try:
                        proc.terminate()
                        proc.wait(timeout=10)
                    except Exception:
                        pass
                    active.pop(key, None)
                    if not active and not args.no_preposition:
                        rest_after_pass(rot, cfg, passes, tles, sat_cfgs, ts, observer, now)

            # Doppler correction above recomputes every second regardless; the rotor only moves
            # when it has drifted enough to warrant a new lead-ahead target, not on a fixed
            # cadence. Only how often the STATUS LINE gets written is throttled here (for a real
            # terminal, write_status() overwrites one line, but a terminal's scrollback can
            # still keep every \r-updated write as its own line - so throttling the writes,
            # not just the redirected-to-a-file case, avoids what looks like scrolling spam).
            if status_parts and (last_pass_status_print is None or
                                 (now - last_pass_status_print).total_seconds() >= args.status_interval):
                status = "   |   ".join(status_parts)
                if is_tty:
                    write_status(status)
                else:
                    print(status)
                last_pass_status_print = now

            if crashed:
                time.sleep(1)
                continue

            for p in passes:
                pk = pass_key(p)
                if pk not in launch_at and (p["aos_dt"] - now) <= timedelta(minutes=50) and sat_cfgs.get(p["norad"]):
                    launch_at[pk] = early_start_dt(p, sat_cfgs[p["norad"]], tles.get(p["norad"]), observer, ts)
                if in_launch_window(p, sat_cfgs.get(p["norad"]), now, launch_at.get(pk)):
                    key = pass_key(p)
                    if key in active or not launch_allowed(key, now, launch_attempts, finished_passes):
                        continue  # running, already ended, given up on, or waiting to retry
                    running = [a["pass"] for a in active.values()]
                    if running and not lanes.may_run_alongside(p, running, by_ref, lane_of):
                        continue  # overlaps something running that it wasn't paired with: waits, as ever
                    if is_tty:
                        clear_line()
                    sat_cfg = sat_cfgs[p["norad"]]
                    if refresh_tles_if_changed(tles, cfg, set(sat_cfgs), tle_state):
                        if is_tty:
                            clear_line()
                        print(f"[{sat_cfg['name']}] the TLE file changed since this executor started - re-read it.")
                    if tles.get(p["norad"]) is None:
                        # no orbit at all: tracking/Doppler would crash, so say so and skip this pass
                        if is_tty:
                            clear_line()
                        print(f"[{sat_cfg['name']}] SKIPPING this pass: no TLE for norad {p['norad']} in "
                              f"{cfg['tle_file']} (run update_tle.py, then plan_passes.py).")
                        finished_passes.add(key)
                        log_pass_event("skipped", sat_cfg, p, reason="no TLE")
                        continue
                    attempt = note_launch(key, now, launch_attempts)
                    extras = {"lane": lane_of(p)} if len(rigs) > 1 else {}
                    note = ""
                    lead = lanes.leader_of(p, by_ref, lane_of)
                    if lead is not None and any(lead is r for r in running):
                        extras["role"] = "companion"
                        note = (f" - rides along with {sat_cfgs[lead['norad']]['name']}, "
                                f"which steers the beam")
                    elif any(lanes.leader_of(r, by_ref, lane_of) is p for r in running):
                        extras["role"] = "leader"
                        note = " - now steers the beam for the pass already running"
                    if attempt == 1:
                        tr = track_text(p)
                        print(f"\n=== {stamp()}  {sat_cfg['name']} pass starting - max el "
                              f"{p.get('max_elevation_deg', '?')} deg, LOS {p['los']}" + (f", {tr}" if tr else "") + " ===")
                    early = (p["aos_dt"] - now).total_seconds()
                    print(f"[{sat_cfg['name']}] " + (f"{early / 60:.1f} min before AOS (record_lead_min)" if early > 1 else "AOS")
                          + f" - launching {sat_cfg['script']}"
                          + (f" (attempt {attempt}/{MAX_LAUNCH_ATTEMPTS})"
                             if attempt > 1 else "") + note)
                    if notify_enabled and attempt == 1:
                        notify("Satellite pass starting", f"{sat_cfg['name']} - AOS")
                    cmd, record_iq_value = build_launch_command(
                        sat_cfg, p, args.record_iq, iq_capable, record_iq_ok)
                    cmd = hold_wrapper(cmd, sat_cfg, cfg)
                    if attempt == 1 and not precheck_pass(sat_cfg, p, record_iq_value, tles.get(p["norad"]),
                                                          args.strict_precheck, notify_enabled):
                        finished_passes.add(key)      # never launched: don't keep trying for the whole window
                        log_pass_event("skipped", sat_cfg, p, reason="pre-pass check")
                        continue
                    pass_t0.setdefault(key, time.time())
                    active[key] = {"pass": p, "proc": subprocess.Popen(cmd), "lane": lane_of(p),
                                   "record_iq": record_iq_value}
                    log_pass_event("started", sat_cfg, p,
                                   record_iq=record_iq_value, attempt=attempt, **extras)
                    time.sleep(3)  # let the flowgraph come up before polling rigctld
                    break

            if not active:
                upcoming = [p for p in passes if p["aos_dt"] > now]
                if upcoming:
                    nxt = upcoming[0]
                    sat_cfg = sat_cfgs[nxt["norad"]]
                    status = (f"Next pass: {sat_cfg['name']} in "
                              f"{format_countdown(nxt['aos_dt'] - now)} "
                              f"(AOS {nxt['aos']} = {nxt['aos_dt'].astimezone().strftime('%a %H:%M')} local, max el {nxt.get('max_elevation_deg', '?')} deg"
                              + (f"; {track_text(nxt)}" if track_text(nxt) else "") + ")")
                else:
                    status = "No further approved passes in schedule.yaml."

                if is_tty:
                    write_status(status)
                elif last_idle_status_print is None or \
                        (now - last_idle_status_print).total_seconds() >= args.status_interval:
                    print(status)
                    last_idle_status_print = now

            check_stale_code()
            time.sleep(1)
    except KeyboardInterrupt:
        if is_tty:
            clear_line()
        for a in active.values():
            a["proc"].terminate()
        for a in active.values():
            try:
                a["proc"].wait(timeout=10)
            except subprocess.TimeoutExpired:
                a["proc"].kill()
        for rig in rigs.values():
            rig.stop()
        print("Stopped.")


if __name__ == "__main__":
    main()
