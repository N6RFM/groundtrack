#!/usr/bin/env python3
"""
Refresh the TLE file used by plan_passes.py/run_passes.py.

SatNOGS is the primary source, Celestrak the fallback - the other way
around from this script's earlier design. SatNOGS's own catalog
includes "temporary" pre-NORAD-catalog designators for recently-launched
satellites (exactly the situation several satellites here were in: too
new for Celestrak/Space-Track's official catalog to have picked them up
yet, but already tracked and given a working ID by SatNOGS). Celestrak
only gets consulted per-satellite, for whatever SatNOGS didn't have -
usually nothing, once a satellite's ID has been fully catalogued.

Every satellite currently in satellites.yaml is covered automatically,
individually, by its own norad value - there's nothing to remember to
list on the command line for a new satellite the way earlier versions
of this script needed (a base-group-plus-manual-catalog-number
approach, which had a real failure mode: forgetting to list a
satellite meant it silently dropped out of the file on the next run).

Validates the result before overwriting the real file - a failed/empty/
error-page download would otherwise silently replace good TLE data with
garbage, breaking pass planning for the whole fleet until someone
happened to notice.

Usage:
    python3 update_tle.py
        # the only normal invocation - covers every configured satellite

    python3 update_tle.py --check-only
        # just report current file's age and satellite coverage, don't download

    python3 update_tle.py --extra-tle ~/Downloads/celestrak-active.json
        # use a Celestrak "active" list you downloaded yourself instead of fetching one, for the
        # name-based fallback described below. Give the JSON form
        # (https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=json): Celestrak's plain
        # TLE form cannot hold catalog numbers of 100000 and up, so it leaves out the newest
        # satellites. A TLE file made by another tool that does include them also works.

Keeping what worked: a satellite that can't be refreshed this time (a failed download, Celestrak
limiting requests) keeps the TLE it had in the previous file, as long as that is no older than 14
days. Older ones are dropped, because a stale orbit points the antenna and Doppler at the wrong
place. The run says which satellites it kept and how old their TLEs are.

Name-based fallback: a brand-new satellite sits in SatNOGS under a temporary 98xxx ID, but its
TLE (when there is one) later appears elsewhere under its real number (100000 and up). When a
satellite with a temporary ID is found in neither SatNOGS nor Celestrak by number, this looks
for it BY NAME in Celestrak's "active" list (downloaded - at most once per 12 hours, because
Celestrak limits downloads - or the --extra-tle file) and relabels
what it finds to the ID in satellites.yaml, exactly as is done for SatNOGS entries. It is
deliberately narrow, so it cannot attach the wrong satellite's TLE: only satellites whose
configured ID is a temporary one (98000 and up), only an exact name match (ignoring case,
spaces, punctuation and a bracketed note such as "(AO-130)"), plus - as a looser second try -
one trailing letter after a digit (MOI-1 -> MOI-1A) when that is the only candidate and its
number is 100000 or more, and only data less than 14 days old. Two entries with the same name
are never guessed between. Each match is printed with the real catalog number, international
designator and age so you can check it.

With radios.yaml (multi-station mode), this covers every station's satellites
in one run and ignores --radio: the stations share a single TLE file, so
refreshing it from only one station's list would drop the others.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
import yaml

from tle_number import catalog_number, omm_to_tle, relabel_tle

CONFIG_PATH = "satellites.yaml"
SATNOGS_TLE_URL = "https://db.satnogs.org/api/tle/?format=json"
CELESTRAK_CATNR_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR={catnr}&FORMAT=tle"
# Catalog numbers of 100000 and up don't fit a classic TLE, so Celestrak publishes them only as
# OMM (json/xml/csv); this is converted to an Alpha-5 TLE (100470 -> "A0470") by tle_number.py.
CELESTRAK_CATNR_JSON_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR={catnr}&FORMAT=json"

# JSON (OMM), not TLE: a TLE has only five digits for the catalog number, so Celestrak's TLE list
# leaves out every object numbered 100000 and up - which is exactly the newest satellites.
CELESTRAK_ACTIVE_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=json"
TEMP_ID_MIN = 98000            # SatNOGS's temporary IDs for satellites not yet in the official catalog
NEW_NUMBER_MIN = 100000        # the numbers new satellites get now (Alpha-5 "A0000" and up); loose name matches need one
MAX_EPOCH_AGE_DAYS = 14        # older data is not worth planning passes with

# Identify ourselves honestly on every request. Python's default
# "Python-urllib/3.x" agent is commonly blocked by servers (SatNOGS
# did exactly that), and a descriptive agent with a project URL lets
# the operators see who is calling and contact us if needed.
import shared_elements   # one CelesTrak download shared with lorascan (same file in both programs)

USER_AGENT = "groundtrack/0.1 (+https://github.com/N6RFM/groundtrack)"


def _open(url, timeout):
    """urlopen() with our User-Agent header attached."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _read_all(resp, total_s):
    """Everything from an open response as text, giving up after total_s seconds IN TOTAL.

    urlopen's timeout only limits silence on the connection, so a server that keeps trickling data
    (as a rate-limiting server may) could otherwise keep one download going for ever."""
    deadline = time.monotonic() + total_s
    chunks = []
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        chunks.append(chunk)
        if time.monotonic() > deadline:
            raise TimeoutError(f"download still going after {total_s:.0f} s - giving up")
    return b"".join(chunks).decode("utf-8", errors="replace")


def load_cfg():
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def fetch_satnogs():
    """One bulk fetch covering everything SatNOGS knows about - there's
    no per-satellite filter that actually works server-side (tested
    directly: ?norad_cat_id= is silently ignored, the full list comes
    back regardless), so filtering down to what's actually configured
    happens locally in Python instead. Returns {norad: (tle0, tle1,
    tle2)}, or an empty dict on any failure."""
    print(f"Downloading SatNOGS TLE catalog ({SATNOGS_TLE_URL}) ...")
    try:
        with _open(SATNOGS_TLE_URL, 30) as resp:
            raw = _read_all(resp, 90)
        entries = json.loads(raw)
    except Exception as e:
        print(f"  WARNING: SatNOGS fetch failed: {e} - falling back to "
              f"Celestrak for every satellite.")
        return {}
    by_norad = {}
    for entry in entries:
        norad = entry.get("norad_cat_id")
        tle0, tle1, tle2 = entry.get("tle0"), entry.get("tle1"), entry.get("tle2")
        if norad is None or not (tle1 and tle2):
            continue
        by_norad[norad] = (tle0 or f"0 NORAD {norad}", tle1, tle2)
        # SatNOGS' ID can differ from the number inside the TLE (new satellites get
        # a temporary 98xxx ID). Index it under the TLE's own number too, so a
        # satellites.yaml that uses either one finds it.
        real = catalog_number(tle1)
        if real is not None and real != norad:
            by_norad.setdefault(real, (tle0 or f"0 NORAD {real}", tle1, tle2))
    print(f"  SatNOGS: {len(by_norad)} satellite(s) available.")
    return by_norad


SHARED_AUTHORITATIVE_H = 24    # a shared Celestrak list younger than this that lacks an object: Celestrak holds no active set for it
SINGLE_RETRY_H = 12            # one request per satellite at most this often, whatever came of the last one (success, 404, timeout)
MAX_SINGLE_PER_RUN = 2         # and at most this many single-satellite requests in one run
_single = {"path": None, "done": 0}


def _single_read(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _single_allowed(norad, now=None):
    """(ok, why not): may this program ask Celestrak for this one satellite now?  Celestrak blocks addresses that ask too often."""
    now = time.time() if now is None else now
    if _single["done"] >= MAX_SINGLE_PER_RUN:
        return False, f"already asked Celestrak for {MAX_SINGLE_PER_RUN} satellites in this run - not asking for more"
    if _single["path"]:
        last = _single_read(_single["path"]).get(str(norad))
        if isinstance(last, (int, float)) and 0 <= now - last < SINGLE_RETRY_H * 3600:
            return False, f"Celestrak was asked for it {(now - last) / 3600:.1f} h ago - not again before {SINGLE_RETRY_H} h have passed"
    return True, ""


def _single_mark(norad, now=None):
    """Record the attempt BEFORE making it, so a hang or Ctrl-C still counts."""
    now = time.time() if now is None else now
    _single["done"] += 1
    path = _single["path"]
    if not path:
        return
    d = {k: v for k, v in _single_read(path).items() if isinstance(v, (int, float)) and now - v < 7 * 86400}
    d[str(norad)] = now
    try:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, path)
    except OSError:
        pass


def fetch_celestrak_one(norad):
    """Fallback for a single satellite SatNOGS didn't have. Returns
    (tle0, tle1, tle2) or None. Asks for a plain TLE (catalog numbers below
    100000) or, for an object numbered 100000 or higher, Celestrak's OMM/JSON converted to a TLE - one request either way.

    The folder shared with lorascan is looked at first (a fresh Celestrak active list holds the object, so no request is made),
    and nothing is asked while a refusal recorded there is holding.  A fresh shared list that lacks the object means Celestrak has no
    active set for it, so nothing is asked then either; otherwise at most one request per satellite every 12 hours and two per run."""
    rec = shared_record(norad)
    if rec:
        try:
            print(f"    found in the shared Celestrak list ({shared_elements.describe()})")
            return omm_to_tle(rec)
        except (KeyError, ValueError, TypeError):
            pass
    until = shared_elements.blocked_until()
    if until:
        print(f"    Celestrak refused a request recently - not asking again before {time.strftime('%H:%M', time.localtime(until))}")
        return None
    idx = shared_index(SHARED_AUTHORITATIVE_H)
    if idx and norad not in idx:
        print(f"    not in the shared Celestrak list ({shared_elements.describe()}): Celestrak holds no active set for it, so nothing is asked")
        return None
    ok, why = _single_allowed(norad)
    if not ok:
        print(f"    {why}")
        return None
    _single_mark(norad)
    if norad < 100000:
        url = CELESTRAK_CATNR_URL.format(catnr=norad)
        try:
            with _open(url, 15) as resp:
                data = _read_all(resp, 30)
        except Exception as e:
            print(f"    Celestrak fallback for {norad} failed: {e}")
            note_refusal(e)
            data = ""
        lines = [l.rstrip("\n") for l in data.splitlines() if l.strip()]
        if len(lines) >= 3 and lines[1].startswith("1 ") and lines[2].startswith("2 "):
            return lines[0], lines[1], lines[2]
        if data:
            print(f"    Celestrak fallback for {norad}: no usable TLE in response")
        return None      # a number below 100000 has the plain form; asking again in JSON would only double the requests

    url = CELESTRAK_CATNR_JSON_URL.format(catnr=norad)
    try:
        with _open(url, 15) as resp:
            records = json.loads(_read_all(resp, 30))
        record = next(r for r in records if int(r.get("NORAD_CAT_ID", -1)) == norad)
        result = omm_to_tle(record)
    except StopIteration:
        print(f"    Celestrak (OMM/JSON) has no data for {norad}")
        return None
    except Exception as e:
        print(f"    Celestrak (OMM/JSON) fallback for {norad} failed: {e}")
        note_refusal(e)
        return None
    print(f"    Celestrak (OMM/JSON): got {norad}, converted to a TLE (epoch "
          f"{record.get('EPOCH')})")
    return result


def name_key(name):
    """Name compared loosely: no case, spaces or punctuation, and no bracketed note - so
    "JAMX01 (JING'AN DREAM STAR)" and "JAMX-01" are the same name."""
    name = re.sub(r"\(.*?\)", " ", name or "")
    name = re.sub(r"^0\s+", "", name.strip())
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def parse_tle_blocks(text):
    """[(name, line1, line2)] from three-line TLE text. Anything that isn't a name + 1/2 pair is skipped."""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    out = []
    for i in range(len(lines) - 2):
        if lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 ") and not lines[i].startswith(("1 ", "2 ")):
            out.append((lines[i].strip(), lines[i + 1], lines[i + 2]))
    return out


def epoch_age_days(tle1, now):
    """Age of a TLE's epoch in days, or None if the epoch field can't be read."""
    try:
        yy, day = int(tle1[18:20]), float(tle1[20:32])
        year = 2000 + yy if yy < 57 else 1900 + yy
        epoch = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp() + (day - 1) * 86400
        return (now.timestamp() - epoch) / 86400
    except (ValueError, IndexError):
        return None


def match_by_name(missing, blocks, now):
    """Find, by name, the TLEs of satellites that have no entry under their configured number.

    missing: [(name, norad)]; blocks: parse_tle_blocks() output. -> ({name: (tle0, tle1, tle2, how)}, [messages]).
    Only satellites with a temporary ID (TEMP_ID_MIN and up) are considered; an exact name match is taken
    whatever number the entry carries (Luca's temporary 98449 really is catalog 67287), the looser
    trailing-letter match only for entries numbered NEW_NUMBER_MIN or more. See the module docstring."""
    candidates = []
    for tle0, tle1, tle2 in blocks:
        real = catalog_number(tle1)
        if real is not None:
            candidates.append((name_key(tle0), tle0, tle1, tle2, real))
    found, notes = {}, []
    for name, norad in missing:
        if norad is None or norad < TEMP_ID_MIN:
            continue
        key = name_key(name)
        exact = [c for c in candidates if c[0] == key]
        approx = []
        if not exact and key and key[-1].isdigit():
            approx = [c for c in candidates if len(c[0]) == len(key) + 1 and c[0].startswith(key) and c[0][-1].isalpha()
                      and c[4] >= NEW_NUMBER_MIN]
        hits, how = (exact, "name") if exact else (approx, "name, plus a trailing letter")
        if len(hits) > 1:
            notes.append(f"  {name}: {len(hits)} entries share that name ({', '.join(h[1] for h in hits)}) - not guessing")
            continue
        if not hits:
            continue
        _, tle0, tle1, tle2, real = hits[0]
        age = epoch_age_days(tle1, now)
        if age is None or age > MAX_EPOCH_AGE_DAYS or age < -1:
            notes.append(f"  {name}: found as '{tle0}' ({real}) but its epoch is "
                         + ("unreadable" if age is None else f"{age:.0f} days old") + " - not used")
            continue
        r1, r2 = relabel_tle(tle1, tle2, norad)
        found[name] = (tle0, r1, r2,
                       f"matched by {how} to '{tle0}' (catalog {real}, {tle1[9:17].strip()}, epoch {age:.1f} days old)"
                       f" - relabelled to {norad}")
    return found, notes


def keep_previous(missing, old_text, now):
    """The previous run's TLE for satellites that couldn't be refreshed this time.

    missing: [(name, configured_norad)]. old_text: the TLE file as it was before this run. A TLE is
    carried over only if it is no older than MAX_EPOCH_AGE_DAYS (the same limit the name search uses) -
    otherwise it is left missing, because a stale orbit points antennas and Doppler at the wrong place.
    Returns ({name: (tle0, tle1, tle2, age_days)}, [notes about ones too old])."""
    old = {}
    for tle0, tle1, tle2 in parse_tle_blocks(old_text):
        n = catalog_number(tle1)
        if n is not None:
            old[n] = (tle0, tle1, tle2)
    kept, notes = {}, []
    for name, norad in missing:
        blk = old.get(norad)
        if blk is None:
            continue
        age = epoch_age_days(blk[1], now)
        if age is None or age > MAX_EPOCH_AGE_DAYS or age < -1:
            notes.append(f"  {name}: the previous TLE is too old to keep "
                         f"({'unreadable epoch' if age is None else f'{age:.1f} days'}) - not used")
            continue
        kept[name] = (*blk, age)
    return kept, notes


def omm_json_to_tle_text(raw):
    """Three-line TLE text from a Celestrak OMM/JSON list (a JSON array of records), plus the number of
    records that couldn't be converted. Raises ValueError if the text isn't such a list."""
    records = json.loads(raw)
    if not isinstance(records, list):
        raise ValueError("not a list of records")
    out, bad = [], 0
    for rec in records:
        try:
            out.extend(omm_to_tle(rec))
        except (KeyError, ValueError, TypeError):
            bad += 1
    return ("\n".join(out) + "\n" if out else ""), bad


ACTIVE_CACHE_MAX_AGE_H = 12   # Celestrak limits downloads, so reuse the list this long
FORBIDDEN_BACKOFF_H = 24      # a 403 means Celestrak is limiting this address: back off for a day
FAILURE_BACKOFF_H = 6         # after a failed download, don't ask Celestrak again for this long: its rules
                              # say to stop on any non-200 reply, and repeated retries get an address blocked


def save_active_cache(cache_path, text, mtime):
    """Keep a list the user supplied as the saved list, dated as the file was, so a later plain run
    (or the GUI button) reuses it instead of asking Celestrak again."""
    if not text.strip():
        return
    try:
        with open(cache_path, "w") as f:
            f.write(text)
        os.utime(cache_path, (mtime, mtime))
        for stale in (cache_path + ".backoff",):
            if os.path.exists(stale):
                os.unlink(stale)
    except OSError:
        pass


def note_refusal(exc):
    """Tell the shared folder when Celestrak is limiting this address (HTTP 403 or 429), so lorascan holds back too.
    A 404 for one satellite only means Celestrak does not have that object: it blocks nobody."""
    code = getattr(exc, "code", None)
    if code in (403, 429):
        shared_elements.note_refusal(code, "groundtrack")


def shared_record(norad, max_age_h=None):
    """The OMM record of one object from the shared Celestrak list when that list is young enough (never downloads), else None."""
    raw = shared_elements.read_file(ACTIVE_CACHE_MAX_AGE_H if max_age_h is None else max_age_h)
    if not raw:
        return None
    try:
        return next((r for r in json.loads(raw) if int(r.get("NORAD_CAT_ID", -1)) == norad), None)
    except (ValueError, TypeError, AttributeError):
        return None


SHARED_COMPARE_MAX_AGE_H = 72     # the epoch decides which set wins, not the file's age; a file older than this holds nothing newer anyway
NEWER_BY_S = 120                  # the shared list replaces SatNOGS's set only when its epoch is at least this much newer


def shared_index(max_age_h=SHARED_COMPARE_MAX_AGE_H):
    """{norad: OMM record} of the shared Celestrak list, or {} when there is none or it is too old.  Reads the file only; never downloads."""
    raw = shared_elements.read_file(max_age_h)
    if not raw:
        return {}
    try:
        return {int(r["NORAD_CAT_ID"]): r for r in json.loads(raw) if "NORAD_CAT_ID" in r}
    except (ValueError, TypeError, AttributeError, KeyError):
        return {}


def newer_shared_set(norad, satnogs_tle1, now, index):
    """(tle0, tle1, tle2, how) from the shared Celestrak list when it holds this object with an epoch newer than SatNOGS's set, else None.

    lorascan keeps the newest epoch per object across its sources; this gives groundtrack the same rule, so the two programs use the same
    elements for a satellite.  Equal or older leaves SatNOGS's set in place."""
    rec = index.get(norad)
    if not rec:
        return None
    try:
        tle0, tle1, tle2 = omm_to_tle(rec)
    except (KeyError, ValueError, TypeError):
        return None
    a_sat, a_sh = epoch_age_days(satnogs_tle1, now), epoch_age_days(tle1, now)
    if a_sh is None:
        return None
    if a_sat is None:
        return tle0, tle1, tle2, "SatNOGS's epoch is unreadable; using the shared Celestrak list's set"
    gap_s = (a_sat - a_sh) * 86400
    if gap_s < NEWER_BY_S:
        return None
    return tle0, tle1, tle2, f"the shared Celestrak list has a newer set ({gap_s / 3600:.1f} h newer than SatNOGS's) - using it"


TEMP_WARN_DAYS = 1.5          # a SatNOGS temporary set is an estimate; older than this it is flagged


_official_blocks = []


def official_for(name, norad):
    """(tle0, tle1, tle2, how) from the shared Celestrak list for a satellite that SatNOGS knows only by a temporary ID, or None.
    Reads the shared file only when it is young enough; it never causes a download."""
    if not _official_blocks:
        raw = shared_elements.read_file(ACTIVE_CACHE_MAX_AGE_H)
        try:
            text = omm_json_to_tle_text(raw.decode("utf-8", errors="replace"))[0] if raw else ""
        except ValueError:
            text = ""
        _official_blocks.append(parse_tle_blocks(text))
    found, _ = match_by_name([(name, norad)], _official_blocks[0], datetime.now(timezone.utc))
    return found.get(name)


def _download_active(url):
    with _open(url, 60) as resp:
        return _read_all(resp, 90).encode("utf-8")


def fetch_celestrak_active(cache_path=None, now_s=None):
    """Celestrak's whole 'active' list as TLE text, or '' on failure.

    The list is the one shared with lorascan (shared_elements.py, folder ~/satelements): when the shared file is younger than
    ACTIVE_CACHE_MAX_AGE_H hours, or Celestrak was asked a short while ago, or a refusal is holding, it is read and nothing is
    downloaded; otherwise it is downloaded once and left there for both programs.  cache_path keeps the last text list as a
    fallback when nothing can be read or downloaded (name matching still refuses TLEs older than 14 days)."""
    now_s = time.time() if now_s is None else now_s
    cached = ""
    if cache_path and os.path.exists(cache_path):
        try:
            cached = open(cache_path, errors="replace").read()
        except OSError:
            cached = ""
    print(f"  Celestrak's active list: {shared_elements.describe(now=now_s)}.")
    try:
        r = shared_elements.get_active(CELESTRAK_ACTIVE_URL, _download_active, "groundtrack", ACTIVE_CACHE_MAX_AGE_H, now=now_s)
        text, bad = omm_json_to_tle_text(r["data"].decode("utf-8", errors="replace"))
        if not text:
            raise ValueError("no usable records in the response")
    except shared_elements.Held as e:
        print(f"  Celestrak list not available: {e}. Use --extra-tle FILE with a list you saved, or wait.")
        return cached
    except Exception as e:
        print(f"    failed: {e}")
        if cached:
            print("    using the copy saved earlier instead.")
        return cached
    print(f"  Using the {r['msg']}: {text.count(chr(10)) // 3} satellite(s) read" + (f", {bad} skipped" if bad else "") + ".")
    if cache_path:
        try:
            with open(cache_path, "w") as f:
                f.write(text)
        except OSError:
            pass
    return text


def main():
    # Unlike every other script, this one deliberately does NOT pick a
    # station: stations share one TLE file, and this rebuilds that whole file
    # from whichever satellites it's told about - so reading one station's
    # list alone would drop the others' TLEs the next time it ran. In
    # multi-station mode it reads every station's satellites.yaml instead.
    import station
    multi = station.enter_all()

    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check-only", action="store_true",
                     help="just report current file's age and satellite coverage, don't download")
    ap.add_argument("--extra-tle", metavar="FILE",
                     help="a Celestrak 'active' list you downloaded (JSON form preferred; a TLE file also works) to search by name for "
                          "satellites with a temporary ID that SatNOGS and Celestrak don't have by number; "
                          "used instead of downloading that list")
    args = ap.parse_args()

    cfg = station.merged_tle_config() if multi else load_cfg()
    if multi:
        print("Covering every station: " + ", ".join(
            f"{name} ({n} satellite{'s' if n != 1 else ''})"
            for name, n in cfg["_stations"]))
    tle_path = cfg["tle_file"]
    custom_tle_path = cfg.get("custom_tle_file")
    satellites = cfg.get("satellites", [])

    def read_norads(path):
        """NORADs present in one TLE file, or an empty set if it doesn't
        exist - callers decide whether that's notable, not this helper."""
        if not os.path.exists(path):
            return set()
        with open(path) as f:
            lines = [l.rstrip("\n") for l in f if l.strip()]
        norads = set()
        for i in range(0, len(lines) - 2, 3):
            if lines[i + 1].startswith("1 "):
                n = catalog_number(lines[i + 1])
                if n is not None:
                    norads.add(n)
        return norads

    if args.check_only:
        if not os.path.exists(tle_path):
            sys.exit(f"{tle_path} does not exist.")
        age_h = (time.time() - os.path.getmtime(tle_path)) / 3600
        print(f"{tle_path}: {age_h:.1f} hour(s) old")
        present_norads = read_norads(tle_path)
        custom_norads = read_norads(custom_tle_path) if custom_tle_path else set()
        if custom_tle_path:
            label = "exists" if custom_norads or os.path.exists(custom_tle_path) else "not created yet"
            print(f"{custom_tle_path} ({label}): {len(custom_norads)} satellite(s) - "
                  f"never touched by this script")
        all_present = present_norads | custom_norads
        missing = [s for s in satellites if s.get("norad") not in all_present]
        print(f"Current file: {len(present_norads)} satellite(s), "
              f"{len(satellites)} configured in {CONFIG_PATH}")
        if missing:
            print("  MISSING from TLE file (and custom_tle_file, if set):")
            for s in missing:
                print(f"    {s['name']} (norad {s.get('norad')})")
        else:
            print("  all configured satellites present"
                  + (" (via tle_file and/or custom_tle_file)." if custom_tle_path else "."))
        sys.exit(1 if missing else 0)

    _single["path"] = os.path.join(os.path.dirname(os.path.abspath(tle_path)) or ".", ".celestrak_single.json")
    _single["done"] = 0
    satnogs_data = fetch_satnogs()

    shared_idx = shared_index()
    print(f"Shared Celestrak list, compared with SatNOGS's epochs (read only, no download): "
          + (f"{len(shared_idx)} object(s), {shared_elements.describe()}." if shared_idx else "none usable (missing or too old)."))

    lines_out = []
    found_via_satnogs, found_via_celestrak, still_missing = [], [], []
    found_via_shared = []          # satellites whose SatNOGS set was replaced by a newer one from the shared list

    for sat in satellites:
        norad = sat.get("norad")
        name = sat.get("name", "?")
        if norad is None:
            continue
        if norad in satnogs_data:
            tle0, tle1, tle2 = satnogs_data[norad]
            real = catalog_number(tle1)
            if real is not None and real != norad:
                print(f"  {name}: SatNOGS ID {norad} is NORAD {real} in the TLE - "
                      f"relabelling so {norad} matches")
                tle1, tle2 = relabel_tle(tle1, tle2, norad)
            elif isinstance(norad, int) and norad >= TEMP_ID_MIN:
                # a SatNOGS temporary set is an estimate: an official set (the shared Celestrak list, read only if it is young
                # enough, never downloaded for this) replaces it; otherwise it is labelled TEMPORARY with its age
                official = official_for(name, norad)
                if official:
                    tle0, tle1, tle2, how = official
                    print(f"  {name}: official set replaces the SatNOGS temporary one ({how})")
                else:
                    age = epoch_age_days(tle1, datetime.now(timezone.utc))
                    print(f"  {name}: TEMPORARY SatNOGS set (id {norad}), epoch "
                          + ("unreadable" if age is None else f"{age:.1f} days old")
                          + (" - WARNING: old for an estimate, expect pointing and Doppler errors" if age is None or age > TEMP_WARN_DAYS else ""))
            else:
                newer = newer_shared_set(norad, tle1, datetime.now(timezone.utc), shared_idx) if isinstance(norad, int) else None
                if newer:
                    tle0, tle1, tle2, how = newer
                    print(f"  {name}: {how}")
                    lines_out.extend((tle0, tle1, tle2))
                    found_via_shared.append(name)
                    continue
            lines_out.extend((tle0, tle1, tle2))
            found_via_satnogs.append(name)
            continue
        if isinstance(norad, int) and norad >= TEMP_ID_MIN:
            # Celestrak never lists SatNOGS temporary IDs, so asking would only waste requests
            # (it limits them per day). The name search below handles these.
            print(f"  {name} (norad {norad}) not in SatNOGS - temporary ID, left to the name search")
            still_missing.append(name)
            continue
        if not sat.get("enabled", True):
            print(f"  {name} (norad {norad}) not in SatNOGS - disabled, so Celestrak is not asked")
            still_missing.append(name)
            continue
        print(f"  {name} (norad {norad}) not in SatNOGS - trying Celestrak fallback ...")
        result = fetch_celestrak_one(norad)
        if result:
            lines_out.extend(result)
            found_via_celestrak.append(name)
        else:
            still_missing.append(name)

    found_via_name = []
    pending = [(sat.get("name", "?"), sat.get("norad")) for sat in satellites
               if sat.get("name") in still_missing and sat.get("norad") is not None]
    if any(n >= TEMP_ID_MIN for _, n in pending):
        print("\nSearching by name for satellites with a temporary ID ...")
        if args.extra_tle:
            try:
                text = open(os.path.expanduser(args.extra_tle), errors="replace").read()
            except OSError as e:
                sys.exit(f"can't read --extra-tle {args.extra_tle}: {e}")
            raw_extra = text
            if text.lstrip().startswith("["):          # Celestrak's JSON (OMM) form - convert it
                try:
                    text, bad = omm_json_to_tle_text(text)
                except ValueError as e:
                    sys.exit(f"--extra-tle {args.extra_tle} looks like JSON but isn't a Celestrak list: {e}")
                print(f"  Read {args.extra_tle} as Celestrak JSON ({text.count(chr(10)) // 3} satellite(s)"
                      + (f", {bad} skipped" if bad else "") + ").")
            save_active_cache(os.path.join(os.path.dirname(os.path.abspath(tle_path)) or ".",
                                           ".celestrak_active_omm.cache"), text,
                              os.path.getmtime(os.path.expanduser(args.extra_tle)))
            if raw_extra.lstrip().startswith("["):     # a JSON list also goes to the folder shared with lorascan
                if shared_elements.put_file(raw_extra.encode("utf-8"), "a list saved by hand",
                                            os.path.getmtime(os.path.expanduser(args.extra_tle))):
                    print("  Also placed in the shared Celestrak folder, so lorascan uses it too.")
        else:
            text = fetch_celestrak_active(os.path.join(
                os.path.dirname(os.path.abspath(tle_path)) or ".", ".celestrak_active_omm.cache"))
        matches, notes = match_by_name(pending, parse_tle_blocks(text), datetime.now(timezone.utc))
        for line in notes:
            print(line)
        for name, (tle0, tle1, tle2, how) in matches.items():
            print(f"  {name}: {how}")
            lines_out.extend((tle0, tle1, tle2))
            found_via_name.append(name)
        still_missing = [n for n in still_missing if n not in matches]

    kept_previous = []
    if still_missing:
        # Anything that couldn't be refreshed this time keeps its previous TLE for up to 14 days, instead
        # of vanishing because a download failed or Celestrak was limiting requests.
        try:
            old_text = open(tle_path, errors="replace").read()
        except OSError:
            old_text = ""
        by_norad = {s.get("name"): s.get("norad") for s in satellites}
        kept, notes = keep_previous([(n, by_norad.get(n)) for n in still_missing], old_text,
                                    datetime.now(timezone.utc))
        if kept or notes:
            print("\nSatellites that could not be refreshed this time:")
        for line in notes:
            print(line)
        for name, (tle0, tle1, tle2, age) in kept.items():
            print(f"  {name}: kept the previous TLE (epoch {age:.1f} days old)")
            lines_out.extend((tle0, tle1, tle2))
            kept_previous.append(name)
        still_missing = [n for n in still_missing if n not in kept]

    total_found = len(found_via_satnogs) + len(found_via_shared) + len(found_via_celestrak) + len(found_via_name)
    if total_found == 0:
        sys.exit(f"No usable TLE data for any configured satellite from either source - "
                  f"refusing to overwrite {tle_path}. The existing file is untouched.")

    combined_text = "\n".join(lines_out) + "\n"

    tle_dir = os.path.dirname(os.path.abspath(tle_path)) or "."
    fd, tmp_path = tempfile.mkstemp(dir=tle_dir, prefix=".tle_download_")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(combined_text)
        shutil.move(tmp_path, tle_path)
    except Exception:
        os.unlink(tmp_path)
        raise

    print(f"\nWrote {tle_path} ({total_found + len(kept_previous)} satellite(s) total).")
    print(f"  {len(found_via_satnogs)} via SatNOGS"
          + (f", {len(found_via_shared)} from the shared Celestrak list (newer than SatNOGS's)" if found_via_shared else "")
          + f", {len(found_via_celestrak)} via Celestrak fallback" + (f", {len(found_via_name)} by name search" if found_via_name else "")
          + (f", {len(kept_previous)} kept from the previous file (not refreshed)" if kept_previous else "") + ".")
    if custom_tle_path and os.path.exists(custom_tle_path):
        from tle_util import custom_problems
        for msg in custom_problems(custom_tle_path, [(s.get("name", "?"), s["norad"]) for s in satellites
                                                     if s.get("norad") is not None]):
            print(f"\nWARNING: custom_tle_file: {msg}")

    if still_missing:
        # a satellite not yet in either public source may already have a
        # hand-maintained entry in custom_tle_file - that's the intended
        # fix for exactly this situation, not a problem to warn about
        custom_norads = read_norads(custom_tle_path) if custom_tle_path else set()
        by_name = {s.get("name"): s.get("norad") for s in satellites}
        covered = [name for name in still_missing if by_name.get(name) in custom_norads]
        disabled_names = {s.get("name") for s in satellites if not s.get("enabled", True)}
        off = [name for name in still_missing if name in disabled_names and name not in covered]
        if off:
            print(f"\n{len(off)} disabled satellite(s) have no TLE yet (not needed until enabled): {', '.join(off)}")
        truly_missing = [name for name in still_missing if name not in covered and name not in disabled_names]
        if covered:
            print(f"\n{len(covered)} satellite(s) not in SatNOGS or Celestrak, but "
                  f"covered by custom_tle_file: {', '.join(covered)}")
        if truly_missing:
            print(f"\nWARNING: {len(truly_missing)} configured satellite(s) not found "
                  f"in either source, and not in custom_tle_file: "
                  f"{', '.join(truly_missing)}. Their pass planning will fail until "
                  f"this is resolved - either source catches up, or add a TLE for "
                  f"{'it' if len(truly_missing) == 1 else 'them'} to "
                  f"{custom_tle_path or 'a custom_tle_file you configure'}.")
            sys.exit(1)


if __name__ == "__main__":
    main()
