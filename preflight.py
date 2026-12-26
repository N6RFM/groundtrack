#!/usr/bin/env python3
"""
End-to-end sanity check for the fleet, meant to be run before every session
(and after any .grc/.yaml edit) to catch exactly the class of bugs that
have bitten us before: typos in satellites.yaml, freq/nfreq mismatches
between satellites.yaml and a .grc, network_socket_pdu silently reverting
to TCP_SERVER, missing decoder files, stale/uncompiled .py files, port
collisions, missing TLE entries.

Usage:
    python3 preflight.py            # static checks only (fast, safe, no hardware)
    python3 preflight.py --live     # also briefly launches each flowgraph
                                     # to confirm it starts and connects
                                     # correctly (uses real SDR hardware)
    python3 preflight.py --live --only GEOSCAN-2   # live-test one satellite
"""

import argparse
import glob
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import yaml

from tle_number import catalog_number

CONFIG_PATH = "satellites.yaml"
SCHEDULE_PATH = "schedule.yaml"

PASS, FAIL, WARN = "PASS", "FAIL", "WARN"
results = []


VERBOSE = False
_pending = {}          # headings waiting to be shown: only printed once something under them needs attention


def heading(text, level="section"):
    """A section or per-satellite heading. With --verbose it prints at once; otherwise it is held back and
    shown only if a warning or failure turns up beneath it, so a clean run is a few lines, not two hundred."""
    if VERBOSE:
        print(text)
        return
    if level == "section":
        _pending.clear()
    _pending[level] = text


def _flush_headings():
    for level in ("section", "sub"):
        if level in _pending:
            print(_pending.pop(level))


def check(name, ok, detail="", level=None):
    status = level or (PASS if ok else FAIL)
    results.append((status, name, detail))
    marker = {"PASS": " ok ", "FAIL": "FAIL", "WARN": "warn"}[status]
    line = f"[{marker}] {name}"
    if detail:
        line += f" - {detail}"
    if status == PASS and not VERBOSE:
        return ok
    _flush_headings()
    print(line)
    return ok


def slug_of(name):
    return name.lower().replace("-", "")


_satnogs_offline = False     # set once a SatNOGS lookup fails, so an offline run doesn't wait on every satellite


def static_checks(cfg_path):
    heading("=== Static config checks ===")
    if not check("satellites.yaml exists", os.path.exists(cfg_path)):
        return None
    try:
        with open(cfg_path) as f:
            cfg = yaml.safe_load(f)
        check("satellites.yaml parses as YAML", True)
    except yaml.YAMLError as e:
        check("satellites.yaml parses as YAML", False, str(e))
        return None

    gs = cfg.get("ground_station", {})
    for key in ("lat", "lon", "alt_m"):
        val = gs.get(key)
        check(f"ground_station.{key} is numeric", isinstance(val, (int, float)),
              f"got {val!r}")

    check("tle_file is set", bool(cfg.get("tle_file")))
    tle_path = cfg.get("tle_file", "")
    tle_exists = os.path.exists(tle_path) and os.path.getsize(tle_path) > 0
    check(f"TLE file exists and is non-empty ({tle_path})", tle_exists)

    # optional: a hand-maintained file for a satellite not yet in Celestrak
    # or SatNOGS - update_tle.py never writes to this one, only tle_file.
    # Not existing at all is the normal, expected state before it's needed
    # (a WARN, not a FAIL); configured AND present but empty is a genuine
    # mistake worth failing on, same as tle_file above.
    custom_tle_path = cfg.get("custom_tle_file")
    custom_tle_exists = False
    if custom_tle_path:
        if not os.path.exists(custom_tle_path):
            check(f"custom_tle_file exists and is non-empty ({custom_tle_path})",
                  False, "not created yet - fine until a satellite that needs "
                  "it actually does", level=WARN)
        else:
            custom_tle_exists = os.path.getsize(custom_tle_path) > 0
            check(f"custom_tle_file exists and is non-empty ({custom_tle_path})",
                  custom_tle_exists)

    check("rig_port is set", isinstance(cfg.get("rig_port"), int))
    has_rotor = "rot_host" in cfg and "rot_port" in cfg
    if has_rotor:
        check("rot_port is set", isinstance(cfg.get("rot_port"), int))
    else:
        import station
        if station.current():
            # a station with no rotor is a design choice (a fixed helix, say),
            # not something to warn about on every single run
            check("rotor control", True, f"none - station {station.current()!r} doesn't steer an antenna")
        else:
            check("rotor control configured", True, "none configured - running without antenna control", level=WARN)

    import lanes
    own_lanes = sorted({lanes.doppler_port(s, cfg.get("rig_port")) for s in cfg.get("satellites", [])
                        if s.get("enabled", True)} - {cfg.get("rig_port"), None})
    if own_lanes and isinstance(cfg.get("rig_port"), int):
        check("Doppler channels", True, f"main {cfg['rig_port']}, plus a separate receiver on "
              + ", ".join(str(p) for p in own_lanes) + " - read from the flowgraphs; run_passes.py starts a rigctld for each")

    import station
    if station.current():
        problems = station.cross_station_conflicts()
        check("nothing is shared with another station", not problems,
              "; ".join(problems) or "rig_port, rotor and relay/bridge ports are all distinct")
        clashes = station.cross_station_norad_clashes()
        check("no NORAD names different satellites in different stations", not clashes,
              " ".join(clashes), level=WARN if clashes else None)

    for tool, needed in (("rigctld", True), ("rotctld", has_rotor)):
        found = shutil.which(tool) is not None
        if needed:
            check(f"{tool} is installed", found,
                  "" if found else f"install libhamlib-utils (or equivalent) - {tool} not on PATH")

    for pkg in ("yaml", "skyfield"):
        try:
            __import__(pkg)
            check(f"python package '{pkg}' importable", True)
        except ImportError:
            check(f"python package '{pkg}' importable", False,
                  "pip install skyfield pyyaml --break-system-packages")

    check_filerepeater_block()

    sats = cfg.get("satellites", [])
    import station
    if sats or not station.current():
        check("at least one satellite configured", len(sats) > 0)
    else:
        # a station just created has none yet - that's a to-do, not a broken config
        check("at least one satellite configured", False,
              f"none yet in station {station.current()!r} - add one (the GUI's Add satellite..., "
              f"or add_satellite.py)", level=WARN)

    all_norads, all_ports = set(), {}
    tle_names = set()

    def collect_norads(path):
        with open(path) as f:
            lines = [l.strip() for l in f if l.strip()]
        for i in range(0, len(lines) - 2, 3):
            n = catalog_number(lines[i + 1])
            if n is not None:
                tle_names.add(n)

    if tle_exists:
        collect_norads(tle_path)
    if custom_tle_exists:
        collect_norads(custom_tle_path)

    # which satellites will use a TLE from custom_tle_file (it always beats tle_file's),
    # and how stale each is. Best effort: a malformed TLE or no skyfield just means no extra lines.
    custom_info = {}
    if custom_tle_exists and tle_exists:
        try:
            from tle_util import custom_overrides
            custom_info = {i["norad"]: i for i in custom_overrides(
                cfg, {s.get("norad") for s in sats if s.get("norad") is not None})}
        except Exception:
            custom_info = {}

    if custom_tle_exists:
        try:
            from tle_util import custom_problems
            for msg in custom_problems(custom_tle_path, [(s.get("name", "?"), s["norad"]) for s in sats
                                                         if s.get("norad") is not None]):
                check(f"custom_tle_file: {msg}", False, level=WARN)
        except Exception:
            pass

    for sat in sats:
        name = sat.get("name", "<unnamed>")
        if not sat.get("enabled", True):
            heading(f"--- {name} (disabled - skipping) ---", "sub")
            continue
        heading(f"--- {name} ---", "sub")

        for field in ("norad", "freq_hz", "script", "min_elev_deg"):
            check(f"{name}.{field} present", field in sat)

        if "record_from_elev_deg" in sat:
            fe, me = sat.get("record_from_elev_deg"), sat.get("min_elev_deg")
            check(f"{name}.record_from_elev_deg is a number from 0 up to min_elev_deg ({me})",
                  isinstance(fe, (int, float)) and not isinstance(fe, bool) and 0 <= fe < (me if isinstance(me, (int, float)) else 90),
                  f"got {fe!r}")

        if "record_lead_min" in sat:
            lead = sat.get("record_lead_min")
            check(f"{name}.record_lead_min is a number of minutes between 0 and 30",
                  isinstance(lead, (int, float)) and not isinstance(lead, bool) and 0 <= lead <= 30, f"got {lead!r}")

        uses_relay = "producer_port" in sat or "consumer_port" in sat
        if uses_relay:
            for field in ("producer_port", "consumer_port"):
                check(f"{name}.{field} present", field in sat)
        else:
            check(f"{name}: recording-only, no relay configured", True)

        freq_ok = isinstance(sat.get("freq_hz"), (int, float))
        check(f"{name}.freq_hz is numeric", freq_ok, f"got {sat.get('freq_hz')!r}")

        norad = sat.get("norad")
        if norad is not None:
            dup = norad in all_norads
            check(f"{name}.norad ({norad}) is unique", not dup)
            all_norads.add(norad)
            check(f"{name}.norad ({norad}) found in TLE file", norad in tle_names)
            global _satnogs_offline
            if not _satnogs_offline:
                import satnogs_name
                if satnogs_name.lookup(norad, timeout=4) is None:
                    _satnogs_offline = True          # no network (or SatNOGS is down): stop asking, say nothing
                else:
                    said = satnogs_name.problem(name, norad, have_tle=norad in tle_names)
                    check(f"{name}.norad ({norad}) matches the satellite SatNOGS lists under that number",
                          said is None, said or "", level=WARN if said else None)
            ci = custom_info.get(norad)
            if ci:
                stale = ci["age_days"] > 14 or ci["catalog_newer"]
                check(f"{name}: TLE comes from custom_tle_file (epoch {ci['epoch']}, "
                      f"{ci['age_days']:.1f} days old) - used in preference to tle_file",
                      not stale,
                      "" if not stale else
                      ("older than 14 days" if ci["age_days"] > 14 else
                       f"tle_file has a newer one (epoch {ci['catalog_epoch']}) but yours still wins")
                      + " - refresh the custom entry, or delete it to follow the catalog",
                      level=WARN if stale else None)

        for port_field in ("producer_port", "consumer_port"):
            p = sat.get(port_field)
            if p is not None:
                dup = p in all_ports
                check(f"{name}.{port_field} ({p}) is unique across fleet",
                      not dup, "" if not dup else f"also used by {all_ports.get(p)}")
                all_ports[p] = f"{name}.{port_field}"

        for extra in sat.get("extra_outputs", []):
            bp = extra.get("bridge_port")
            if bp is not None:
                # bridge_port is deliberately allowed to repeat across
                # satellites that feed the same downstream app (tcp_bridge.py
                # is built to share one listener across several upstream
                # connections) - only a collision with a genuinely different
                # kind of port (producer_port/consumer_port, a different
                # service entirely) is a real conflict worth failing on
                collides_with_other_kind = bp in all_ports
                check(f"{name}: extra_output '{extra.get('name', '?')}' bridge_port "
                      f"({bp}) doesn't collide with a producer_port/consumer_port",
                      not collides_with_other_kind,
                      "" if not collides_with_other_kind
                      else f"also used by {all_ports.get(bp)} - that's a real conflict, "
                           f"unlike sharing a bridge_port with another satellite's "
                           f"tcp_bridge output, which is fine")

        script = sat.get("script", "")
        grc_path = script.replace(".py", ".grc") if script else ""
        py_exists = os.path.exists(script) if script else False
        grc_exists = os.path.exists(grc_path) if grc_path else False
        check(f"{name}: {grc_path} exists", grc_exists)
        check(f"{name}: {script} exists (compiled)", py_exists,
              "" if py_exists else f"run: grcc {grc_path}")
        if py_exists and grc_exists:
            grc_is_stale = os.path.getmtime(grc_path) <= os.path.getmtime(script)
            check(f"{name}: .py is up to date with .grc", grc_is_stale,
                  "" if grc_is_stale else
                  f"{grc_path} was edited after {script} was generated - re-run grcc")

        if py_exists:
            check_embedded_modules(name, script)
            if grc_exists:
                check_compiled_record(name, script, grc_path)
                check_local_sdr(name, grc_path)

        if grc_exists:
            check_grc(name, grc_path, sat)

        # which receiver this satellite's passes use: the Doppler port its flowgraph polls. A port
        # that isn't this station's main rig_port is a second receiver (own rigctld, own Doppler),
        # which run_passes.py starts for it - so it mustn't collide with the rotor or a relay port.
        import lanes, station as _station
        lane = lanes.doppler_port(sat, cfg.get("rig_port"))
        if cfg.get("rig_port") is not None and lane != cfg["rig_port"]:
            claimed = {p for p, _ in _station._ports_in(cfg)} | ({cfg["rot_port"]} if has_rotor else set())
            clash = lane in claimed
            check(f"{name}: Doppler channel {lane} - its own receiver (read from the .grc)", not clash,
                  f"{lane} is also a rotor, relay or bridge port of this station" if clash else
                  f"separate from this station's main {cfg['rig_port']}; it can record alongside it "
                  f"when passes are paired (python3 pair_passes.py)")

    return cfg


FILEREPEATER_FORK = "https://github.com/N6RFM/gr-filerepeater_n6rfm"


def filerepeater_block_files():
    """Every installed filerepeater_AdvFileSink block definition GNU Radio Companion could load."""
    roots = [os.path.expanduser("~/.grc_gnuradio"), "/usr/share/gnuradio/grc/blocks",
             "/usr/local/share/gnuradio/grc/blocks"]
    roots += [p for p in os.environ.get("GRC_BLOCKS_PATH", "").split(os.pathsep) if p]
    found = []
    for root in roots:
        for path in sorted(glob.glob(os.path.join(root, "filerepeater_AdvFileSink*.yml"))):
            if path not in found:
                found.append(path)
    return found


def check_filerepeater_block():
    """The fork's Record On Start is a free expression (dtype: raw); upstream's is a fixed
    Yes/No dropdown. With upstream's installed, GRC silently resets 'bool(record_iq)' to the
    default 'False' on load, so --record-iq never works. Catch that before it's a mystery."""
    files = filerepeater_block_files()
    if not files:
        check("gr-filerepeater block definition found", False,
              "no filerepeater_AdvFileSink block definition in the usual GRC block folders - "
              f"install {FILEREPEATER_FORK} (not upstream gr-filerepeater); see docs/setup.md",
              level=WARN)
        return
    for path in files:
        try:
            with open(path) as f:
                block = yaml.safe_load(f) or {}
            param = next(p for p in block.get("parameters", []) if p.get("id") == "recordOnStart")
        except (OSError, yaml.YAMLError, StopIteration, AttributeError):
            check(f"{path}: has a readable recordOnStart parameter", False,
                  "can't read it - reinstall the fork: " + FILEREPEATER_FORK)
            continue
        takes_expression = param.get("dtype") == "raw" and not param.get("options")
        check(f"gr-filerepeater fork installed: Record On Start takes an expression ({path})",
              takes_expression,
              "" if takes_expression else
              f"this is upstream's fixed Yes/No block (dtype {param.get('dtype')!r}), so GRC resets "
              f"'bool(record_iq)' to 'False' and unattended IQ toggling never works. Install "
              f"{FILEREPEATER_FORK} (git clone, mkdir build, cd build, cmake .., make, "
              f"sudo make install, sudo ldconfig) and delete any other copy of this file")


def check_grc(name, grc_path, sat):
    try:
        with open(grc_path) as f:
            grc = yaml.safe_load(f)
    except yaml.YAMLError as e:
        check(f"{name}: {grc_path} parses as YAML", False, str(e))
        return
    blocks = {b["name"]: b for b in grc.get("blocks", [])}

    for var in ("freq", "nfreq"):
        if var in blocks:
            grc_val = blocks[var]["parameters"].get("value")
            try:
                match = int(float(grc_val)) == int(float(sat["freq_hz"]))
            except (TypeError, ValueError):
                match = False
            check(f"{name}: {var} in .grc matches satellites.yaml freq_hz",
                  match, f".grc={grc_val}  yaml={sat.get('freq_hz')}  (fix: python3 edit_satellite.py \"{name}\" --sync-grc)")

    import satnogs_name
    slug = os.path.splitext(os.path.basename(grc_path))[0]
    for b in blocks.values():
        base = (b.get("parameters") or {}).get("basefile")
        if base and "basedir" in (b.get("parameters") or {}):
            base = str(base).strip("'\"")
            ok = satnogs_name.names_match(base, [name, slug]) or satnogs_name.names_match(name, [base])
            check(f"{name}: IQ basefile '{base}' looks like this satellite", ok,
                  "" if ok else f"files from this flowgraph are named '{base}...' and won't be easy to tell from other "
                                f"satellites'. A leftover from the template, or a typo? Change 'basefile' in the file sink block",
                  level=WARN if not ok else None)

    sock_block = blocks.get("network_socket_pdu_0")
    uses_relay = "producer_port" in sat or "consumer_port" in sat
    if uses_relay:
        if sock_block:
            sock_type = sock_block["parameters"].get("type", "")
            check(f"{name}: network_socket_pdu type is TCP_CLIENT",
                  "TCP_CLIENT" in str(sock_type), f"got {sock_type!r}")
            sock_port = sock_block["parameters"].get("port")
            try:
                port_match = int(sock_port) == int(sat["producer_port"])
            except (TypeError, ValueError):
                port_match = False
            check(f"{name}: network_socket_pdu port matches producer_port",
                  port_match, f".grc={sock_port}  yaml={sat.get('producer_port')}")
        else:
            check(f"{name}: has a network_socket_pdu block", False,
                  "relay connection missing entirely")
    elif sock_block:
        claimed_by_extra = any(e.get("block") == "network_socket_pdu_0"
                                for e in sat.get("extra_outputs", []))
        if not claimed_by_extra:
            check(f"{name}: network_socket_pdu present but no producer_port/consumer_port "
                  f"configured", False,
                  "recording-only satellite has a live relay connection in its .grc - "
                  "either add producer_port/consumer_port to satellites.yaml, or declare "
                  "it under extra_outputs if it's a direct connection bypassing relay.py, "
                  "or remove the network_socket_pdu block if it's genuinely unused")

    dec_block = blocks.get("satellites_satellite_decoder_0")
    if dec_block:
        dec_file = dec_block["parameters"].get("file", "").strip("'\"")
        if dec_file:
            check(f"{name}: decoder file exists ({dec_file})", os.path.exists(dec_file))
        else:
            check(f"{name}: decoder file left blank (relying on norad lookup)", True, level=WARN)

    sink_block = blocks.get("filerepeater_AdvFileSink_0")
    from edit_satellite import record_iq_capable
    toggle_on = record_iq_capable(sat)   # explicit true/false, else read from this .grc's wiring
    toggle_src = ("record_iq_toggle is set" if sat.get("record_iq_toggle") is True else
                  "record_iq toggle detected from the .grc - no record_iq_toggle line needed")
    if toggle_on and sink_block is None:
        check(f"{name}: recordOnStart wired to record_iq (record_iq_toggle "
              f"is set)", False,
              f"record_iq_toggle is true, but this .grc has no "
              f"filerepeater_AdvFileSink_0 block at all - there's nothing "
              f"for the toggle to control, so run_passes.py's --record-iq "
              f"flag would have no effect on this satellite despite the "
              f"declared capability")
    elif sink_block:
        record_on_start = str(sink_block["parameters"].get("recordOnStart", ""))
        if toggle_on:
            # this satellite's Record On Start is meant to be the expression
            # bool(record_iq) - a runtime-controllable Parameter block, not a
            # fixed literal - so check that it's actually wired to record_iq,
            # not that it equals the old literal True
            wired = "record_iq" in record_on_start
            check(f"{name}: recordOnStart wired to record_iq ({toggle_src})", wired,
                  f"got {record_on_start!r} - expected something like "
                  f"bool(record_iq) so run_passes.py's --record-iq flag can "
                  f"actually control this satellite")
            if wired:
                # the text says bool(record_iq), but does a Parameter block
                # actually named record_iq exist, and is it enabled? GRC
                # excludes disabled blocks from the compiled output
                # entirely, so a disabled Parameter block here would likely
                # fail to compile at all despite this text looking correct
                param_block = blocks.get("record_iq")
                if param_block is None:
                    check(f"{name}: record_iq Parameter block actually exists",
                          False,
                          f"recordOnStart references record_iq, but no block "
                          f"named record_iq exists in this .grc at all - "
                          f"grcc will fail to compile this flowgraph")
                else:
                    state = param_block.get("states", {}).get("state", "enabled")
                    check(f"{name}: record_iq Parameter block is enabled",
                          state == "enabled",
                          f"got state={state!r} - a disabled block is excluded "
                          f"from the compiled output entirely, so this would "
                          f"likely fail to compile despite recordOnStart's "
                          f"text looking correct")
        elif "record_iq" in record_on_start:
            # wired for the toggle, but explicitly opted out with record_iq_toggle: false
            default = (blocks.get("record_iq") or {}).get("parameters", {}).get("value", "?")
            check(f"{name}: record_iq_toggle is false, but the .grc is wired for it", True,
                  f"run_passes.py never passes --record-iq for this satellite, so recording "
                  f"follows the record_iq parameter's own default ({default}) - delete the "
                  f"record_iq_toggle: false line to let run_passes.py control it", level=WARN)
        else:
            is_true = record_on_start.lower() == "true"
            check(f"{name}: recordOnStart is True", is_true,
                  "" if is_true else f"got {record_on_start!r} - this satellite isn't toggle-capable "
                  f"(its .grc isn't wired for record_iq), so Record On Start must be plain True")

    check_extra_outputs(name, blocks, sat)


EMBEDDED_IMPORT = re.compile(r"^import\s+(\w+)\s+as\s+\w+\s*#\s*embedded python block", re.M)


def check_embedded_modules(name, script):
    """A compiled flowgraph IMPORTS the module GRC generates for each embedded Python block
    (rig_freq_poller, say) - <id>_<block>.py, found next to the script. Missing, it compiles
    fine and then dies at launch with ModuleNotFoundError: the kind of failure that otherwise
    only shows up mid-pass. Reads the imports from the compiled script itself, the authority
    on what it actually needs."""
    try:
        with open(script) as f:
            mods = EMBEDDED_IMPORT.findall(f.read())
    except OSError:
        return
    if not mods:
        return
    folder = os.path.dirname(script) or "."
    missing = [m for m in mods if not os.path.exists(os.path.join(folder, m + ".py"))]
    check(f"{name}: embedded-block modules sit next to {script} ({', '.join(mods)})", not missing,
          "" if not missing else
          f"missing {', '.join(m + '.py' for m in missing)} - the flowgraph imports "
          f"{'it' if len(missing) == 1 else 'them'} at launch and would die with ModuleNotFoundError. "
          f"Regenerate it: ./regen_all.sh (or grcc -o {folder} {script.replace('.py', '.grc')})")


def check_local_sdr(name, grc_path):
    """With an sdr.local.yaml in this station (python3 set_sdr.py), a flowgraph opening a different
    device string for the same driver is almost always a serial number copied from another
    computer - it would open the wrong radio, or none."""
    import sdr_local
    local = sdr_local.load_local()
    if not local:
        return
    try:
        with open(grc_path, newline="") as f:
            dev = sdr_local.grc_source_args(f.read())
    except OSError:
        return
    want = local.get(sdr_local.driver_of(dev) or "")
    if not dev or not want:
        return
    same = sdr_local.same_device(dev, want)
    check(f"{name}: SDR device matches this computer's {sdr_local.LOCAL_FILE}", same,
          "" if same else
          f"the flowgraph opens '{dev}' but this computer's setting is '{want}'. If this computer's is right, "
          f"fix the flowgraph's device string (in GRC, or: sed -i 's|args: {dev}|args: {want}|' {grc_path}) and recompile",
          level=None if same else WARN)


def check_compiled_record(name, script, grc_path):
    """The compiled script must pass the .grc's Record On Start expression to the file sink.
    Compiled while GRC knew only the stock gr-filerepeater block (a fixed Yes/No dropdown), an
    expression such as bool(record_iq) silently becomes a literal False: the .grc looks right,
    --record-iq 1 is accepted, and a whole pass records nothing. Reads the compiled script, the
    authority on what actually runs (the same test run_passes.py repeats before every pass)."""
    import passcheck
    frozen, wanted = passcheck.compiled_record_state(script, grc_path)
    if wanted is None or wanted in ("False", "0"):
        return                              # nothing to compare, or recording deliberately off in the .grc
    check(f"{name}: compiled {script} passes Record On Start through ({wanted})", not frozen,
          "" if not frozen else
          f"the .grc says recordOnStart: {wanted} but the compiled script has a literal "
          f"False - it will never record, whatever --record-iq says. It was compiled before "
          f"the gr-filerepeater_n6rfm fork was installed, or GRC is still using its "
          f"cached copy of the old block. Fix: rm -rf ~/.cache/grc_gnuradio, then "
          f"recompile: grcc -o {os.path.dirname(script) or '.'} {grc_path}")


def check_extra_outputs(name, blocks, sat):
    """Validates satellites.yaml's optional extra_outputs list against the
    real .grc - for satellites with a second (or third) live output that
    a specific downstream app connects to directly, bypassing relay.py
    entirely. relay.py is a plain TCP byte-forwarder; a protocol like
    ZeroMQ PUB/SUB already handles the connect/disconnect robustness
    relay.py exists to provide for raw TCP, so there's no reason to route
    it through the relay - this just lets preflight.py catch the .grc and
    satellites.yaml drifting apart the same way it already does for the
    primary producer_port/consumer_port pair."""
    for extra in sat.get("extra_outputs", []):
        out_name = extra.get("name", "?")
        block_name = extra.get("block")
        block = blocks.get(block_name)
        if not block:
            check(f"{name}: extra_output '{out_name}' block '{block_name}' found in .grc",
                  False, "not found - check the block name matches exactly")
            continue

        protocol = extra.get("protocol")
        if protocol == "zeromq_pub":
            # not a bug - just nothing to validate. PUB/SUB is
            # fire-and-forget with no listener-side infrastructure to
            # configure, so nothing in this toolkit ever reads this
            # address at runtime; it's pure documentation with no
            # functional payoff. Existing entries like this are harmless
            # leftovers, not something to flag - but suggest_extra_outputs.py
            # won't offer to create new ones, since there's no reason to.
            continue
        elif protocol in ("tcp_server", "tcp_client", "tcp_bridge"):
            grc_port = block["parameters"].get("port")
            try:
                port_match = int(grc_port) == int(extra.get("port"))
            except (TypeError, ValueError):
                port_match = False
            check(f"{name}: extra_output '{out_name}' port matches satellites.yaml",
                  port_match, f".grc={grc_port}  yaml={extra.get('port')}")
            # tcp_bridge's underlying .grc block is always a TCP_SERVER -
            # tcp_bridge.py is the one that connects out to it as a client, not
            # the flowgraph itself
            expected_type = "TCP_CLIENT" if protocol == "tcp_client" else "TCP_SERVER"
            grc_type = block["parameters"].get("type", "")
            check(f"{name}: extra_output '{out_name}' type is {expected_type}",
                  expected_type in str(grc_type), f"got {grc_type!r}")
            if protocol == "tcp_bridge":
                check(f"{name}: extra_output '{out_name}' has bridge_port set",
                      "bridge_port" in extra,
                      "tcp_bridge needs a bridge_port - that's what the real "
                      "downstream consumer should connect to, since tcp_bridge.py "
                      "sits between it and the flowgraph's own TCP_SERVER")
        else:
            check(f"{name}: extra_output '{out_name}' has a recognized protocol",
                  False, f"unknown protocol {protocol!r} - expected tcp_server, "
                         f"tcp_client, tcp_bridge, or zeromq_pub")


def live_check(cfg, only=None, duration=8):
    heading("\n=== Live checks (launches real flowgraphs briefly) ===")
    for sat in cfg["satellites"]:
        if only and sat["name"] != only:
            continue
        name = sat["name"]
        if not sat.get("enabled", True):
            heading(f"--- {name} (disabled - skipping) ---", "sub")
            continue
        heading(f"--- {name} live test ---", "sub")

        uses_relay = "producer_port" in sat or "consumer_port" in sat

        if not uses_relay:
            # recording-only satellite - nothing to bind or connect to, just
            # confirm the flowgraph itself starts and doesn't crash
            proc = subprocess.Popen([sys.executable, "-u", sat["script"]],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True)
            time.sleep(min(duration, 8))
            alive = proc.poll() is None
            if not alive:
                out = proc.stdout.read() if proc.stdout else ""
                check(f"{name}: flowgraph did not crash", False,
                      out.strip().splitlines()[-1] if out.strip() else "exited early")
            else:
                check(f"{name}: flowgraph did not crash", True)
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            time.sleep(2)
            continue

        # stand in for relay.py's producer-side listener, unless relay.py
        # is already running and already owns this port - in that case,
        # just confirm the flowgraph doesn't crash; we can't also verify
        # the connection without relay.py exposing that itself.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        port_owned_by_relay = False
        try:
            listener.bind(("127.0.0.1", sat["producer_port"]))
            listener.listen(1)
            listener.settimeout(duration)
        except OSError as e:
            if "Address already in use" in str(e):
                check(f"{name}: producer_port {sat['producer_port']} already bound "
                      f"(relay.py appears to be running)", True, level=WARN)
                port_owned_by_relay = True
            else:
                check(f"{name}: can bind test listener on producer_port {sat['producer_port']}",
                      False, str(e))
                continue

        proc = subprocess.Popen([sys.executable, "-u", sat["script"]],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True)

        if port_owned_by_relay:
            # can't verify the connection itself without relay.py's
            # cooperation - just give the flowgraph a moment, then check
            # it's still alive.
            time.sleep(min(duration, 5))
            check(f"{name}: connection check skipped (stop relay.py to test this directly)",
                  True, level=WARN)
        else:
            connected = False
            try:
                conn, _ = listener.accept()
                connected = True
                conn.close()
            except socket.timeout:
                pass
            finally:
                listener.close()
            check(f"{name}: flowgraph connects to relay as TCP_CLIENT", connected,
                  "" if connected else "no connection arrived within timeout - "
                                         "check network_socket_pdu type/port")

        alive = proc.poll() is None
        if not alive:
            out = proc.stdout.read() if proc.stdout else ""
            check(f"{name}: flowgraph did not crash", False,
                  out.strip().splitlines()[-1] if out.strip() else "exited early")
        else:
            check(f"{name}: flowgraph did not crash", True)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        time.sleep(2)  # let the SDR device release before the next satellite


def main():
    import station
    station.enter()
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", "-v", action="store_true",
                     help="show every check that passed too (by default only warnings and failures are shown)")
    ap.add_argument("--live", action="store_true",
                     help="also briefly launch each flowgraph (uses real SDR hardware)")
    ap.add_argument("--only", help="with --live, test only this satellite name")
    ap.add_argument("--duration", type=int, default=8,
                     help="seconds to wait for the relay connection in --live mode")
    args = ap.parse_args()
    global VERBOSE
    VERBOSE = args.verbose

    # Runs unconditionally, not just under doctor.py --fix: a stray compile
    # (grcc writes to cwd, not the .grc's own folder - see doctor.py for the
    # full explanation) otherwise surfaces here anyway, as a confusing
    # "flowgraphs/X.py doesn't exist" a few checks below, even though the
    # file exists and compiled fine - it's just sitting in the wrong place.
    # Fixing it first, always, means that failure mode can't happen instead
    # of requiring a separate, easy-to-forget "doctor.py --fix" step first.
    from doctor import check_stray_compiled_files
    check_stray_compiled_files(fix=True)

    cfg = static_checks(CONFIG_PATH)

    if os.path.exists(SCHEDULE_PATH) and cfg:
        heading("\n=== schedule.yaml checks ===")
        try:
            with open(SCHEDULE_PATH) as f:
                sched = yaml.safe_load(f)
            check("schedule.yaml parses as YAML", True)
            known = {s["norad"] for s in cfg["satellites"]}
            for p in sched.get("passes", []):
                check(f"schedule entry for {p.get('name')} has a known norad",
                      p.get("norad") in known)
            # paired passes (pair_passes.py): the leader has to exist and the pairing has to hold, or
            # run_passes.py quietly ignores it and the two just take turns as ever
            import lanes
            sat_lane = {s["norad"]: lanes.doppler_port(s, cfg.get("rig_port")) for s in cfg["satellites"]
                        if s.get("enabled", True)}
            lane_of = lambda p: sat_lane.get(p["norad"], cfg.get("rig_port"))
            approved = [p for p in sched.get("passes", []) if p.get("approved")]
            by_ref = {lanes.pass_ref(p): p for p in approved}
            for p in sched.get("passes", []):
                if not p.get("rides_with"):
                    continue
                fault = lanes.pair_fault(p, by_ref, lane_of) if p.get("approved") else "this pass isn't approved"
                if fault:
                    check(f"pairing: {p['name']} at {p['aos']} rides with {p['rides_with']}", False,
                          f"{fault} - run_passes.py will ignore this pairing", level=WARN)
                else:
                    lead = by_ref[p["rides_with"]]
                    check(f"pairing: {p['name']} at {p['aos']} rides with {lead['name']}", True,
                          f"{lead['name']} steers the beam; each records on its own receiver with its own Doppler")
        except yaml.YAMLError as e:
            check("schedule.yaml parses as YAML", False, str(e))

    if args.live and cfg:
        live_check(cfg, only=args.only, duration=args.duration)

    n_fail = sum(1 for s, _, _ in results if s == FAIL)
    n_warn = sum(1 for s, _, _ in results if s == WARN)
    n_pass = sum(1 for s, _, _ in results if s == PASS)
    print(f"\n{n_pass} passed, {n_warn} warnings, {n_fail} failed.")
    if not VERBOSE and n_pass:
        print("(Only warnings and failures are listed above. Add --verbose to see every check that passed.)")
    print("Preflight finished.")
    sys.stdout.flush()
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
