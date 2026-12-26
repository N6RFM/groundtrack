#!/usr/bin/env python3
"""Keeps a flowgraph's `freq` and `nfreq` variables in step with its satellites.yaml freq_hz.

satellites.yaml says what frequency a satellite is on (run_passes uses it for the Doppler correction) and the .grc says what the
flowgraph tunes to; nothing used to keep the two equal, and GRC's "Generate" / the GUI's "Regenerate .grc" only recompile whatever
the .grc already holds. `edit_satellite.py --freq` now calls this after changing the yaml, and `edit_satellite.py NAME --sync-grc`
repairs a flowgraph that has drifted (the doctor check "freq in .grc matches satellites.yaml freq_hz" says when).

Only a plain number in the variable's value is changed, by editing that one line of the file as text, so nothing else in the
.grc (comments, layout, other blocks) is touched. A value that is an expression (for example `freq + 5000`) is left alone and reported.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

VARS = ("freq", "nfreq")
_NUM = re.compile(r"^(\s*value:\s*)(['\"]?)([0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?)\2\s*$")
_BLOCK = re.compile(r"^- name:\s*(\S+)\s*$")


def grc_path_for(sat):
    """The .grc next to this satellite's script (satellites.yaml `script: flowgraphs/x.py`), or None."""
    script = str((sat or {}).get("script") or "")
    return script[:-3] + ".grc" if script.endswith(".py") else None


def read_vars(grc_path):
    """{'freq': '436960000', ...} for the freq / nfreq blocks the .grc has; {} when it can't be read."""
    try:
        with open(grc_path) as f:
            grc = yaml.safe_load(f)
        blocks = {b["name"]: b for b in grc.get("blocks", [])}
        return {v: str(blocks[v]["parameters"].get("value")) for v in VARS if v in blocks}
    except (OSError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return {}


def sync(grc_path, freq_hz):
    """Sets `freq` and `nfreq` in the .grc to freq_hz. Returns (changed, left, error):
    changed = [(var, old, new)], left = [(var, why)] for variables it did not change, error = text or None (then nothing was written)."""
    try:
        with open(grc_path) as f:
            text = f.read()
    except OSError as e:
        return [], [], f"cannot read {grc_path}: {e}"
    present = read_vars(grc_path)
    if not present:
        return [], [], None             # no freq / nfreq variable in this flowgraph: nothing to keep in step
    new = str(int(round(float(freq_hz))))
    lines = text.split("\n")
    starts = [i for i, l in enumerate(lines) if l.startswith("- ")]
    changed, left = [], []
    for var in present:
        idx = next((i for i in starts if _BLOCK.match(lines[i]) and _BLOCK.match(lines[i]).group(1) == var), None)
        if idx is None:
            left.append((var, "block layout not recognised - change it in GRC"))
            continue
        end = next((i for i in starts if i > idx), len(lines))
        for j in range(idx, end):
            if lines[j].startswith("    value:"):
                m = _NUM.match(lines[j])
                if not m:
                    left.append((var, f"its value is an expression ({lines[j].split(':', 1)[1].strip()}), not a number - change it in GRC"))
                elif m.group(3) == new:
                    pass
                else:
                    changed.append((var, m.group(3), new))
                    lines[j] = f"{m.group(1)}{m.group(2)}{new}{m.group(2)}"
                break
        else:
            left.append((var, "no value line found - change it in GRC"))
    if not changed:
        return [], left, None
    out = "\n".join(lines)
    try:                                           # the edited file must still parse, with the values we meant
        back = yaml.safe_load(out)
        names = {c[0] for c in changed}
        got = {b["name"]: str(b["parameters"].get("value")) for b in back["blocks"] if b.get("name") in names}
        if any(got.get(v) != n for v, _o, n in changed):
            return [], left, "the edited file did not read back as expected; nothing was written"
    except Exception as e:
        return [], left, f"the edited file did not parse ({e}); nothing was written"
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(grc_path)) or ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(out)
        shutil.copymode(grc_path, tmp)
        os.replace(tmp, grc_path)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return [], left, f"cannot write {grc_path}: {e}"
    return changed, left, None


def compile_grc(grc_path):
    """Recompiles the .grc with grcc into its own folder (as the GUI's Regenerate does). Returns (ok, message)."""
    if not shutil.which("grcc"):
        return False, "grcc is not installed here - recompile it with Regenerate .grc in the GUI (or grcc -o flowgraphs " + grc_path + ")"
    r = subprocess.run(["grcc", "-o", os.path.dirname(grc_path) or ".", grc_path], capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"grcc failed (exit {r.returncode}): " + (r.stderr or r.stdout).strip()[-400:]
    try:                                           # an embedded block's module can land in the current folder: move it as the GUI does
        import contextlib
        import io
        import doctor
        with contextlib.redirect_stdout(io.StringIO()):
            doctor.check_stray_compiled_files(fix=True)
    except Exception:
        pass
    return True, f"recompiled {grc_path[:-4] + '.py'}"


def sync_and_compile(sat, freq_hz=None, say=print):
    """The whole job for one satellite entry: edit the .grc's freq / nfreq, recompile when something changed. Returns True when the
    flowgraph is now consistent with freq_hz (or there was nothing to do), False when a person has to look at it."""
    grc = grc_path_for(sat)
    hz = sat.get("freq_hz") if freq_hz is None else freq_hz
    if not grc or not os.path.exists(grc):
        say(f"  no .grc found for {sat.get('name')} ({grc or 'no script'}): nothing to keep in step")
        return True
    if hz is None:
        return True
    changed, left, err = sync(grc, hz)
    if err:
        say(f"  .grc NOT changed: {err}")
        return False
    for var, old, new in changed:
        say(f"  {grc}: {var} {old} -> {new}")
    for var, why in left:
        say(f"  {grc}: {var} left as it is: {why}")
    ok = not left
    if changed:
        done, msg = compile_grc(grc)
        say(f"  {msg}")
        ok = ok and done
    elif not left:
        say(f"  {grc}: freq / nfreq already {int(round(float(hz)))} - nothing to change")
    return ok


if __name__ == "__main__":
    sys.exit("run: python3 edit_satellite.py NAME --sync-grc")
