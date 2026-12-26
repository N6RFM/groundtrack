#!/usr/bin/env python3
"""
Offline self-test for the pass-time checks (passcheck.py), the NORAD/name matcher (satnogs_name.py) and the
overlap priority rule (plan_passes.resolve_overlaps). Touches no radio, network or station files.

    python3 test_passcheck.py
"""

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import passcheck
import satnogs_name

failures = []


def expect(label, got, want):
    ok = got == want
    print(f"[ {'ok' if ok else 'FAIL'} ] {label}" + ("" if ok else f"  got {got!r}, wanted {want!r}"))
    if not ok:
        failures.append(label)


GRC = """blocks:
- name: sink
  id: gr_filerepeater_n6rfm_AdvFileSink
  parameters:
    basedir: {d}
    basefile: demo
    recordOnStart: {rec}
    sampleRate: '50000'
"""


def make(d, rec="bool(record_iq)", frozen=False):
    open(os.path.join(d, "demo.grc"), "w").write(GRC.format(d=os.path.join(d, "iq"), rec=rec))
    arg = "False" if frozen else "record_iq"
    open(os.path.join(d, "demo.py"), "w").write(
        f"x = None\nrecord_iq = 1\nx = foo.AdvFileSink(a, b, c, d, e, f, g, h, {arg}, i)\n")
    return {"name": "DEMO", "script": os.path.join(d, "demo.py")}


with tempfile.TemporaryDirectory() as d:
    cfg = make(d)
    info = passcheck.sink_info(os.path.join(d, "demo.grc"))
    expect("sink_info reads the folder", info["basedir"], os.path.join(d, "iq"))
    expect("sink_info reads the sample rate", info["sample_rate"], 50000.0)
    expect("a healthy pass has no problems", passcheck.pre_pass_problems(cfg, True, 360), [])
    expect("recording off: nothing to check", passcheck.pre_pass_problems(cfg, False, 360), [])
    frozen = make(d, frozen=True)
    probs = passcheck.pre_pass_problems(frozen, True, 360)
    expect("frozen Record On Start is reported", [s for s, m in probs if "frozen" in m], ["warn"])
    expect("...but not when recording is off", passcheck.pre_pass_problems(frozen, False, 360), [])
    expect("missing script blocks the pass",
           passcheck.pre_pass_problems({"name": "X", "script": os.path.join(d, "nope.py")}, True, 60)[0][0], "block")

    cfg = make(d)
    t0 = time.time()
    expect("no file written = MISSING", passcheck.verify_iq(cfg, True, t0, t0 + 360)["status"], "MISSING")
    expect("recording off = SKIPPED", passcheck.verify_iq(cfg, False, t0, t0 + 360)["status"], "SKIPPED")
    iq = os.path.join(d, "iq")
    open(os.path.join(iq, "wrongname_50000SPS_1Hz_x.iq"), "wb").write(b"\0" * 1000)
    expect("tiny file = SHORT (any file name)", passcheck.verify_iq(cfg, True, t0, t0 + 360)["status"], "SHORT")
    with open(os.path.join(iq, "big.iq"), "wb") as f:
        f.truncate(144_000_000)
    expect("full-size file = OK", passcheck.verify_iq(cfg, True, t0, t0 + 360)["status"], "OK")
    old = os.path.join(iq, "yesterday.iq")
    open(old, "wb").write(b"\0" * 10)
    os.utime(old, (t0 - 86400, t0 - 86400))
    expect("old files are not counted", len(passcheck.verify_iq(cfg, True, t0, t0 + 360)["files"]), 2)
    # an Advanced File Sink set to a 16- or 8-bit integer type writes .sc16 / .sc8, not .iq
    d2 = tempfile.mkdtemp(); cfg2 = make(d2); iq2 = os.path.join(d2, "iq"); os.makedirs(iq2, exist_ok=True); t2 = time.time()
    expect("sc16 test: nothing written yet = MISSING", passcheck.verify_iq(cfg2, True, t2, t2 + 360)["status"], "MISSING")
    with open(os.path.join(iq2, "oceansat3_2500000SPS_465988000Hz_2026_12_23_T13-05-31.sc16"), "wb") as f:
        f.truncate(144_000_000)
    r2 = passcheck.verify_iq(cfg2, True, t2, t2 + 360)
    expect("a .sc16 recording is found (not MISSING)", (r2["status"], len(r2["files"])), ("OK", 1))
    d3 = tempfile.mkdtemp(); cfg3 = make(d3); os.makedirs(os.path.join(d3, "iq"), exist_ok=True)
    with open(os.path.join(d3, "iq", "x.sc8"), "wb") as f:
        f.truncate(144_000_000)
    expect("a .sc8 recording is found too", passcheck.verify_iq(cfg3, True, time.time() - 5, time.time() + 355)["status"], "OK")
    d4 = tempfile.mkdtemp(); cfg4 = make(d4); iq4 = os.path.join(d4, "iq"); os.makedirs(iq4, exist_ok=True)
    open(os.path.join(iq4, "README.txt"), "w").write("notes written during the pass")
    open(os.path.join(iq4, "decoder.py"), "w").write("x = 1")
    expect("notes and scripts in the folder are not recordings", passcheck.verify_iq(cfg4, True, time.time() - 5, time.time() + 355)["status"], "MISSING")
    with open(os.path.join(iq4, "sat_2500000SPS_465988000Hz_2026_12_23_T13-05-31.newformat"), "wb") as f:
        f.truncate(144_000_000)
    expect("any extension counts when the sink's own naming is there", passcheck.verify_iq(cfg4, True, time.time() - 5, time.time() + 355)["status"], "OK")

for mine, theirs, want in [("GEOSCAN-1", ["Geoscan-Edelveis"], True), ("BEE-1012", ["BEE-1012"], True),
                           ("BEE-1012", ["Protostar"], False), ("ERMINAZ-2V", ["ErminazV"], True),
                           ("JAMX01", ["BY70-4"], False), ("astru_ssdv", ["ASRTU-SSDV", "asrtussdv"], False),
                           ("ASRTU-1_beam_SSDV", ["ASRTU-SSDV"], True)]:
    expect(f"name match {mine!r} vs {theirs}", satnogs_name.names_match(mine, theirs), want)

import plan_passes


def mk(name, norad, aos, los):
    return {"name": name, "norad": norad, "aos": aos, "los": los, "max_elevation_deg": 40, "approved": True}


a = mk("LOW", 1, "2026-01-01T10:00:00Z", "2026-01-01T10:10:00Z")
b = mk("HIGH", 2, "2026-01-01T10:05:00Z", "2026-01-01T10:15:00Z")
plan_passes.resolve_overlaps([a, b], False, lambda p: 4531, lambda p: {1: 0, 2: 5}[p["norad"]])
expect("higher priority keeps the overlap", (a["approved"], b["approved"]), (False, True))
a = mk("LOW", 1, "2026-01-01T10:00:00Z", "2026-01-01T10:10:00Z")
b = mk("SAME", 2, "2026-01-01T10:05:00Z", "2026-01-01T10:15:00Z")
plan_passes.resolve_overlaps([a, b], False, lambda p: 4531, lambda p: 0)
expect("equal priority still needs a choice (both stay)", (a["approved"], b["approved"]), (True, True))
a = mk("LOW", 1, "2026-01-01T10:00:00Z", "2026-01-01T10:10:00Z")
b = mk("HIGH", 2, "2026-01-01T10:05:00Z", "2026-01-01T10:15:00Z")
plan_passes.resolve_overlaps([a, b], False, lambda p: {1: 4531, 2: 4532}[p["norad"]], lambda p: {1: 0, 2: 5}[p["norad"]])
expect("different receivers are never settled by priority", (a["approved"], b["approved"]), (True, True))

# ---- pass details: direction, rise/peak/set compass (passinfo.py, plan_passes.pass_details) ----
import passinfo
expect("compass N", passinfo.compass(0), "N")
expect("compass wraps", passinfo.compass(359), "N")
expect("compass ESE", passinfo.compass(112), "ESE")
expect("track text", passinfo.track_text({"direction": "ascending", "aos_az": 135, "max_az": 82, "los_az": 40}),
       "ASC  SE 135 > E 82 > NE 40")
expect("old schedule entries give no track text", passinfo.track_text({"norad": 1}), "")

from skyfield.api import EarthSatellite, load, wgs84
_ts = load.timescale()
_iss = EarthSatellite("1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9990",
                      "2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.50000000 99999", "ISS", _ts)
_obs = wgs84.latlon(41.7167, -71.4281, 20)
_n = _wrong = 0
for _aos, _los, _mx, _ha, _hl, _d in plan_passes.find_passes(_iss, _obs, _ts.utc(2024, 1, 2), _ts.utc(2024, 1, 3), 10):
    _n += 1
    _lat = lambda t: _iss.at(t).subpoint().latitude.degrees
    _wrong += _d["direction"] != ("ascending" if _lat(_los) > _lat(_aos) else "descending")
    _wrong += not all(0 <= _d[k] <= 360 for k in ("aos_az", "max_az", "los_az"))
expect("pass details: found passes", _n > 0, True)
expect("pass details: direction matches the latitude change, azimuths in range", _wrong, 0)
_lo = [x[2] for x in plan_passes.find_passes(_iss, _obs, _ts.utc(2024, 1, 1), _ts.utc(2024, 1, 4), 10)]
_hi = [x[2] for x in plan_passes.find_passes(_iss, _obs, _ts.utc(2024, 1, 1), _ts.utc(2024, 1, 4), 30)]
expect("min elevation: a higher floor keeps only the high passes (and drops some)",
       (len(_hi) < len(_lo), all(m >= 29.9 for m in _hi), _hi != []), (True, True, True))

# --- status.py ---
import status
from datetime import datetime, timedelta, timezone
expect("status: human 25 min", status.human(timedelta(minutes=25)), "25m")
expect("status: human 3h05", status.human(timedelta(hours=3, minutes=5)), "3h 05m")
expect("status: human 2 days", status.human(timedelta(days=2, hours=4)), "2d 4h")
_td = tempfile.mkdtemp()
_tp = os.path.join(_td, "t.txt")
open(_tp, "w").write("ISS\n1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9990\n2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.50000000 99999\n")
_ep = status.tle_epochs(_tp)
expect("status: TLE epoch read", _ep.get(25544), datetime(2024, 1, 1, 12, tzinfo=timezone.utc))
expect("status: unreadable TLE file gives {}", status.tle_epochs(os.path.join(_td, "none")), {})
_lp = os.path.join(_td, "log.jsonl")
_a = datetime.now(timezone.utc) - timedelta(hours=2)
with open(_lp, "w") as _f:
    for _e, _x in (("started", {}), ("completed", {}), ("iq_check", {"status": "SHORT", "note": "tiny"})):
        _f.write(json.dumps({"event": _e, "satellite": "S", "norad": 1, "aos": _a.isoformat(),
                             "los": (_a + timedelta(minutes=8)).isoformat(), "timestamp": _a.isoformat(), **_x}) + "\n")
_c = status.correlate_log(_lp, datetime.now(timezone.utc) - timedelta(hours=24))
expect("status: log merged to one pass", len(_c), 1)
expect("status: outcome and IQ result merged", (_c[0]["outcome"], _c[0]["iq"]), ("completed", "SHORT"))
expect("status: old passes excluded", status.correlate_log(_lp, datetime.now(timezone.utc) - timedelta(minutes=30)), [])

# --- schedule_sync.py: editing a satellite keeps the queue in step ---
import schedule_sync
import yaml as _y
from tle_number import _checksum as _cs
_cwd = os.getcwd()
_sd = tempfile.mkdtemp()
os.chdir(_sd)
os.makedirs("tle")
_now = datetime.now(timezone.utc)
_l1 = "1 25544U 98067A   %02d%012.8f  .00016717  00000-0  10270-3 0  999" % (_now.year % 100, _now.timetuple().tm_yday + (_now.hour + _now.minute / 60) / 24)
open("tle/a.txt", "w").write("ISS\n" + _l1 + _cs(_l1) + "\n2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.50000000 99999\n")
_f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
def _cfg(**iss):
    _y.safe_dump({"ground_station": {"lat": 41.7, "lon": -71.4, "alt_m": 20}, "tle_file": "tle/a.txt", "rig_port": 4531,
                  "satellites": [dict({"name": "ISS", "norad": 25544, "freq_hz": 1, "script": "x.py", "min_elev_deg": 10}, **iss),
                                 {"name": "OTHER", "norad": 99999, "freq_hz": 1, "script": "y.py", "min_elev_deg": 10}]},
                 open("satellites.yaml", "w"))
def _sched():
    return _y.safe_load(open("schedule.yaml"))["passes"]
_keep = {"name": "OTHER", "norad": 99999, "aos": _f(_now + timedelta(hours=2)), "los": _f(_now + timedelta(hours=2, minutes=9)),
         "max_elevation_deg": 40.0, "approved": True}
_stale = {"name": "ISS", "norad": 11111, "aos": _f(_now + timedelta(hours=1)), "los": _f(_now + timedelta(hours=1, minutes=9)),
          "max_elevation_deg": 30.0, "approved": True}
_rider = dict(_keep, aos=_f(_now + timedelta(hours=5)), los=_f(_now + timedelta(hours=5, minutes=9)),
              rides_with="11111@" + _stale["aos"])
_cfg()
expect("sync: no schedule.yaml, nothing to do", schedule_sync.sync({25544}), "")
_y.safe_dump({"passes": [_stale, _keep, _rider]}, open("schedule.yaml", "w"), sort_keys=False)
_msg = schedule_sync.sync({25544, 11111})
_p = _sched()
expect("sync: stale NORAD's passes removed", [x for x in _p if x["norad"] == 11111], [])
expect("sync: the changed satellite's passes are planned", len([x for x in _p if x["norad"] == 25544]) > 0, True)
expect("sync: new passes approved with track details", all(x["approved"] and "direction" in x for x in _p if x["norad"] == 25544), True)
expect("sync: an unrelated satellite's pass is untouched", [x for x in _p if x["norad"] == 99999 and x["aos"] == _keep["aos"]], [_keep])
expect("sync: a rider whose leader vanished is freed", [x.get("rides_with") for x in _p if x["norad"] == 99999 and x["aos"] == _rider["aos"]], [None])
expect("sync: queue stays sorted", [x["aos"] for x in _p], sorted(x["aos"] for x in _p))
expect("sync: reports what it did", "new pass" in _msg and "removed" in _msg, True)
_cfg(enabled=False)
schedule_sync.sync({25544})
expect("sync: disabling a satellite drops its passes", [x for x in _sched() if x["norad"] == 25544], [])
expect("sync: nothing to change gives no output", schedule_sync.sync({25544}), "")

# --- changing a priority re-decides the overlaps already in the queue ---
_cfg()
_y.safe_dump({"ground_station": {"lat": 41.7, "lon": -71.4, "alt_m": 20}, "tle_file": "tle/a.txt", "rig_port": 4531,
              "satellites": [{"name": "A", "norad": 1, "freq_hz": 1, "script": "x.py", "min_elev_deg": 10, "priority": 5},
                             {"name": "B", "norad": 2, "freq_hz": 1, "script": "y.py", "min_elev_deg": 10},
                             {"name": "C", "norad": 3, "freq_hz": 1, "script": "z.py", "min_elev_deg": 10}]},
             open("satellites.yaml", "w"))
_t = lambda m: _f(_now + timedelta(minutes=m))
_pa = {"name": "A", "norad": 1, "aos": _t(60), "los": _t(70), "max_elevation_deg": 30.0, "approved": True}
_pb = {"name": "B", "norad": 2, "aos": _t(62), "los": _t(72), "max_elevation_deg": 30.0, "approved": False}   # kept out by A
_pc = {"name": "C", "norad": 3, "aos": _t(200), "los": _t(210), "max_elevation_deg": 30.0, "approved": True}
_y.safe_dump({"passes": [_pa, _pb, _pc]}, open("schedule.yaml", "w"), sort_keys=False)
expect("priority: nothing changes when the order stays the same", schedule_sync.sync_priority(1), "")
_cfg_text = _y.safe_load(open("satellites.yaml"))
_cfg_text["satellites"][0]["priority"] = 0
_cfg_text["satellites"][1]["priority"] = 9
_y.safe_dump(_cfg_text, open("satellites.yaml", "w"))
_msg = schedule_sync.sync_priority(2)
_p = {x["name"]: x["approved"] for x in _sched()}
expect("priority: the satellite now ranked higher wins its overlap", (_p["A"], _p["B"]), (False, True))
expect("priority: an unrelated pass is untouched", _p["C"], True)
expect("priority: the change is reported", "now skipped" in _msg and "now recorded" in _msg, True)
_cfg_text["satellites"][1]["priority"] = 0
_cfg_text["satellites"][0]["priority"] = 5
_y.safe_dump(_cfg_text, open("satellites.yaml", "w"))
schedule_sync.sync_priority(1)
_p = {x["name"]: x["approved"] for x in _sched()}
expect("priority: and back again", (_p["A"], _p["B"]), (True, False))
os.chdir(_cwd)

# --- custom_tle_file mistakes are named, not silently skipped ---
import tle_util
_cp = os.path.join(_td, "custom_check.txt")
_good = ("1 A0933U 26227BC  26294.33285765  .00002926  00000-0  14934-3 0  9999",
         "2 A0933  97.4439   3.5146 0003668  96.4367 263.7284 15.17492450  2978")
def _custom(name, l1, l2):
    open(_cp, "w").write(f"{name}\n{l1}\n{l2}\n")
    return tle_util.custom_problems(_cp, [("UTNH-Sat", 100993), ("OSSIE-D", 100933)])
expect("custom: a correct entry for a configured satellite has no problems", _custom("OSSIE-D", *_good), [])
_m = _custom("UTNH-Sat", *_good)
expect("custom: name vs number mismatch is named (the swapped-digits case)", len(_m) == 1 and "UTNH-Sat is configured as 100993" in _m[0] and "swapped" in _m[0], True)
_m = _custom("SOMETHING", *_good[:1], _good[1])
expect("custom: matches nothing configured", _custom("OSSIE-D", *_good) == [] and
       len(tle_util.custom_problems(_cp, [("OTHER", 5)])) == 1, True)
_six1 = "1 100933U 26227BC  26294.33285765  .00002926  00000-0  14934-3 0  9999"
_six2 = "2 100933  97.4439   3.5146 0003668  96.4367 263.7284 15.17492450  2978"
_m = _custom("OSSIE-D", _six1, _six2)
expect("custom: six-digit catalog number is explained", len(_m) == 1 and "six digits" in _m[0] and "A0933" in _m[0], True)
_f1, _f2 = tle_util.fix_six_digit(_six1, _six2)
expect("custom: six-digit lines are repaired to Alpha-5 with good checksums", (_f1, _f2), _good)
open(_cp, "w").write(f"OSSIE-D\n{_six1}\n{_six2}\n")
expect("custom: read_tles now reads six-digit lines correctly",
       list(tle_util.read_tles(_cp, {100933}, load.timescale())), [100933])
_m = _custom("OSSIE-D", _good[0][:-1] + "0", _good[1])
expect("custom: bad checksum is named", any("checksum" in x for x in _m), True)
_m = _custom("OSSIE-D", _good[0].replace("  ", " "), _good[1])
expect("custom: lost spaces are named", any("characters" in x for x in _m), True)

# --- NORAD typed the way a TLE writes it ---
from tle_number import parse_norad
expect("norad: plain digits", parse_norad("100933"), 100933)
expect("norad: Alpha-5 form A0933", parse_norad("A0933"), 100933)
expect("norad: lower case and spaces", parse_norad(" a0933 "), 100933)
expect("norad: B1234", parse_norad("B1234"), 111234)
_bad = 0
for _x in ("A09", "I0000", "xyz", ""):
    try:
        parse_norad(_x)
    except ValueError:
        _bad += 1
expect("norad: nonsense is rejected", _bad, 4)
import satnogs_name
_orig = satnogs_name.lookup
satnogs_name.lookup = lambda n, **k: {"found": False, "names": [], "follow": None, "status": ""}
expect("satnogs: unknown number without a TLE still warns", satnogs_name.problem("X", 100933) is not None, True)
expect("satnogs: unknown number with a TLE on file does not warn", satnogs_name.problem("X", 100933, have_tle=True), None)
satnogs_name.lookup = _orig

# --- timestamps printed at AOS and LOS ---
from passinfo import stamp
_s = stamp(datetime(2026, 10, 25, 3, 44, 58, tzinfo=timezone.utc))
expect("stamp: shows UTC", _s.endswith("(03:44:58Z)"), True)
expect("stamp: local time first, with a zone name", _s[:2] == "20" and _s.count(":") >= 4, True)

# --- status.collect / dashboard ---
import json as _json, yaml as _yaml, dashboard
_sd = tempfile.mkdtemp()
_nowd = datetime.now(timezone.utc)
_iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
with open(os.path.join(_sd, "satellites.yaml"), "w") as _f:
    _yaml.safe_dump({"satellites": []}, _f)
with open(os.path.join(_sd, "schedule.yaml"), "w") as _f:
    _yaml.safe_dump({"passes": [
        {"name": "AAA", "norad": 1, "approved": True, "aos": _iso(_nowd + timedelta(minutes=20)),
         "los": _iso(_nowd + timedelta(minutes=30)), "max_elevation_deg": 40},
        {"name": "BBB", "norad": 2, "approved": False, "aos": _iso(_nowd + timedelta(minutes=50)),
         "los": _iso(_nowd + timedelta(minutes=60)), "max_elevation_deg": 40}]}, _f)
_d = status.collect("x", "Test", _sd, 24, _nowd)
expect("collect: next pass is the approved one", _d["next"]["name"], "AAA")
expect("collect: unapproved passes not queued", len(_d["upcoming"]), 1)
expect("collect: queue ending soon is a problem", any("queue ends" in p for p in _d["problems"]), True)
expect("collect: soon + not running is a problem", any("not running" in p for p in _d["problems"]), True)
expect("collect: result is JSON-safe", bool(_json.dumps(_d)), True)
expect("collect: no satellites.yaml -> not configured", status.collect("y", "T", tempfile.mkdtemp(), 24, _nowd)["configured"], False)
expect("dashboard: page refreshes itself", "setInterval(load,30000)" in dashboard.PAGE, True)
expect("dashboard: binds localhost only", "127.0.0.1" in open("dashboard.py").read() and "0.0.0.0" not in open("dashboard.py").read(), True)

# --- site name and grid square on the dashboard ---
expect("grid: Boston is FN42", status.maidenhead(42.36, -71.06)[:4], "FN42")
expect("grid: London is IO91wm", status.maidenhead(51.5, -0.12), "IO91wm")
expect("grid: bad input gives empty", status.maidenhead(None, 5), "")
expect("grid: no lat/lon fields in the page data", '"lat"' not in _json.dumps(dashboard.snapshot()) and '"lon"' not in _json.dumps(dashboard.snapshot()), True)
expect("dashboard: snapshot carries a site name", bool(dashboard.snapshot()["site"]), True)

# --- clean_iq.py never touches a recording in progress ---
import clean_iq
_cd = tempfile.mkdtemp()
_nowc = time.time()
def _mk(name, age_h, data=b"x" * 10):
    p = os.path.join(_cd, name)
    open(p, "wb").write(data)
    os.utime(p, (_nowc - age_h * 3600, _nowc - age_h * 3600))
    return p
_mk("old.iq", 48)
_mk("young.iq", 2)
_mk("recent.iq", 0.05)
_mk("old.kss", 48)
_busy = _mk("busy_old.iq", 48)
_h = open(_busy, "rb")
_go, _keep = clean_iq.candidates([_cd], 24, 15, _nowc)
expect("clean_iq: only the old idle .iq is a candidate", [os.path.basename(p) for p, _, _ in _go], ["old.iq"])
_why = {os.path.basename(p): w for p, _, w in _keep}
expect("clean_iq: a file still open is kept", _why.get("busy_old.iq"), clean_iq.SKIP_OPEN)
expect("clean_iq: a file written in the last 15 min is kept", _why.get("recent.iq", "").startswith("written"), True)
expect("clean_iq: a file under 24 h is kept", _why.get("young.iq", "").startswith("newer"), True)
expect("clean_iq: other file types are ignored", "old.kss" in _why, False)
_h.close()

# --- clearing pass warnings ---
_ad = tempfile.mkdtemp()
_na = datetime.now(timezone.utc)
_ai = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S+00:00")
with open(os.path.join(_ad, "satellites.yaml"), "w") as _f:
    _yaml.safe_dump({"satellites": []}, _f)
with open(os.path.join(_ad, "schedule.yaml"), "w") as _f:
    _yaml.safe_dump({"passes": [{"name": "Z", "norad": 9, "approved": True, "aos": _ai(_na + timedelta(hours=5)),
                                  "los": _ai(_na + timedelta(hours=5, minutes=9)), "max_elevation_deg": 40}]}, _f)
_aos, _los = _na - timedelta(hours=2), _na - timedelta(hours=2) + timedelta(minutes=9)
with open(os.path.join(_ad, "pass_log.jsonl"), "w") as _f:
    for _ev in ({"event": "started"}, {"event": "completed", "reason": "scheduled"},
                {"event": "iq_check", "status": "MISSING", "note": "no IQ file"}):
        _f.write(_json.dumps({"timestamp": _ai(_los), "satellite": "SATX", "norad": 7, "aos": _ai(_aos), "los": _ai(_los), **_ev}) + "\n")
_c1 = status.collect("t", "T", _ad, 24, _na)
expect("clear: a missing-IQ pass is a problem", any("did not record" in p for p in _c1["problems"]), True)
_done = status.clear_warnings(_ad, 24, _na)
expect("clear: reports what it cleared", [(s_, m_) for s_, _, m_ in _done], [("SATX", "IQ MISSING")])
_c2 = status.collect("t", "T", _ad, 24, _na)
expect("clear: no longer a problem", any("did not record" in p for p in _c2["problems"]), False)
expect("clear: still listed, marked cleared", _c2["recent"][0]["mark"].startswith("cleared"), True)
expect("clear: clearing twice does nothing", status.clear_warnings(_ad, 24, _na), [])
expect("clear: the pass log is untouched", sum(1 for _ in open(os.path.join(_ad, "pass_log.jsonl"))), 3)

# --- share_satellite.py: bundles between stations with different SDR serials ---
import share_satellite as shs, zipfile as _zf
_GRC = """blocks:
- name: src
  id: osmosdr_source
  parameters:
    args: driver=airspy,soapy=0,serial=AAAA1111
    freq: '437500000'
- name: sock
  id: network_socket_pdu
  parameters:
    port: '9101'
"""
def _station(serial, extra_sats=()):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "flowgraphs"))
    with open(os.path.join(d, "satellites.yaml"), "w") as f:
        _yaml.safe_dump({"custom_tle_file": "custom.txt", "satellites": list(extra_sats)}, f, sort_keys=False)
    with open(os.path.join(d, "sdr.local.yaml"), "w") as f:
        f.write(f"airspy: driver=airspy,soapy=1,serial={serial}\n")
    return d
_A = _station("AAAA1111", [{"name": "GB-SAT", "norad": 100933, "freq_hz": 437500000, "script": "flowgraphs/gbsat.py",
                            "min_elev_deg": 15, "producer_port": 9101, "consumer_port": 8101, "enabled": True, "priority": 5}])
open(os.path.join(_A, "flowgraphs", "gbsat.grc"), "w").write(_GRC + "- name: p\n  parameters:\n    note: /home/someone/decoder.py\n")
_l1 = "1 A0933U 26227BC  26294.33333333  .00000000  00000-0  00000-0 0  9990"
open(os.path.join(_A, "custom.txt"), "w").write("UTNH\n" + _l1 + "\n2 A0933  97.4400 100.0000 0010000  90.0000 270.0000 15.00000000    10\n")
_bundle = os.path.join(tempfile.mkdtemp(), "x.gtsat")
_man = shs.export_bundle(_A, ["gb-sat"], _bundle, "helix")
_txt = _zf.ZipFile(_bundle).read("grc/gbsat.grc").decode()
expect("share: export strips the SDR serial", "AAAA1111" in _txt, False)
expect("share: export drops enabled/priority/script", [k for k in ("enabled", "priority", "script") if k in _man["satellites"][0]["entry"]], [])
expect("share: export warns about a /home path", any("/home/" in w for w in _man["warnings"]), True)
expect("share: export carries no host or coordinate fields", "lat" not in _json.dumps(_man) and "hostname" not in _json.dumps(_man), True)
_B = _station("BBBB2222", [{"name": "Other", "norad": 1, "freq_hz": 1, "script": "flowgraphs/other.py",
                            "producer_port": 9101, "consumer_port": 8101, "enabled": True}])
_msgs = []
_res = shs.import_bundle(_B, _bundle, lambda w, n: "skip", compile_grc=False, say=_msgs.append)
expect("share: imported", _res, [("GB-SAT", "imported")])
_cb = _yaml.safe_load(open(os.path.join(_B, "satellites.yaml")))
_new = [s for s in _cb["satellites"] if s["name"] == "GB-SAT"][0]
expect("share: arrives disabled with its own script path", (_new["enabled"], _new["script"]), (False, "flowgraphs/gbsat.py"))
_gtxt = open(os.path.join(_B, "flowgraphs", "gbsat.grc")).read()
expect("share: this station's serial and soapy setting are used", "serial=BBBB2222" in _gtxt and "soapy=1" in _gtxt, True)
expect("share: the other computer's serial is not present", "AAAA1111" in _gtxt, False)
expect("share: clashing relay ports renumbered in entry and flowgraph", (_new["producer_port"], "'9102'" in _gtxt), (9102, True))
expect("share: custom TLE added to this station", shs.parse_tles(os.path.join(_B, "custom.txt")).get(100933, [""])[0], "UTNH")
_res2 = shs.import_bundle(_B, _bundle, lambda w, n: "skip", compile_grc=False, say=_msgs.append)
expect("share: a second import skips, never overwrites", _res2, [("GB-SAT", "skipped")])
_C = _station("CCCC3333")  # station with no sdr entry for airspy
os.remove(os.path.join(_C, "sdr.local.yaml"))
_m3 = []
shs.import_bundle(_C, _bundle, lambda w, n: "skip", compile_grc=False, say=_m3.append)
expect("share: no local SDR entry -> told to run set_sdr.py", any("set_sdr.py" in m for m in _m3), True)
_res3 = shs.import_bundle(_B, _bundle, lambda w, n: "replace", compile_grc=False, say=_msgs.append)
_cb2 = _yaml.safe_load(open(os.path.join(_B, "satellites.yaml")))
_rep = [s for s in _cb2["satellites"] if s["name"] == "GB-SAT"][0]
expect("share: replace works and keeps the local disabled state", (_res3, _rep["enabled"]), ([("GB-SAT", "replaced")], False))
expect("share: replace leaves a .bak copy", any(".bak-" in n for n in os.listdir(os.path.join(_B, "flowgraphs"))), True)
try:
    shs.read_bundle(os.path.join(_B, "satellites.yaml"))
    _ok = False
except shs.ShareError:
    _ok = True
expect("share: a non-bundle file is refused with a plain message", _ok, True)

# --- backup_state.py: save, skip unchanged, restore, other-computer files ---
import backup_state as bk
import socket as _socket
_R = tempfile.mkdtemp()
os.makedirs(os.path.join(_R, "helix", "flowgraphs")); os.makedirs(os.path.join(_R, "tle"))
for _rel, _txt in (("radios.yaml", "stations:\n  helix:\n    dir: helix\n"), ("sdr.local.yaml", "airspy: a\n"),
                   ("computer.local.yaml", "stations: [helix]\n"), ("helix/satellites.yaml", "satellites: []\n"),
                   ("helix/flowgraphs/x.grc", "grc1"), ("helix/flowgraphs/x.py", "compiled"), ("helix/big.iq", "iq"),
                   ("tle/custom.txt", "tle"), ("tle/.gitkeep", "")):
    open(os.path.join(_R, _rel), "w").write(_txt)
_names = bk.collect_files(_R)
expect("backup: saves settings, flowgraph .grc and tle; not compiled .py, IQ or .gitkeep",
       _names, ["computer.local.yaml", "helix/flowgraphs/x.grc", "helix/satellites.yaml", "radios.yaml", "sdr.local.yaml", "tle/custom.txt"])
_D = os.path.join(_R, "bk")
_p1, _w1 = bk.make_backup(_R, _D, 3, say=lambda *_: None)
expect("backup: first backup is written, owner-only", (_p1 is not None, oct(os.stat(_p1).st_mode & 0o777)), (True, "0o600"))
_p2, _w2 = bk.make_backup(_R, _D, 3, say=lambda *_: None)
expect("backup: an identical second run is skipped", _p2, None)
open(os.path.join(_R, "helix/satellites.yaml"), "w").write("satellites: [a]\n")
time.sleep(1.1)
_p3, _ = bk.make_backup(_R, _D, 3, say=lambda *_: None)
expect("backup: a change makes a new backup", (_p3 is not None, len(bk.archives(_D))), (True, 2))
os.remove(os.path.join(_R, "helix/flowgraphs/x.grc")); open(os.path.join(_R, "helix/satellites.yaml"), "w").write("broken")
_m, _other, _plan = bk.plan_restore(_R, _p3, False)
expect("backup: restore plan finds the lost flowgraph and the edited file",
       sorted((r, a) for r, a in _plan if a != "same"), [("helix/flowgraphs/x.grc", "new"), ("helix/satellites.yaml", "changed")])
bk.restore(_R, _p3, False, False, say=lambda *_: None)
expect("backup: restore without --yes changes nothing", os.path.exists(os.path.join(_R, "helix/flowgraphs/x.grc")), False)
bk.restore(_R, _p3, True, False, say=lambda *_: None)
expect("backup: restore --yes brings files back and keeps a .bak of the replaced one",
       (open(os.path.join(_R, "helix/flowgraphs/x.grc")).read(), any(".bak-" in n for n in os.listdir(os.path.join(_R, "helix")))), ("grc1", True))
_z = os.path.join(_R, "evil.zip")
import zipfile as _zf
with _zf.ZipFile(_z, "w") as _w:
    _w.writestr(bk.MANIFEST, json.dumps({"format": 1, "host": "other", "created": "x", "digest": "d", "files": ["../escape.txt", "sdr.local.yaml", "radios.yaml"]}))
    _w.writestr("../escape.txt", "x"); _w.writestr("sdr.local.yaml", "airspy: OTHER\n"); _w.writestr("radios.yaml", "stations:\n  helix:\n    dir: helix\n")
_m, _other, _plan = bk.plan_restore(_R, _z, False)
expect("backup: path escapes and the other computer's sdr.local.yaml are skipped",
       (_other, dict(_plan)["../escape.txt"], dict(_plan)["sdr.local.yaml"], dict(_plan)["radios.yaml"]), (True, "skipped", "skipped", "same"))
for _i in range(4):
    time.sleep(1.1); open(os.path.join(_R, "tle/custom.txt"), "w").write(f"t{_i}"); bk.make_backup(_R, _D, 3, say=lambda *_: None)
expect("backup: only the newest --keep are kept", len(bk.archives(_D)), 3)
bk.save_local(_R, keep=7, scp="u@h:d/")
expect("backup: settings are saved to backup.local.yaml", (bk.load_local(_R).get("keep"), bk.load_local(_R).get("scp")), (7, "u@h:d/"))
bk.save_local(_R, scp="", keep=0)
expect("backup: an empty value removes a setting", bk.load_local(_R), {})

# --- rotor tracking limits: per-axis step, minimum time between commands, settings file edits ---
import run_passes
import rotor_settings as rs


class _FakeRot:
    """Stands in for Rotctld: instantly at wherever it was last told to go."""
    def __init__(self):
        self.last, self.last_track_t, self.sent = None, None, []

    def get_pos(self):
        return self.last

    def point(self, az, el):
        self.last = (az, el)
        self.sent.append((az, el))


def _fly(**limits):
    """One ISS pass, one tick a second; -> (commands sent, seconds at which they were sent)."""
    _p = next(iter(plan_passes.find_passes(_iss, _obs, _ts.utc(2024, 1, 2), _ts.utc(2024, 1, 3), 10)))
    _a, _l = _p[0].utc_datetime(), _p[1].utc_datetime()
    _rot, _when, _sec = _FakeRot(), [], 0
    _now = _a
    while _now < _l:
        _el, _az = run_passes.elevation_deg(_iss, _obs, _ts.from_datetime(_now))
        _before = len(_rot.sent)
        run_passes.maybe_update_rotor(_rot, _iss, _obs, _ts, _now, _az, _el, _l, now_mono=1000.0 + _sec, **limits)
        if len(_rot.sent) > _before:
            _when.append(_sec)
        _now += timedelta(seconds=1)
        _sec += 1
    return _rot.sent, _when


_base, _bw = _fly(threshold_deg=5.0)
_slow, _sw = _fly(threshold_deg=5.0, min_interval_s=90.0)
expect("rotor: tracking a whole pass sends commands at all", len(_base) > 3, True)
expect("rotor: a 90 s minimum never lets two commands closer than 90 s",
       all(b - a >= 90 for a, b in zip(_sw, _sw[1:])), True)
expect("rotor: a minimum time means fewer commands, never more", len(_slow) < len(_base), True)
_bigaz, _ = _fly(threshold_deg=5.0, threshold_az_deg=15.0, threshold_el_deg=5.0)
expect("rotor: a bigger azimuth step alone means fewer commands", len(_bigaz) < len(_base), True)
_bigel, _ = _fly(threshold_deg=5.0, threshold_az_deg=5.0, threshold_el_deg=15.0)
expect("rotor: a bigger elevation step alone means fewer commands", len(_bigel) <= len(_base), True)
_big, _ = _fly(threshold_deg=20.0)
expect("rotor: a bigger step sends fewer commands", len(_big) < len(_base), True)
_fr = _FakeRot()
_fr.last_track_t = 1000.0
run_passes.maybe_update_rotor(_fr, _iss, _obs, _ts, datetime(2024, 1, 2, 12, tzinfo=timezone.utc), 10.0, 20.0,
                              datetime(2024, 1, 2, 12, 10, tzinfo=timezone.utc), min_interval_s=5.0, now_mono=1002.0)
expect("rotor: inside the minimum time nothing is sent, even with no known position", _fr.sent, [])

expect("rotor settings: defaults are 5 degrees, no time limit", rs.effective({}), {"az": 5.0, "el": 5.0, "interval": 0.0})
expect("rotor settings: per-axis keys beat rot_threshold_deg",
       rs.effective({"rot_threshold_deg": 3, "rot_threshold_az_deg": 8, "rot_min_interval_s": 5}),
       {"az": 8.0, "el": 3.0, "interval": 5.0})
expect("rotor settings: a command-line value beats the file for both axes",
       rs.effective({"rot_threshold_az_deg": 8, "rot_min_interval_s": 5}, 2.0, 0.0), {"az": 2.0, "el": 2.0, "interval": 0.0})
expect("rotor settings: nonsense in the file falls back to the default",
       rs.effective({"rot_threshold_deg": "abc", "rot_min_interval_s": -4}), {"az": 5.0, "el": 5.0, "interval": 0.0})
expect("rotor settings: bad values are refused",
       (rs.problem(0, 5, 5) is not None, rs.problem(5, 60, 5) is not None, rs.problem(5, 5, -1) is not None, rs.problem(45, 45, 5)),
       (True, True, True, None))
_rd = tempfile.mkdtemp()
_rf = os.path.join(_rd, "satellites.yaml")
_orig = ("# my station\nground_station:\n  lat: 1\n\nrot_host: 127.0.0.1\nrot_port: 4533\n"
         "rot_threshold_deg: 3.0   # my favourite\n\nsatellites:\n  - name: A\n    norad: 1\n")
open(_rf, "w").write(_orig)
rs.set_keys(_rf, {"rot_threshold_deg": 6, "rot_min_interval_s": 5})
_t = open(_rf).read()
expect("rotor settings: an existing key changes in place and keeps its comment", "rot_threshold_deg: 6   # my favourite" in _t, True)
expect("rotor settings: a new key goes in front of satellites:, other lines untouched",
       _t.replace("rot_threshold_deg: 6   # my favourite", "rot_threshold_deg: 3.0   # my favourite").replace("rot_min_interval_s: 5\n", "")
       == _orig, True)
expect("rotor settings: the file still loads with the new values",
       (_y.safe_load(_t)["rot_min_interval_s"], _y.safe_load(_t)["satellites"][0]["name"]), (5, "A"))
rs.set_keys(_rf, rs.changes_for(8.0, 4.0, 0.0))
_c = _y.safe_load(open(_rf))
expect("rotor settings: different axis steps write per-axis keys and drop the time limit",
       (_c["rot_threshold_az_deg"], _c["rot_threshold_el_deg"], "rot_min_interval_s" in _c), (8, 4, False))
rs.set_keys(_rf, rs.changes_for(5.0, 5.0, 10.0))
_c = _y.safe_load(open(_rf))
expect("rotor settings: equal steps collapse back to one key",
       (_c["rot_threshold_deg"], "rot_threshold_az_deg" in _c, "rot_threshold_el_deg" in _c, _c["rot_min_interval_s"]), (5, False, False, 10))

# --- update_tle.py: finding a new satellite's TLE by name (real Celestrak lines, 2026-11-23 epoch) ---
import update_tle
from tle_number import catalog_number as _catn
_FX = """BRO-23
1 A0885U 26227C   26327.46523268  .00003591  00000-0  18576-3 0  9994
2 A0885  97.4376  35.9750 0003221 145.5294 214.6149 15.16872970  7994
MOI-1A
1 A1107U 26227CV  26327.65158574  .00004727  00000-0  24129-3 0  9990
2 A1107  97.4373  36.1820 0004422  31.3154 328.8342 15.17183306  8028
OSSIE D
1 A0933U 26227BC  26327.82878267  .00001517  00000-0  78693-4 0  9993
2 A0933  97.4406  36.4288 0002218  28.6710 331.4645 15.17654532  8053
LUCA (RS90S)
1 67287U 25313AR  26326.89876309  .00005923  00000-0  22615-3 0  9991
2 67287  97.3803  39.9408 0009733 147.8943 212.2891 15.26981379 50172
LUCAS (JDRS-1)
1 47202U 20089A   26328.06404145 -.00000215  00000-0  00000-0 0  9998
2 47202   0.0385  82.1680 0003297 169.8213 284.8842  1.00273406 22024
BY70-4
1 A0469U 26195E   26327.24418931  .00002220  00000-0  13923-3 0  9991
2 A0469  97.5289  39.5219 0011284 329.6957  30.3619 15.10309802 13608"""
_now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
_blocks = update_tle.parse_tle_blocks(_FX)
expect("name search: reads every 3-line entry", len(_blocks), 6)
_m, _n = update_tle.match_by_name([("Bro-23", 98234), ("OSSIE-D", 98221), ("BY704", 98247), ("MOI-1", 98188)], _blocks, _now)
expect("name search: finds them despite case, spaces and hyphens, and relabels to the configured ID",
       sorted((k, _catn(v[1]), _catn(v[2])) for k, v in _m.items()),
       [("BY704", 98247, 98247), ("Bro-23", 98234, 98234), ("MOI-1", 98188, 98188), ("OSSIE-D", 98221, 98221)])
expect("name search: relabelled lines keep valid checksums",
       all(l[-1] == _cs(l[:-1]) for v in _m.values() for l in (v[1], v[2])), True)
_m, _n = update_tle.match_by_name([("LUCA", 98449)], _blocks, _now)
expect("name search: an exact name match is taken whatever its number (Luca 98449 is catalog 67287)",
       (list(_m), _catn(_m["LUCA"][1])), (["LUCA"], 98449))
_m, _n = update_tle.match_by_name([("LUCAS", 98450), ("LUC", 98451)], _blocks, _now)
expect("name search: LUCAS matches only LUCAS, and LUC (no digit before a trailing letter) matches nothing",
       (list(_m), "LUC" in _m), (["LUCAS"], False))
_m, _n = update_tle.match_by_name([("MOI-1", 98188)], update_tle.parse_tle_blocks(
    "MOI-1A\n1 67287U 25313AR  26327.89876309  .00001111  00000+0  11111-3 0  9991\n2 67287  97.4000  10.0000 0001000  90.0000 270.0000 15.00000000 00019"), _now)
expect("name search: the looser trailing-letter match needs a new (100000+) number", _m, {})
_m, _n = update_tle.match_by_name([("Bro-23", 23456)], _blocks, _now)
expect("name search: a satellite with an ordinary ID is left to the by-number lookup", _m, {})
_m, _n = update_tle.match_by_name([("Bro-23", 98234)], _blocks, datetime(2026, 12, 20, tzinfo=timezone.utc))
expect("name search: data more than 14 days old is refused, with a note", (_m, len(_n)), ({}, 1))
_dup = _FX + "\n" + _FX.split("\n")[0] + "\n" + _FX.split("\n")[1] + "\n" + _FX.split("\n")[2]
_m, _n = update_tle.match_by_name([("Bro-23", 98234)], update_tle.parse_tle_blocks(_dup), _now)
expect("name search: two entries with the same name are not guessed between", (_m, len(_n)), ({}, 1))
expect("name search: names compare without case, punctuation or a bracketed note",
       (update_tle.name_key("JAMX01 (JING'AN DREAM STAR)"), update_tle.name_key("JAMX-01"), update_tle.name_key("0 OSSIE D")),
       ("JAMX01", "JAMX01", "OSSIED"))

import tempfile as _tf, time as _t
import update_tle as _ut
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()   # the folder shared with lorascan: tests use their own
_cd = _tf.mkdtemp(); _cp = os.path.join(_cd, "c.cache"); _calls = []
class _Resp:
    def __init__(s, t): s.t = t
    def __enter__(s): return s
    def __exit__(s, *a): return False
    def read(s, n=-1):
        data, s.t = s.t.encode(), ""
        return data
_real_open = _ut._open
_OMM = {"OBJECT_NAME": "BY70-4", "OBJECT_ID": "2026-195E", "NORAD_CAT_ID": 100469, "EPOCH": "2026-11-23T12:00:00.000000",
        "MEAN_MOTION": 15.2, "ECCENTRICITY": 0.0004, "INCLINATION": 97.5, "RA_OF_ASC_NODE": 120.1, "ARG_OF_PERICENTER": 80.2,
        "MEAN_ANOMALY": 280.3, "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U", "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 12,
        "BSTAR": 0.0001, "MEAN_MOTION_DOT": 0.0001, "MEAN_MOTION_DDOT": 0}
_ut._open = lambda url, to: (_calls.append(url), _Resp(json.dumps([_OMM, {"bad": 1}])))[1]
_a = _ut.fetch_celestrak_active(_cp); _b = _ut.fetch_celestrak_active(_cp)
expect("active list: a second run within 12 h reuses the saved copy (one download only)", (_a == _b, len(_calls)), (True, 1))
_ut.fetch_celestrak_active(_cp, now_s=_t.time() + 13*3600)
expect("active list: an older copy is downloaded again", len(_calls), 2)
def _boom(url, to): raise OSError("429")
_ut._open = _boom
expect("active list: a failed download falls back to the older copy",
       _ut.fetch_celestrak_active(_cp, now_s=_t.time() + 30*3600), _a)
expect("active list: it asks for JSON, because TLE-format lists omit objects numbered 100000 and up", "FORMAT=json" in _calls[0], True)
_pb = _ut.parse_tle_blocks(_a)
expect("active list: a 100000+ object is read and keeps its real number", (len(_pb), _ut.catalog_number(_pb[0][1])), (1, 100469))
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
expect("active list: failure with no copy gives an empty string",
       _ut.fetch_celestrak_active(os.path.join(_cd, "none")), "")
_t3, _b3 = _ut.omm_json_to_tle_text(json.dumps([_OMM, {"bad": 1}]))
expect("--extra-tle: a Celestrak JSON list is converted (bad records are counted)", (len(_ut.parse_tle_blocks(_t3)), _b3), (1, 1))
try:
    _ut.omm_json_to_tle_text('{"a": 1}'); _raised = False
except ValueError:
    _raised = True
expect("--extra-tle: JSON that isn't a list is refused", _raised, True)
_ut._open = _real_open

# --- run_passes: re-read the TLE files when they change after the executor started ---
_d2 = tempfile.mkdtemp(); _tp = os.path.join(_d2, "a.txt")
open(_tp, "w").write("")
_cfg2 = {"tle_file": _tp}
_tl, _st = {}, {"stamp": run_passes._tle_stamp(_cfg2)}
expect("executor TLEs: an unchanged file is not re-read", run_passes.refresh_tles_if_changed(_tl, _cfg2, {25544}, _st), False)
open(_tp, "w").write("\n".join(_ut.omm_to_tle(dict(_OMM, NORAD_CAT_ID=25544))) + "\n")
os.utime(_tp, (time.time() + 5, time.time() + 5))
expect("executor TLEs: a refreshed file is re-read and the new satellite appears",
       (run_passes.refresh_tles_if_changed(_tl, _cfg2, {25544}, _st), 25544 in _tl), (True, True))
expect("executor TLEs: ...and is not re-read again until it changes again",
       run_passes.refresh_tles_if_changed(_tl, _cfg2, {25544}, _st), False)

# --- update_tle: keep a satellite's previous TLE when it can't be refreshed ---
from datetime import datetime as _dt, timedelta as _td, timezone as _tz
_now = _dt.now(_tz.utc)
def _tle_at(norad, days_old):
    return "\n".join(_ut.omm_to_tle(dict(_OMM, NORAD_CAT_ID=norad, OBJECT_NAME=f"S{norad}",
                      EPOCH=(_now - _td(days=days_old)).replace(tzinfo=None).isoformat()))) + "\n"
_old = _tle_at(98232, 2) + _tle_at(98205, 20) + _tle_at(98206, 5)
_k, _n = _ut.keep_previous([("BabyBird", 98232), ("UNNE-1B", 98205), ("HADES-L", 98206), ("NEW", 98999), ("X", None)], _old, _now)
expect("keep previous: recent TLEs are kept, with their age", (sorted(_k), round(_k["BabyBird"][3])), (["BabyBird", "HADES-L"], 2))
expect("keep previous: one older than 14 days is dropped, with a note", (len(_n), "UNNE-1B" in _n[0]), (1, True))
expect("keep previous: a satellite never seen before, or with no number, is simply not kept", "NEW" in _k or "X" in _k, False)
expect("keep previous: the kept TLE still carries the configured number", _ut.catalog_number(_k["BabyBird"][1]), 98232)

# --- update_tle: a download that keeps trickling is cut off after a total time ---
class _Trickle:
    def read(s, n=-1):
        time.sleep(0.02)
        return b"x"
try:
    _ut._read_all(_Trickle(), 0.1); _cut = False
except TimeoutError:
    _cut = True
expect("downloads: a server that keeps trickling data is cut off after the total time limit", _cut, True)
expect("downloads: a normal response is read in full", _ut._read_all(_Resp("abc" * 50000), 5), "abc" * 50000)

# --- update_tle: after a failed Celestrak download, nobody (groundtrack or lorascan) asks again for a while ---
import urllib.error as _ue
def _http(code):
    return lambda url, to: (_bc.append(url), (_ for _ in ()).throw(_ue.HTTPError(url, code, "x", {}, None)))[1]
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_bd = _tf.mkdtemp(); _bp = os.path.join(_bd, "c.cache"); _bc = []
_ut._open = _http(500)
_ut.fetch_celestrak_active(_bp)
_ut.fetch_celestrak_active(_bp)
expect("celestrak backoff: a second run right after a failure does not ask again", len(_bc), 1)
_ut.fetch_celestrak_active(_bp, now_s=time.time() + 7 * 3600)
expect("celestrak backoff: it asks again once the pause is over", len(_bc), 2)
_ut._open = lambda url, to: (_bc.append(url), _Resp(json.dumps([_OMM])))[1]
_ut.fetch_celestrak_active(_bp, now_s=time.time() + 14 * 3600)
expect("celestrak backoff: a success clears the pause", _ut.shared_elements.info()["last_error"] is not None and _ut.shared_elements.blocked_until(), 0)
_ut._open = _real_open

os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_fd = _tf.mkdtemp(); _fp = os.path.join(_fd, "c.cache"); _bc = []
_ut._open = _http(403)
_ut.fetch_celestrak_active(_fp)
expect("celestrak backoff: after a 403 it waits a full day, not 6 hours",
       (_ut.fetch_celestrak_active(_fp, now_s=time.time() + 7 * 3600), len(_bc)), ("", 1))
_ut._open = lambda url, to: (_bc.append(url), _Resp(json.dumps([_OMM])))[1]
_ut.fetch_celestrak_active(_fp, now_s=time.time() + 25 * 3600)
expect("celestrak backoff: ...and asks again after 24 h", len(_bc), 2)
_ut._open = _real_open

# --- the folder shared with lorascan: its refusal holds this program back; a list supplied by hand is shared ---
import shared_elements as _se
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp(); _bc = []
_se.note_refusal(403, "lorascan")
_ut._open = lambda url, to: (_bc.append(url), _Resp(json.dumps([_OMM])))[1]
_ut.fetch_celestrak_active(os.path.join(_tf.mkdtemp(), "c.cache"))
expect("shared folder: lorascan's 403 stops groundtrack's list download", len(_bc), 0)
expect("shared folder: ...and its single-satellite requests", (_ut.fetch_celestrak_one(100469), len(_bc)), (None, 0))
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_ut.note_refusal(_ue.HTTPError("u", 404, "x", {}, None))
expect("shared folder: a 404 for one satellite blocks nobody", _se.blocked_until(), 0)
_ut.note_refusal(_ue.HTTPError("u", 429, "x", {}, None))
expect("shared folder: a 429 does", _se.blocked_until() > 0, True)
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_FRESH = dict(_OMM, EPOCH=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 3600)))
_se.get_active(_ut.CELESTRAK_ACTIVE_URL, lambda u: json.dumps([_FRESH]).encode(), "lorascan", 2.09)
_ut._open = lambda url, to: (_bc.append(url), _Resp(""))[1]
_one = _ut.fetch_celestrak_one(100469)
expect("shared folder: a satellite is read from lorascan's download, no request", (_one is not None, len(_bc)), (True, 0))
_ut._official_blocks.clear()
_off = _ut.official_for("BY70-4", 98500)
expect("temporary id: the official set found by name replaces it", (_off or ("",))[0], "BY70-4")
_ut._official_blocks.clear()
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
expect("temporary id: nothing official yet, so None (and no download)", (_ut.official_for("BY70-4", 98500), len(_bc)), (None, 0))
_ut._official_blocks.clear()
_xd = _tf.mkdtemp(); _xp = os.path.join(_xd, "extra.json"); open(_xp, "w").write(json.dumps([_OMM]))
_se.put_file(open(_xp, "rb").read(), "a list saved by hand", os.path.getmtime(_xp))
_ut._open = lambda url, to: (_bc.append(url), _Resp(""))[1]
expect("supplied list: a list in the shared folder is reused by a plain run, no request",
       (_ut.parse_tle_blocks(_ut.fetch_celestrak_active(os.path.join(_tf.mkdtemp(), "c.cache")))[0][0], len(_bc)), ("BY70-4", 0))
_ut._open = _real_open

# --- update_tle: the shared Celestrak list wins over SatNOGS only when its epoch is newer (lorascan's rule: newest epoch per object) ---
def _omm_at(norad, hours_old, name="EOS-6 (OCEANSAT-3)"):
    return dict(_OMM, NORAD_CAT_ID=norad, OBJECT_NAME=name,
                EPOCH=(_now - _td(hours=hours_old)).replace(tzinfo=None).isoformat())
_sn_old = _ut.omm_to_tle(_omm_at(54361, 30, "0 EOS-6"))         # what SatNOGS holds: 30 h old
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
expect("newer shared: no shared file gives an empty index (and nothing is downloaded)", (_ut.shared_index(), len(_bc)), ({}, 0))
_se.put_file(json.dumps([_omm_at(54361, 2), _omm_at(25544, 1, "ISS")]).encode(), "lorascan", time.time())
_ix = _ut.shared_index()
expect("newer shared: the index is keyed by catalogue number", sorted(_ix), [25544, 54361])
_r = _ut.newer_shared_set(54361, _sn_old[1], _now, _ix)
expect("newer shared: a set 28 h newer replaces SatNOGS's", (_r is not None and _r[0], _r is not None and "28.0 h newer" in _r[3]), ("EOS-6 (OCEANSAT-3)", True))
expect("newer shared: ...and it keeps the real catalogue number", _ut.catalog_number(_r[1]), 54361)
_sn_new = _ut.omm_to_tle(_omm_at(54361, 1, "0 EOS-6"))
expect("newer shared: SatNOGS's set is newer, so it stays", _ut.newer_shared_set(54361, _sn_new[1], _now, _ix), None)
_sn_same = _ut.omm_to_tle(_omm_at(54361, 2, "0 EOS-6"))
expect("newer shared: the same epoch (within 2 minutes) leaves SatNOGS's set", _ut.newer_shared_set(54361, _sn_same[1], _now, _ix), None)
expect("newer shared: an object the shared list does not hold leaves SatNOGS's set", _ut.newer_shared_set(99999, _sn_old[1], _now, _ix), None)
expect("newer shared: an unreadable SatNOGS epoch yields to the shared set", _ut.newer_shared_set(54361, "1 54361U " + " " * 60, _now, _ix) is not None, True)
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_se.put_file(json.dumps([_omm_at(54361, 2)]).encode(), "lorascan", time.time() - 80 * 3600)
expect("newer shared: a shared file older than 72 h is not used", _ut.shared_index(), {})
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
open(os.path.join(os.environ["SATELEMENTS_DIR"], "celestrak-active.json"), "w").write("not json")
expect("newer shared: a damaged shared file is ignored, not a crash", _ut.shared_index(), {})

# end to end: a whole update_tle run with a fake SatNOGS answer and a shared list
import shutil, subprocess
_e2e = tempfile.mkdtemp(); _etle = os.path.join(_e2e, "tle"); os.makedirs(_etle)
open(os.path.join(_e2e, "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/amateur.txt\nsatellites:\n"
    "  - {name: Oceansat 3, norad: 54361, freq_hz: 465987500}\n  - {name: ISS, norad: 25544, freq_hz: 145800000}\n")
for _f in os.listdir(os.path.dirname(os.path.abspath(__file__)) or "."):
    if _f.endswith(".py") and not _f.startswith("test"):
        shutil.copy(_f, _e2e)
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_se.put_file(json.dumps([_omm_at(54361, 2), _omm_at(25544, 40, "ISS (ZARYA)")]).encode(), "lorascan", time.time())
_drv = os.path.join(_e2e, "drive.py")
open(_drv, "w").write("""import sys, json
from datetime import datetime, timedelta, timezone
import update_tle as u
now = datetime.now(timezone.utc)
def om(n, h, name):
    return dict(%r, NORAD_CAT_ID=n, OBJECT_NAME=name, EPOCH=(now - timedelta(hours=h)).replace(tzinfo=None).isoformat())
u.fetch_satnogs = lambda: {54361: u.omm_to_tle(om(54361, 30, "0 EOS-6")), 25544: u.omm_to_tle(om(25544, 3, "0 ISS (ZARYA)"))}
sys.argv = ["update_tle.py"]
u.main()
""" % (_OMM,))
_pr = subprocess.run([sys.executable, _drv], cwd=_e2e, capture_output=True, text=True, env=dict(os.environ))
_out = _pr.stdout + _pr.stderr
_got = open(os.path.join(_etle, "amateur.txt")).read()
expect("end to end: it ran", _pr.returncode, 0)
expect("end to end: Oceansat 3 comes from the newer shared set", ("EOS-6 (OCEANSAT-3)" in _got, "0 EOS-6" in _got), (True, False))
expect("end to end: the ISS keeps SatNOGS's newer set", ("0 ISS (ZARYA)" in _got, "ISS (ZARYA)\n" in _got.replace("0 ISS (ZARYA)", "")), (True, False))
expect("end to end: the summary says what happened", ("1 from the shared Celestrak list" in _out, "1 via SatNOGS" in _out), (True, True))
if "1 from the shared Celestrak list" not in _out:
    print(_out)

# --- update_tle: Celestrak is asked about a single satellite rarely, and never when the shared list already answers ---
def _single_reset(path=None):
    _ut._single["path"] = path; _ut._single["done"] = 0
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp(); _bc = []
_ut._open = lambda url, to: (_bc.append(url), _Resp(""))[1]
_se.put_file(json.dumps([_omm_at(25544, 1, "ISS")]).encode(), "lorascan", time.time())
_single_reset()
expect("single requests: a fresh shared list that lacks the object means nothing is asked",
       (_ut.fetch_celestrak_one(54361), len(_bc), _ut._single["done"]), (None, 0, 0))
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp(); _bc.clear()
_sp = os.path.join(_tf.mkdtemp(), ".celestrak_single.json"); _single_reset(_sp)
_ut.fetch_celestrak_one(54361); _n1 = len(_bc)
expect("single requests: with no shared list one satellite costs one request", (_n1, _ut._single["done"]), (1, 1))
_ut.fetch_celestrak_one(54361)
expect("single requests: the same satellite is not asked again in this run", (len(_bc) == _n1, _ut._single["done"]), (True, 1))
_single_reset(_sp); _ut.fetch_celestrak_one(54361)
expect("single requests: ...nor by the next run (12 h memory in a file)", len(_bc), _n1)
expect("single requests: ...but after 13 h it may be", _ut._single_allowed(54361, now=time.time() + 13 * 3600)[0], True)
_single_reset(_sp); _ut.fetch_celestrak_one(54362); _ut.fetch_celestrak_one(54363); _n3 = len(_bc)
_ut.fetch_celestrak_one(54364)
expect("single requests: at most two satellites per run", (len(_bc) == _n3, _ut._single["done"]), (True, 2))
_single_reset(_sp); _ut._open = _boom
_ut.fetch_celestrak_one(54365)
expect("single requests: an attempt that fails or hangs still counts (recorded before the request)",
       "54365" in json.load(open(_sp)), True)
_ut._open = _real_open

# end to end: a disabled satellite that nobody has costs no request and does not fail the run
_e3 = tempfile.mkdtemp(); os.makedirs(os.path.join(_e3, "tle"))
open(os.path.join(_e3, "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/amateur.txt\nsatellites:\n"
    "  - {name: ISS, norad: 25544, freq_hz: 145800000}\n"
    "  - {name: 2026-106E, norad: 69101, freq_hz: 401500000, enabled: false}\n"
    "  - {name: Brand New, norad: 69102, freq_hz: 401500000}\n")
for _f in os.listdir(os.path.dirname(os.path.abspath(__file__)) or "."):
    if _f.endswith(".py") and not _f.startswith("test"):
        shutil.copy(_f, _e3)
os.environ["SATELEMENTS_DIR"] = _tf.mkdtemp()
_drv3 = os.path.join(_e3, "drive3.py")
open(_drv3, "w").write("""import sys
from datetime import datetime, timedelta, timezone
import update_tle as u
now = datetime.now(timezone.utc)
calls = []
def fake_open(url, to):
    calls.append(url); raise OSError("no network in this test")
u._open = fake_open
rec = dict(%r, NORAD_CAT_ID=25544, OBJECT_NAME="0 ISS", EPOCH=(now - timedelta(hours=3)).replace(tzinfo=None).isoformat())
u.fetch_satnogs = lambda: {25544: u.omm_to_tle(rec)}
sys.argv = ["update_tle.py"]
try:
    u.main()
finally:
    print("CELESTRAK REQUESTS: %%d" %% len(calls))
""" % (_OMM,))
_pr3 = subprocess.run([sys.executable, _drv3], cwd=_e3, capture_output=True, text=True, env=dict(os.environ))
_o3 = _pr3.stdout + _pr3.stderr
expect("end to end: a disabled satellite is not asked for, and the run still ends", ("2026-106E (norad 69101) not in SatNOGS - disabled" in _o3), True)
expect("end to end: an enabled one nobody has: one attempt at most (no network here, so it fails), nothing for the disabled one",
       ("CELESTRAK REQUESTS: 1\n" in _pr3.stdout + "\n"), True)
expect("end to end: ...and only the enabled missing one is reported as missing (exit 1 for it, as before)",
       (_pr3.returncode, "Brand New" in _o3.split("WARNING:")[-1], "2026-106E" in _o3.split("WARNING:")[-1]), (1, True, False))
if not _pr3.returncode == 1:
    print(_o3)

# --- run_passes: the checks are re-read for every pass; a restart that matters is reported, not silent ---
_e4 = tempfile.mkdtemp()
for _f in os.listdir(os.path.dirname(os.path.abspath(__file__)) or "."):
    if _f.endswith(".py") and not _f.startswith("test"):
        shutil.copy(_f, _e4)
_drv4 = os.path.join(_e4, "drive4.py")
open(_drv4, "w").write("""import os, sys, time
import run_passes as r
import passinfo
pc = r.fresh_passcheck()
before = pc.SHORT_FRACTION
# an installed fix to passcheck.py: edit the file on disk, no restart
src = open("passcheck.py").read().replace("SHORT_FRACTION = 0.10", "SHORT_FRACTION = 0.5")
open("passcheck.py", "w").write(src)
after = r.fresh_passcheck().SHORT_FRACTION
print("RELOAD", before, after)
future = time.time() + 600
os.utime("passcheck.py", (future, future))
print("PASSCHECK_ONLY", r.check_stale_code(every_s=0), os.path.exists(r.STALE_PATH))
os.utime("passinfo.py", (future, future))
print("STALE", r.check_stale_code(every_s=0), os.path.exists(r.STALE_PATH), open(r.STALE_PATH).read().split())
""")
_pr4 = subprocess.run([sys.executable, _drv4], cwd=_e4, capture_output=True, text=True)
_o4 = _pr4.stdout + _pr4.stderr
expect("run_passes: an edited passcheck.py applies to the next check without a restart", "RELOAD 0.1 0.5" in _o4, True)
expect("run_passes: a changed passcheck.py is not reported as needing a restart (it is reloaded)", "PASSCHECK_ONLY [] False" in _o4, True)
expect("run_passes: another changed module is named and written for status.py", "STALE ['passinfo.py'] True ['passinfo.py']" in _o4, True)
if not ("STALE" in _o4):
    print(_o4)

import status as _st
from datetime import datetime as _dt, timezone as _tz
_d5 = tempfile.mkdtemp()
open(os.path.join(_d5, "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/a.txt\nsatellites:\n  - {name: ISS, norad: 25544, freq_hz: 145800000}\n")
open(os.path.join(_d5, "run_passes.lock"), "w").write(str(os.getpid()))
open(os.path.join(_d5, "run_passes.stale"), "w").write("passinfo.py\n")
_c5 = _st.collect("beam", "Beam", _d5, 24, _dt.now(_tz.utc))
expect("status: a running run_passes on old code is reported as a problem",
       (_c5["stale_code"], any("running old code" in p for p in _c5["problems"])), (["passinfo.py"], True))
os.remove(os.path.join(_d5, "run_passes.stale"))
expect("status: no stale file, nothing reported", _st.collect("beam", "Beam", _d5, 24, _dt.now(_tz.utc))["stale_code"], [])

# --- record_lead_min: a satellite's flowgraph may start before its scheduled AOS ---
import run_passes as _rp
from datetime import datetime as _d6, timedelta as _td6, timezone as _tz6
_aos = _d6(2026, 12, 24, 20, 0, 0, tzinfo=_tz6.utc); _pp = {"aos_dt": _aos, "los_dt": _aos + _td6(minutes=8), "norad": 1}
expect("lead: none set = 0 s", _rp.lead_seconds({}), 0.0)
expect("lead: 3 minutes = 180 s", _rp.lead_seconds({"record_lead_min": 3}), 180.0)
expect("lead: 2.5 minutes", _rp.lead_seconds({"record_lead_min": "2.5"}), 150.0)
expect("lead: nonsense or out of range is ignored", [_rp.lead_seconds({"record_lead_min": v}) for v in ("x", -1, 31, None, 0)], [0.0] * 5)
_noear = {"min_elev_deg": 15}; _ear = {"min_elev_deg": 15, "record_lead_min": 3}
expect("lead: no lead, 1 min before AOS: not yet", _rp.in_launch_window(_pp, _noear, _aos - _td6(minutes=1)), False)
expect("lead: 3 min lead, 2 min before AOS: launches", _rp.in_launch_window(_pp, _ear, _aos - _td6(minutes=2)), True)
expect("lead: 3 min lead, 4 min before AOS: not yet", _rp.in_launch_window(_pp, _ear, _aos - _td6(minutes=4)), False)
expect("lead: still open at AOS and closed at LOS", (_rp.in_launch_window(_pp, _ear, _aos), _rp.in_launch_window(_pp, _ear, _pp["los_dt"])), (True, False))
expect("lead: a pass of a satellite no longer configured does not crash", _rp.in_launch_window(_pp, None, _aos), True)
expect("safety net: ignored while the early start is below min elevation", _rp.below_min_elevation(-5.0, _ear, _pp, _aos - _td6(minutes=2)), False)
expect("safety net: applies once the pass has begun", _rp.below_min_elevation(10.0, _ear, _pp, _aos + _td6(minutes=1)), True)
expect("safety net: above min elevation never stops it", _rp.below_min_elevation(20.0, _ear, _pp, _aos + _td6(minutes=1)), False)

# record_from_elev_deg: start when the satellite rises through a lower elevation than the scheduled AOS (e.g. the horizon)
_t0e = _ts.utc(2024, 1, 2); _t1e = _ts.utc(2024, 1, 4)
_tm, _ev = _iss.find_events(_obs, _t0e, _t1e, altitude_degrees=15.0)
_rise = next(t for t, e in zip(_tm, _ev) if e == 0)
_pe = {"aos_dt": _rise.utc_datetime(), "los_dt": _rise.utc_datetime() + _td6(minutes=6), "norad": 25544}
_scfg = {"min_elev_deg": 15.0, "record_from_elev_deg": 0}
_st = _rp.early_start_dt(_pe, _scfg, _iss, _obs, _ts)
_el0 = (_iss - _obs).at(_ts.from_datetime(_st)).altaz()[0].degrees
expect("from-elevation: starts before the scheduled AOS", 30 < (_pe["aos_dt"] - _st).total_seconds() < 1200, True)
expect("from-elevation: the satellite is at the horizon (0 deg) at that moment", abs(_el0) < 0.5, True)
expect("from-elevation: a larger lead wins when it is earlier",
       _rp.early_start_dt(_pe, dict(_scfg, record_lead_min=30), _iss, _obs, _ts), _pe["aos_dt"] - _td6(minutes=30))
expect("from-elevation: with neither setting the start is the AOS", _rp.early_start_dt(_pe, {"min_elev_deg": 15.0}, _iss, _obs, _ts), _pe["aos_dt"])
expect("from-elevation: no orbit available falls back to the lead", _rp.early_start_dt(_pe, dict(_scfg, record_lead_min=2), None, _obs, _ts),
       _pe["aos_dt"] - _td6(minutes=2))
expect("from-elevation: values that make no sense are ignored",
       [_rp.start_elevation(dict(min_elev_deg=15.0, record_from_elev_deg=v)) for v in (0, 5.5, 15, 20, -1, "x", True, None)],
       [0.0, 5.5, None, None, None, None, None, None])
expect("from-elevation: the launch window opens at that start", (_rp.in_launch_window(_pe, _scfg, _st - _td6(seconds=5), _st),
       _rp.in_launch_window(_pe, _scfg, _st + _td6(seconds=5), _st)), (False, True))

# edit_satellite.py --record-lead (what the GUI's "Record before AOS" field runs)
_e9 = tempfile.mkdtemp(); os.makedirs(os.path.join(_e9, "beam"))
for _f in os.listdir(os.path.dirname(os.path.abspath(__file__)) or "."):
    if _f.endswith(".py") and not _f.startswith("test"):
        shutil.copy(_f, _e9)
open(os.path.join(_e9, "beam", "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/amateur.txt\nsatellites:\n"
    "  - {name: Oceansat 3, norad: 54361, freq_hz: 465988000, script: flowgraphs/oceansat3.py, min_elev_deg: 15.0, enabled: true}\n"
    "  - {name: Other, norad: 25544, freq_hz: 145800000, script: flowgraphs/other.py, min_elev_deg: 15.0, enabled: true}\n")
def _lead(*a):
    r = subprocess.run([sys.executable, os.path.join(_e9, "edit_satellite.py"), "Oceansat 3", *a], cwd=os.path.join(_e9, "beam"),
                       capture_output=True, text=True, env=dict(os.environ, GROUNDTRACK_STATION="beam"))
    y = _y.safe_load(open(os.path.join(_e9, "beam", "satellites.yaml")))["satellites"]
    return r.returncode, y[0].get("record_lead_min"), y[1].get("record_lead_min")
expect("edit_satellite --record-lead 3 sets it on that satellite only", _lead("--record-lead", "3"), (0, 3, None))
expect("edit_satellite --record-lead 2.5 keeps the decimal", _lead("--record-lead", "2.5"), (0, 2.5, None))
expect("edit_satellite --record-lead 0 removes the line", _lead("--record-lead", "0"), (0, None, None))
_rc, _a, _b = _lead("--record-lead", "40")
expect("edit_satellite --record-lead out of range is refused and changes nothing", (_rc != 0, _a, _b), (True, None, None))

# the "Last 24 h" list shows each pass's peak elevation: from the log when it carries it, else from the schedule
import json as _j7
import status as _status
_d7 = tempfile.mkdtemp(); _n7 = _dt.now(_tz.utc)
open(os.path.join(_d7, "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/a.txt\nsatellites:\n  - {name: ISS, norad: 25544, freq_hz: 145800000}\n")
_a = {k: (_n7 - _td6(hours=h)).replace(microsecond=0) for k, h in (("A", 3), ("B", 2), ("C", 1))}
with open(os.path.join(_d7, "pass_log.jsonl"), "w") as _f:
    for _k, _nor, _sat, _pk in (("A", 1, "SAT-A", 45.2), ("B", 2, "SAT-B", None), ("C", 3, "SAT-C", None)):
        for _ev in ("started", "completed"):
            _r = {"timestamp": _a[_k].isoformat(), "event": _ev, "satellite": _sat, "norad": _nor,
                  "aos": _a[_k].isoformat(), "los": (_a[_k] + _td6(minutes=8)).isoformat()}
            if _pk is not None:
                _r["max_el"] = _pk
            _f.write(_j7.dumps(_r) + "\n")
open(os.path.join(_d7, "schedule.yaml"), "w").write("passes:\n- {name: SAT-B, norad: 2, aos: '%s', los: '%s', approved: true, max_elevation_deg: 12.3}\n"
                                                   % (_a["B"].isoformat(), (_a["B"] + _td6(minutes=8)).isoformat()))
_c7 = _status.collect("beam", "Beam", _d7, 24, _n7)
expect("max el: from the log when it carries it, else from the schedule, else nothing",
       {r["satellite"]: r["max_el"] for r in _c7["recent"]}, {"SAT-A": 45.2, "SAT-B": 12.3, "SAT-C": None})
_g = {"norad": 5, "aos_dt": _n7, "los_dt": _n7 + _td6(minutes=5), "max_elevation_deg": 33.3}
_olddir = os.getcwd(); os.chdir(_d7)
try:
    _rp.log_pass_event("started", {"name": "X"}, _g)
    _rp.log_pass_event("started", {"name": "Y"}, {"norad": 6, "aos_dt": _n7, "los_dt": _n7 + _td6(minutes=5)})
    _lg = [_j7.loads(l) for l in open(os.path.join(_d7, "pass_log.jsonl")) if '"X"' in l or '"Y"' in l or '"norad": 5' in l or '"norad": 6' in l]
finally:
    os.chdir(_olddir)
expect("max el: run_passes logs the peak with each event (and nothing when the pass has none)",
       [(r["norad"], r.get("max_el")) for r in _lg if r["norad"] in (5, 6)], [(5, 33.3), (6, None)])

# --- grc_freq / edit_satellite: a frequency change reaches the flowgraph, not just satellites.yaml ---
import grc_freq as _gf
_GRC = """options:
  parameters:
    id: qmrkwt2
blocks:
- name: freq
  id: parameter
  parameters:
    comment: 'live (Doppler) frequency'
    type: eng_float
    value: '436960000'
- name: nfreq
  id: parameter
  parameters:
    comment: ''
    type: eng_float
    value: '436960000'
- name: offset
  id: parameter
  parameters:
    type: eng_float
    value: '50e3'
connections:
- [freq, '0', offset, '0']
"""
_dg = tempfile.mkdtemp(); _gp = os.path.join(_dg, "q.grc"); open(_gp, "w").write(_GRC)
expect("grc_freq: reads freq and nfreq", _gf.read_vars(_gp), {"freq": "436960000", "nfreq": "436960000"})
_ch, _left, _err = _gf.sync(_gp, 436950000)
_after = open(_gp).read()
expect("grc_freq: both variables changed, nothing else", (sorted(c[0] for c in _ch), _left, _err), (["freq", "nfreq"], [], None))
expect("grc_freq: the file differs only on those two value lines",
       [(a, b) for a, b in zip(_GRC.split("\n"), _after.split("\n")) if a != b],
       [("    value: '436960000'", "    value: '436950000'")] * 2)
expect("grc_freq: the other block is untouched", "value: '50e3'" in _after and "comment: 'live (Doppler) frequency'" in _after, True)
expect("grc_freq: a second run finds nothing to do", _gf.sync(_gp, 436950000), ([], [], None))
_gx = os.path.join(_dg, "x.grc"); open(_gx, "w").write(_GRC.replace("value: '436960000'\n- name: nfreq", "value: 'nfreq + 1e4'\n- name: nfreq"))
_ch2, _left2, _err2 = _gf.sync(_gx, 437000000)
expect("grc_freq: an expression is left alone and reported, the number is changed",
       ([c[0] for c in _ch2], [l[0] for l in _left2], _err2), (["nfreq"], ["freq"], None))
expect("grc_freq: a missing .grc is reported as an error, not a crash", _gf.sync(os.path.join(_dg, "none.grc"), 1)[2] is not None, True)
expect("grc_freq: a flowgraph without freq / nfreq is left alone", _gf.sync(_gp.replace("q.grc", "none2.grc") if False else (lambda p: (open(p, "w").write("blocks:\n- name: a\n  id: x\n  parameters:\n    value: '1'\n"), p)[1])(os.path.join(_dg, "n.grc")), 437000000), ([], [], None))

# end to end through edit_satellite.py in a station folder (no grcc here: the .grc is still edited, the recompile is reported)
_e8 = tempfile.mkdtemp(); os.makedirs(os.path.join(_e8, "beam", "flowgraphs"))
for _f in os.listdir(os.path.dirname(os.path.abspath(__file__)) or "."):
    if _f.endswith(".py") and not _f.startswith("test"):
        shutil.copy(_f, _e8)
open(os.path.join(_e8, "beam", "flowgraphs", "qmrkwt2.grc"), "w").write(_GRC)
open(os.path.join(_e8, "beam", "satellites.yaml"), "w").write(
    "ground_station: {lat: 33.0, lon: -97.0, alt_m: 200}\ntle_file: tle/amateur.txt\nsatellites:\n"
    "  - {name: QMR-KWT-2, norad: 67291, freq_hz: 436950000, script: flowgraphs/qmrkwt2.py, min_elev_deg: 15.0, enabled: true}\n"
    "  - {name: Other, norad: 25544, freq_hz: 145800000, script: flowgraphs/other.py, min_elev_deg: 15.0, enabled: true}\n")
def _es(*a):
    r = subprocess.run([sys.executable, os.path.join(_e8, "edit_satellite.py"), *a], cwd=os.path.join(_e8, "beam"),
                       capture_output=True, text=True, env=dict(os.environ, GROUNDTRACK_STATION="beam", PATH="/nonexistent"))
    y = _y.safe_load(open(os.path.join(_e8, "beam", "satellites.yaml")))["satellites"][0]["freq_hz"]
    return r.returncode, y, _gf.read_vars(os.path.join(_e8, "beam", "flowgraphs", "qmrkwt2.grc")), r.stdout + r.stderr
_rc, _fy, _fv, _out = _es("QMR-KWT-2", "--sync-grc")
expect("edit_satellite --sync-grc repairs a drifted flowgraph without touching the yaml",
       (_rc, _fy, _fv), (0, 436950000, {"freq": "436950000", "nfreq": "436950000"}))
expect("edit_satellite --sync-grc says what it did and that it could not recompile here", ("freq 436960000 -> 436950000" in _out, "grcc is not installed" in _out), (True, True))
_rc, _fy, _fv, _out = _es("QMR-KWT-2", "--freq", "436955000")
expect("edit_satellite --freq changes the yaml and the flowgraph together", (_rc, _fy, _fv), (0, 436955000, {"freq": "436955000", "nfreq": "436955000"}))
_rc, _fy, _fv, _out = _es("QMR-KWT-2", "--freq", "436900000", "--no-grc")
expect("edit_satellite --freq --no-grc leaves the flowgraph alone and says so",
       (_rc, _fy, _fv, "only updates satellites.yaml" in _out), (0, 436900000, {"freq": "436955000", "nfreq": "436955000"}, True))
_rc, _fy, _fv, _out = _es("QMR-KWT-2", "--sync-grc")
expect("...and --sync-grc then brings it back", _fv, {"freq": "436900000", "nfreq": "436900000"})

# the recompile step, with a stand-in grcc that records how it was called and writes the .py like the real one
_fb = tempfile.mkdtemp(); _gl = os.path.join(_fb, "calls.txt")
with open(os.path.join(_fb, "grcc"), "w") as _f:
    _f.write("#!/bin/sh\necho \"$@\" >> %s\nout=$2; base=$(basename \"$3\" .grc); echo '# compiled' > \"$out/$base.py\"\n" % _gl)
os.chmod(os.path.join(_fb, "grcc"), 0o755)
os.makedirs(os.path.join(_e8, "beam", "flowgraphs"), exist_ok=True)
_old_path = os.environ["PATH"]; os.environ["PATH"] = _fb + os.pathsep + _old_path
_cwd8 = os.getcwd(); os.chdir(os.path.join(_e8, "beam"))
try:
    _said = []
    _ok8 = _gf.sync_and_compile({"name": "QMR-KWT-2", "script": "flowgraphs/qmrkwt2.py", "freq_hz": 436960000}, say=_said.append)
    _calls = open(_gl).read().strip()
    _pyf = os.path.exists("flowgraphs/qmrkwt2.py")
finally:
    os.chdir(_cwd8); os.environ["PATH"] = _old_path
expect("grc_freq: a change recompiles with grcc into the flowgraphs folder",
       (_ok8, _calls, _pyf), (True, "-o flowgraphs flowgraphs/qmrkwt2.grc", True))

print(f"\n{'ALL PASSED' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
