#!/usr/bin/env python3
"""
Edit an existing satellite's fields in satellites.yaml.

Only ever touches satellites.yaml - never the .grc. Automated .grc
editing has repeatedly proven fragile (a stray leftover block here, a
wrong internal id there) in ways GRC's own editor doesn't have. If a
change here (a new frequency, a different NORAD) needs the .grc updated
to match, that's a deliberate manual step in GRC itself - this script
tells you when that's the case rather than trying to do it for you.

Only touches fields you actually pass. Leaves everything else alone.

Usage:
    python3 edit_satellite.py NAME --norad 12345
    python3 edit_satellite.py NAME --norad 12345 --allow-duplicate-norad
        # second entry for a satellite another entry already has (e.g. same
        # satellite on a different frequency); keep only one of them enabled
    python3 edit_satellite.py NAME --freq 437443000
        # also sets freq / nfreq in NAME's .grc to the same value and recompiles it (--no-grc leaves the .grc alone)
    python3 edit_satellite.py NAME --sync-grc
        # makes NAME's .grc freq / nfreq equal to its freq_hz now (repairs the doctor "freq in .grc matches" failure)
    python3 edit_satellite.py NAME --min-elev 20
    python3 edit_satellite.py NAME --record-lead 3
        # start NAME's flowgraph and IQ recording 3 minutes before the scheduled AOS (0 removes it; 0 to 30)
    python3 edit_satellite.py NAME --producer-port 9107 --consumer-port 8107
    python3 edit_satellite.py NAME --priority 5
        # wins an overlap with any satellite of lower priority (default 0) on the same
        # receiver: plan_passes.py keeps this one and skips the other, with no question
    python3 edit_satellite.py NAME --enabled
    python3 edit_satellite.py NAME --record-iq-toggle
        # marks that NAME's .grc has a record_iq Parameter block wired up,
        # so run_passes.py's --record-iq flag can actually control it
    python3 edit_satellite.py NAME --disabled

    # extra_outputs - a satellite with a second live output that a
    # specific downstream app connects to directly, bypassing relay.py
    # (see check_extra_outputs() in preflight.py for the full rationale).
    # Adding with a name that already exists on this satellite replaces
    # that entry rather than duplicating it, so re-running the same
    # command with a corrected value is safe. This still only ever
    # touches satellites.yaml - if the .grc's block itself needs to
    # change (its name, port, or address), that's a separate edit in
    # GRC, same as everything else here.
    python3 edit_satellite.py NAME --extra-output-name ssdv_viewer \\
        --extra-output-protocol tcp_server \\
        --extra-output-block network_socket_pdu_0 --extra-output-port 9985

    python3 edit_satellite.py NAME --extra-output-name ssdv_viewer \\
        --extra-output-protocol tcp_bridge \\
        --extra-output-block network_socket_pdu_0 \\
        --extra-output-port 9985 --extra-output-bridge-port 19985

    python3 edit_satellite.py NAME --remove-extra-output ssdv_viewer
"""

import argparse
import sys
import yaml

CONFIG_PATH = "satellites.yaml"


def record_iq_wiring_problem(sat):
    """Returns None if this satellite's .grc is genuinely wired for the
    record_iq toggle, else a plain-language description of what's missing.
    Mirrors preflight.py's own lookups exactly (same block names, same
    substring test) so this tool and preflight can never disagree - a flag
    set here that preflight then fails on would be worse than no check.

    Declaring record_iq_toggle without the wiring isn't harmless: run_passes.py
    would pass --record-iq to a flowgraph that doesn't accept it, and every
    launch of that satellite would die instantly on an argument error."""
    script = sat.get("script", "")
    grc_path = script.replace(".py", ".grc") if script else ""
    if not grc_path:
        return "this satellite has no script: set in satellites.yaml"
    return grc_wiring_problem(grc_path)


def grc_wiring_problem(grc_path):
    """The same check, given the .grc path directly - also used by
    wire_record_iq.py to verify its own edit before and after writing it."""
    try:
        with open(grc_path) as f:
            grc = yaml.safe_load(f)
    except FileNotFoundError:
        return f"{grc_path} doesn't exist yet - build the flowgraph first"
    blocks = {b["name"]: b for b in grc.get("blocks", [])}
    sink = blocks.get("filerepeater_AdvFileSink_0")
    if sink is None:
        return (f"{grc_path} has no filerepeater_AdvFileSink_0 block, so there's "
                f"nothing for the toggle to control")
    record_on_start = str(sink["parameters"].get("recordOnStart", ""))
    if "record_iq" not in record_on_start:
        return (f"the Advanced File Sink's Record On Start in {grc_path} is "
                f"{record_on_start!r}, not an expression using record_iq "
                f"(e.g. bool(record_iq))")
    param = blocks.get("record_iq")
    if param is None:
        return (f"Record On Start references record_iq, but {grc_path} has no "
                f"block named record_iq (a Parameter block, type int)")
    state = param.get("states", {}).get("state", "enabled")
    if state != "enabled":
        return (f"the record_iq Parameter block in {grc_path} is {state} - GRC "
                f"leaves disabled blocks out of the compiled script")
    return None


def record_iq_capable(sat):
    """Whether run_passes.py may hand this satellite --record-iq, and whether the
    queue tools treat it as toggleable.

    The .grc itself says whether it's wired, so by default THAT decides - not a
    hand-maintained line in satellites.yaml. Making every way of creating an entry
    (the GUI checkbox, the add/template flags, the planner's prompt, a hand edit, a
    flowgraph you built yourself) remember to repeat a fact the .grc already states
    was a standing trap: forgetting it showed up only as a bare 'recordOnStart is
    True' preflight failure, and a satellite that silently never recorded IQ.

    An explicit record_iq_toggle: true / false still wins - false is the opt-out.
    Anything that isn't a plain boolean is never guessed at (preflight reports it)."""
    explicit = sat.get("record_iq_toggle")
    if isinstance(explicit, bool):
        return explicit
    if explicit is not None:
        return False
    grc_path = str(sat.get("script") or "").replace(".py", ".grc")
    if not grc_path.endswith(".grc"):
        return False
    try:
        return grc_wiring_problem(grc_path) is None
    except (yaml.YAMLError, AttributeError, TypeError, OSError):
        return False


def _norad_arg(text):
    import argparse
    from tle_number import parse_norad
    try:
        return parse_norad(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def main():
    import station
    station.enter()
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="satellite name to edit, exactly as it appears in satellites.yaml")
    ap.add_argument("--norad", type=_norad_arg, default=None)
    ap.add_argument("--allow-duplicate-norad", action="store_true",
                    help="let --norad reuse a NORAD number another entry already has - for a "
                         "second entry of the same satellite on a different frequency or "
                         "decode approach. Only one of the entries may be enabled at a time "
                         "(the scheduler keys on NORAD); preflight fails if two are")
    ap.add_argument("--freq", type=int, default=None, help="downlink frequency in Hz (also sets freq / nfreq in its .grc and recompiles it)")
    ap.add_argument("--no-grc", action="store_true", help="with --freq: change satellites.yaml only, leave the .grc alone")
    ap.add_argument("--sync-grc", action="store_true",
                    help="make this satellite's .grc freq / nfreq equal to its satellites.yaml freq_hz and recompile (no other change)")
    ap.add_argument("--min-elev", type=float, default=None)
    ap.add_argument("--record-lead", type=float, default=None, metavar="MIN",
                    help="start the flowgraph (and its IQ recording) this many minutes before the scheduled AOS, "
                         "0 to 30; --record-lead 0 removes the setting")
    ap.add_argument("--priority", type=int, default=None,
                     help="who wins when two passes overlap on the same receiver: the higher number is "
                          "kept and the other skipped, with no question asked (default 0 for everyone; "
                          "equal priorities still ask / warn). --priority 0 removes the setting")
    ap.add_argument("--producer-port", type=int, default=None)
    ap.add_argument("--consumer-port", type=int, default=None)
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--enabled", action="store_true")
    group.add_argument("--disabled", action="store_true")
    group2 = ap.add_mutually_exclusive_group()
    group2.add_argument("--record-iq-toggle", action="store_true",
                         help="mark that this satellite's .grc has a record_iq "
                              "Parameter block wired to its Advanced File Sink's "
                              "Record on Start field - lets run_passes.py's "
                              "--record-iq flag actually control this satellite")
    group2.add_argument("--no-record-iq-toggle", action="store_true",
                         help="this satellite's .grc has no such toggle - "
                              "run_passes.py's --record-iq flag won't be passed to it")

    ap.add_argument("--extra-output-name", default=None,
                     help="add/replace an extra_outputs entry with this name")
    ap.add_argument("--extra-output-protocol",
                     choices=["tcp_server", "tcp_client", "tcp_bridge"],
                     default=None)
    ap.add_argument("--extra-output-block", default=None,
                     help="the block's exact name in the .grc, e.g. network_socket_pdu_0")
    ap.add_argument("--extra-output-port", type=int, default=None,
                     help="the flowgraph's own port")
    ap.add_argument("--extra-output-bridge-port", type=int, default=None,
                     help="for tcp_bridge only - what the real downstream consumer "
                          "connects to (tcp_bridge.py sits between it and --extra-output-port)")
    ap.add_argument("--remove-extra-output", default=None, metavar="NAME",
                     help="remove the named extra_outputs entry")

    args = ap.parse_args()

    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    sats = cfg.get("satellites", [])

    sat = next((s for s in sats if s["name"] == args.name), None)
    if sat is None:
        names = ", ".join(s["name"] for s in sats)
        sys.exit(f"No satellite named {args.name!r} in {CONFIG_PATH}. Configured: {names}")

    changes = []
    grc_note_needed = False
    schedule_norads = set()     # whose queued passes this edit invalidates (see schedule_sync.py)
    priority_changed = False

    if args.norad is not None and args.norad != sat.get("norad"):
        others = [s for s in sats if s is not sat and s.get("norad") == args.norad]
        if others and not args.allow_duplicate_norad:
            sys.exit(f"NORAD {args.norad} is already used by {', '.join(s['name'] for s in others)} - "
                     f"refusing. If this is the same satellite on another frequency, add "
                     f"--allow-duplicate-norad (keep only one of the entries enabled).")
        if others:
            live = [s["name"] for s in others if s.get("enabled", True)]
            print(f"NOTE: NORAD {args.norad} is shared with {', '.join(s['name'] for s in others)} "
                  f"- same satellite, same orbit, so both get identical pass times.")
            if live and sat.get("enabled", True):
                print(f"WARNING: {', '.join(live)} and {args.name} are both enabled. The scheduler "
                      f"treats NORAD as the satellite's identity, so only one would be planned "
                      f"and preflight will fail. Disable one: "
                      f"python3 edit_satellite.py <NAME> --disabled")
        changes.append(f"norad: {sat.get('norad')} -> {args.norad}")
        schedule_norads.update({sat.get('norad'), args.norad})
        sat["norad"] = args.norad
        grc_note_needed = True

    freq_changed = False
    if args.freq is not None and args.freq != sat.get("freq_hz"):
        changes.append(f"freq_hz: {sat.get('freq_hz')} -> {args.freq}")
        sat["freq_hz"] = args.freq
        freq_changed = True
        grc_note_needed = args.no_grc      # otherwise the .grc is brought along below

    if args.min_elev is not None and args.min_elev != sat.get("min_elev_deg"):
        changes.append(f"min_elev_deg: {sat.get('min_elev_deg')} -> {args.min_elev}")
        schedule_norads.add(sat.get('norad'))
        sat["min_elev_deg"] = args.min_elev

    if args.record_lead is not None:
        if not 0 <= args.record_lead <= 30:
            sys.exit("--record-lead must be from 0 to 30 minutes")
        old = float(sat.get("record_lead_min", 0) or 0)
        if args.record_lead != old:
            changes.append(f"record_lead_min: {old:g} -> {args.record_lead:g}")
            if args.record_lead == 0:
                sat.pop("record_lead_min", None)
            else:
                sat["record_lead_min"] = int(args.record_lead) if args.record_lead == int(args.record_lead) else args.record_lead

    if args.priority is not None and args.priority != int(sat.get("priority", 0) or 0):
        changes.append(f"priority: {sat.get('priority', 0)} -> {args.priority}")
        priority_changed = True
        if args.priority == 0:
            sat.pop("priority", None)
        else:
            sat["priority"] = args.priority

    for port_field, arg_val in (("producer_port", args.producer_port),
                                 ("consumer_port", args.consumer_port)):
        if arg_val is not None and arg_val != sat.get(port_field):
            if any(s is not sat and s.get(port_field) == arg_val for s in sats):
                sys.exit(f"{port_field} {arg_val} is already used by another satellite - refusing")
            changes.append(f"{port_field}: {sat.get(port_field)} -> {arg_val}")
            sat[port_field] = arg_val
            grc_note_needed = True

    if args.enabled:
        if sat.get("enabled", True) is not True:
            changes.append("enabled: false -> true")
            schedule_norads.add(sat.get('norad'))
        sat["enabled"] = True
    elif args.disabled:
        if sat.get("enabled", True) is not False:
            changes.append("enabled: true -> false")
            schedule_norads.add(sat.get('norad'))
        sat["enabled"] = False

    if args.record_iq_toggle:
        problem = record_iq_wiring_problem(sat)
        if problem:
            sys.exit(f"Refusing to set record_iq_toggle for {args.name}: {problem}.\n"
                     f"Wire the .grc first - python3 wire_record_iq.py {args.name} "
                     f"does it in one step (see docs/adding-satellites.md, "
                     f"'Toggling IQ recording') - recompile with ./regen_all.sh, "
                     f"then run this again. Nothing was changed.")
        if sat.get("record_iq_toggle", False) is not True:
            changes.append("record_iq_toggle: false -> true")
        sat["record_iq_toggle"] = True
    elif args.no_record_iq_toggle:
        if sat.get("record_iq_toggle", False) is not False:
            changes.append("record_iq_toggle: true -> false")
        sat["record_iq_toggle"] = False

    if args.remove_extra_output:
        existing = sat.get("extra_outputs", [])
        before = len(existing)
        sat["extra_outputs"] = [e for e in existing if e.get("name") != args.remove_extra_output]
        after = len(sat["extra_outputs"])
        if after == before:
            sys.exit(f"No extra_output named {args.remove_extra_output!r} on {args.name}")
        changes.append(f"removed extra_output '{args.remove_extra_output}'")
        if not sat["extra_outputs"]:
            del sat["extra_outputs"]

    if args.extra_output_name:
        if not args.extra_output_protocol or not args.extra_output_block:
            sys.exit("--extra-output-name needs --extra-output-protocol and "
                      "--extra-output-block too")
        if args.extra_output_port is None:
            sys.exit(f"protocol {args.extra_output_protocol} needs --extra-output-port")
        if args.extra_output_protocol == "tcp_bridge" and args.extra_output_bridge_port is None:
            sys.exit("protocol tcp_bridge also needs --extra-output-bridge-port - "
                      "that's what the real downstream consumer connects to")

        entry = {
            "name": args.extra_output_name,
            "protocol": args.extra_output_protocol,
            "block": args.extra_output_block,
            "port": args.extra_output_port,
        }
        if args.extra_output_protocol == "tcp_bridge":
            entry["bridge_port"] = args.extra_output_bridge_port

        existing = sat.setdefault("extra_outputs", [])
        replaced = False
        for i, e in enumerate(existing):
            if e.get("name") == args.extra_output_name:
                existing[i] = entry
                replaced = True
                break
        if not replaced:
            existing.append(entry)
        changes.append(f"{'replaced' if replaced else 'added'} extra_output "
                        f"'{args.extra_output_name}'")

    if not changes and not args.sync_grc:
        print(f"No changes given for {args.name} - nothing to do.")
        return

    if changes:
        with open(CONFIG_PATH, "w") as f:
            yaml.dump(cfg, f, sort_keys=False, default_flow_style=False)

        print(f"Updated {args.name} in {CONFIG_PATH}:")
        for c in changes:
            print(f"  {c}")

    if (freq_changed and not args.no_grc) or args.sync_grc:
        import grc_freq
        print(f"\nKeeping {args.name}'s flowgraph in step with freq_hz {sat.get('freq_hz')}:")
        if not grc_freq.sync_and_compile(sat):
            print(f"  (the flowgraph needs a look: open it in GRC, set freq and nfreq to {sat.get('freq_hz')}, Generate)")
            grc_note_needed = True

    if schedule_norads:
        import schedule_sync
        msg = schedule_sync.sync(schedule_norads)
        if msg:
            print(f"\n{msg}")
    if priority_changed and sat.get("norad") not in schedule_norads:
        import schedule_sync
        msg = schedule_sync.sync_priority(sat.get("norad"))
        if msg:
            print(f"\n{msg}")

    if grc_note_needed:
        print(f"\nNote: this only updates satellites.yaml, not the .grc. If the norad, "
              f"frequency, or ports need to match in flowgraphs/*.grc too, open it in GRC "
              f"and update those blocks by hand.")

    if args.extra_output_name or args.remove_extra_output:
        print(f"\nNote: this only updates satellites.yaml. If the .grc's actual block "
              f"(name, port, or address) needs to change too, edit that separately in GRC - "
              f"this never touches .grc content.")


if __name__ == "__main__":
    main()
