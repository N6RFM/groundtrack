#!/usr/bin/env python3
"""check_alignment.py - are groundtrack and lorascan still sharing orbital elements the same way?  Read-only.

    python3 check_alignment.py                      # lorascan in ~/lorascan
    python3 check_alignment.py --lorascan ~/src/lorascan

The two programs share one Celestrak download through ~/satelements/ (shared_elements.py, a copy in each repository), and both use
the newest epoch per object.  Nothing forces the copies to stay alike, so this compares them: the shared module byte for byte, the
Celestrak list each asks for, how long each reuses the file, and the source rule.  Run it after changing either repository.
ci_check.py runs the same checks when it finds a lorascan folder."""
import argparse
import ast
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _text(root, name):
    with open(os.path.join(root, name), encoding="utf-8") as f:
        return f.read()


def _const(src, name):
    """The value of a module-level NAME = <numbers, strings, dict(...) of them> (nothing else is evaluated), or None."""
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return eval(compile(ast.Expression(node.value), name, "eval"), {"__builtins__": {"dict": dict}}, {})
            except Exception:
                return None
    return None


def compare(gt, lora):
    """[(ok, what, detail)] for this groundtrack folder against a lorascan folder."""
    out = []

    def add(ok, what, detail=""):
        out.append((bool(ok), what, detail))

    try:
        a = open(os.path.join(gt, "shared_elements.py"), "rb").read()
        b = open(os.path.join(lora, "shared_elements.py"), "rb").read()
        add(a == b, "shared_elements.py is byte-for-byte the same in both",
            "groundtrack %s, lorascan %s" % (hashlib.md5(a).hexdigest()[:10], hashlib.md5(b).hexdigest()[:10]))
        gap_h = _const(a.decode(), "MIN_GAP_S") / 3600.0
    except (OSError, TypeError) as e:
        add(False, "shared_elements.py can be read in both", str(e))
        return out
    try:
        g_src, l_src = _text(gt, "update_tle.py"), _text(lora, "elements_src.py")
    except OSError as e:
        add(False, "update_tle.py and elements_src.py can be read", str(e))
        return out
    g_url = _const(g_src, "CELESTRAK_ACTIVE_URL")
    l_fmt = _const(l_src, "CELESTRAK")
    l_url = (l_fmt % "active") if isinstance(l_fmt, str) and "%s" in l_fmt else None
    add(g_url and g_url == l_url, "both ask Celestrak for the same list", "groundtrack %s | lorascan %s" % (g_url, l_url))
    add(bool(g_url) and "GROUP=active" in g_url and "FORMAT=json" in g_url,
        "the list is the Active group in JSON (the only form that holds numbers above 99999)", str(g_url))
    rules = _const(l_src, "HOST_RULES") or {}
    l_min = (rules.get("celestrak.org") or {}).get("min_h")
    g_age = _const(g_src, "ACTIVE_CACHE_MAX_AGE_H")
    add(l_min is not None and l_min >= gap_h - 1e-9, "lorascan never asks sooner than the shared minimum gap",
        "lorascan %s h, shared gap %.3f h" % (l_min, gap_h))
    add(g_age is not None and l_min is not None and g_age >= l_min, "groundtrack reuses the list at least as long as lorascan does",
        "groundtrack %s h, lorascan %s h" % (g_age, l_min))
    add(re.search(r"shared_elements\.get_active\(\s*CELESTRAK_ACTIVE_URL", g_src) is not None,
        "groundtrack downloads only through shared_elements.get_active")
    add(re.search(r"shared_elements\.get_active\(\s*url", l_src) is not None,
        "lorascan downloads only through shared_elements.get_active")
    add("note_refusal" in g_src and "def newer_shared_set" in g_src,
        "groundtrack tells the folder about a refusal and compares epochs with the shared list")
    add(re.search(r"newest epoch|newer epoch", l_src) is not None,
        "lorascan still keeps the newest epoch per object (groundtrack's newer_shared_set follows the same rule)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lorascan", default=os.path.expanduser("~/lorascan"), help="the lorascan folder (default ~/lorascan)")
    a = ap.parse_args()
    lora = os.path.expanduser(a.lorascan)
    if not os.path.isfile(os.path.join(lora, "shared_elements.py")):
        print("No lorascan folder at %s - give --lorascan." % lora)
        sys.exit(2)
    bad = 0
    for ok, what, detail in compare(HERE, lora):
        print("[ ok ] " if ok else "[FAIL] ", what, ("" if ok or not detail else "  (%s)" % detail), sep="")
        bad += not ok
    print("\n%s" % ("Both programs share the elements the same way." if not bad else "%d difference(s): fix them before relying on the shared list." % bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
