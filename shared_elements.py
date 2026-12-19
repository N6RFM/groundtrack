# lorascan: Copyright (c) 2026 N6RFM and lorascan contributors. MIT licence (see LICENSE).
# Authors: N6RFM; code written with the assistance of Claude (Anthropic). See AUTHORS.md.
"""One CelesTrak "active" file shared by every program on this computer (lorascan, groundtrack).

The same file is kept, unchanged, in both programs (standard library only), so neither depends on the other.

Why: CelesTrak allows each file about once every 2 hours and firewalls an address that asks too often or keeps repeating a refused
request.  Two programs that each download on their own double the load and each one's rules know nothing of the other's downloads.
Here both read and write one folder (default ~/satelements, or the folder named in $SATELEMENTS_DIR):

    celestrak-active.json   the last download, CelesTrak OMM JSON (the only form that holds catalogue numbers above 99999)
    state.json              who fetched it and when, the last request time, a refusal back-off, the bytes of the last 24 h
    lock                    held while one program decides and downloads, so the second waits and then simply reads the file

Before any download a program calls get_active().  The answer is the shared file when any of these holds, and a download only when
none does:
  * the file is younger than the age THIS program needs (lorascan 2 h 5 min, groundtrack 12 h);
  * CelesTrak refused a request recently (403 and the like: 24 h, other refusals 6 h) - whoever was refused, everyone waits;
  * CelesTrak was asked less than 2 h 5 min ago, or 60 MB were taken in the last 24 h.
The strictest rule of the two programs wins, because the state is shared.  Writes are atomic (a half-written file is never seen).
"""
import json
import os
import time
import urllib.error

try:
    import fcntl
except ImportError:                                  # Windows: no lock, the writes stay atomic
    fcntl = None

FILE = "celestrak-active.json"
STATE = "state.json"
LOCK = "lock"
MIN_GAP_S = (2.0 + 5 / 60.0) * 3600                   # CelesTrak data changes every 2 h; never ask again sooner than this
BLOCK_403_S = 24 * 3600
BLOCK_OTHER_S = 6 * 3600                              # 301, 404, 429
STOP_CODES = (301, 403, 404, 429)
RETRY_AFTER_ERROR_S = 1800.0
DAILY_BYTES = 60e6
LOCK_WAIT_S = 150.0


class Held(Exception):
    """No download is allowed now and there is no shared file to read."""


def shared_dir():
    d = os.environ.get("SATELEMENTS_DIR") or os.path.join(os.path.expanduser("~"), "satelements")
    os.makedirs(d, exist_ok=True)
    return d


def _read_state(d):
    try:
        with open(os.path.join(d, STATE)) as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_atomic(path, data):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _write_state(d, st):
    _write_atomic(os.path.join(d, STATE), (json.dumps(st, indent=1) + "\n").encode())


class _Lock:
    def __init__(self, d):
        self.path = os.path.join(d, LOCK)
        self.f = None

    def __enter__(self):
        self.f = open(self.path, "a+")
        if fcntl:
            end = time.time() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() > end:
                        break                        # a stuck holder must not block forever; go on (writes are atomic)
                    time.sleep(0.5)
        return self

    def __exit__(self, *a):
        try:
            if fcntl:
                fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def _age(sec):
    return "%.0f min" % (sec / 60) if sec < 5400 else "%.1f h" % (sec / 3600)


def _clock(t):
    return time.strftime("%H:%M", time.localtime(t))


def info(d=None, now=None):
    """What is in the shared folder: dict(path, exists, fetched (unix), age_s, by, n_bytes, blocked_until, last_request)."""
    d = d or shared_dir()
    now = time.time() if now is None else now
    st = _read_state(d)
    p = os.path.join(d, FILE)
    exists = os.path.exists(p)
    fetched = st.get("fetched") or (os.path.getmtime(p) if exists else None)
    return dict(path=p, exists=exists, fetched=fetched, age_s=(now - fetched) if fetched else None, by=st.get("by"),
                n_bytes=st.get("n_bytes"), blocked_until=st.get("blocked_until", 0), last_request=st.get("last_request", 0),
                last_error=st.get("last_error"))


def describe(d=None, now=None):
    """One line saying how old the shared file is and who fetched it, e.g. 'fetched 3.2 h ago by lorascan'."""
    try:
        i = info(d, now)
    except OSError:
        return "shared folder not available"
    if not i["exists"]:
        return "no shared CelesTrak file yet"
    s = "fetched %s ago" % _age(i["age_s"]) + (" by %s" % i["by"] if i["by"] else "")
    if i["blocked_until"] > (time.time() if now is None else now):
        s += "; CelesTrak refused a request, nobody asks again before %s" % _clock(i["blocked_until"])
    return s


def get_active(url, fetcher, by, max_age_h, now=None, d=None):
    """The CelesTrak active file as bytes: from the shared folder when allowed, downloaded (and shared) when needed.

    url      the CelesTrak URL;  fetcher(url) -> bytes does the download (raises urllib.error.HTTPError on a refusal)
    by       the name of the calling program, kept in the state so the other one can say who fetched
    max_age_h  how old the file may be for THIS program before a download is considered
    Returns dict(data, how, age_s, by, msg).  how is "shared" (read from the folder) or "downloaded".
    Raises Held when no download is allowed and there is nothing to read, and the HTTPError / other error of a failed download
    (the shared state has then been updated, so the other program also holds back)."""
    d = d or shared_dir()
    now = time.time() if now is None else now
    path = os.path.join(d, FILE)
    with _Lock(d):
        st = _read_state(d)
        have = os.path.exists(path)
        fetched = st.get("fetched") or (os.path.getmtime(path) if have else 0)
        age = now - fetched if have else None

        def shared(why):
            with open(path, "rb") as f:
                data = f.read()
            msg = "shared file, fetched %s ago by %s" % (_age(age), st.get("by") or "another program")
            return dict(data=data, how="shared", age_s=age, by=st.get("by"), msg=msg + (" (%s)" % why if why else ""))

        if have and age < max_age_h * 3600:
            return shared("")
        why = None
        if st.get("blocked_until", 0) > now:
            why = "CelesTrak refused a request; not asking again before %s" % _clock(st["blocked_until"])
        elif st.get("last_error_t") and now - st["last_error_t"] < RETRY_AFTER_ERROR_S:
            why = "the last download failed %s ago; waiting before another" % _age(now - st["last_error_t"])
        elif st.get("last_request") and now - st["last_request"] < MIN_GAP_S:
            why = "CelesTrak was asked %s ago (one request per %s)" % (_age(now - st["last_request"]), _age(MIN_GAP_S))
        else:
            log = [x for x in st.get("bytes_log", []) if now - x[0] < 86400]
            if sum(x[1] for x in log) >= DAILY_BYTES:
                why = "%.0f MB already taken in 24 h" % (sum(x[1] for x in log) / 1e6)
        if why:
            if have:
                return shared(why)
            raise Held(why)
        st["last_request"] = now                    # written first: a crash during the download still counts as a request
        st["bytes_log"] = [x for x in st.get("bytes_log", []) if now - x[0] < 86400]
        _write_state(d, st)
        try:
            data = fetcher(url)
        except urllib.error.HTTPError as e:
            if e.code in STOP_CODES:
                st["blocked_until"] = now + (BLOCK_403_S if e.code == 403 else BLOCK_OTHER_S)
            st["last_error"] = "HTTP %s by %s" % (e.code, by)
            st["last_error_t"] = now
            _write_state(d, st)
            raise
        except Exception as e:                      # noqa: BLE001
            st["last_error"] = "%s by %s" % (type(e).__name__, by)
            st["last_error_t"] = now
            _write_state(d, st)
            raise
        _write_atomic(path, data)
        st.update(fetched=now, by=by, n_bytes=len(data))
        st.pop("blocked_until", None)
        st.pop("last_error_t", None)
        st["bytes_log"].append([now, len(data)])
        _write_state(d, st)
        return dict(data=data, how="downloaded", age_s=0.0, by=by, msg="downloaded %.1f MB" % (len(data) / 1e6))


def read_file(max_age_h, now=None, d=None):
    """The shared file's bytes when it is younger than max_age_h, else None.  Never downloads: for a program that only wants a look."""
    d = d or shared_dir()
    now = time.time() if now is None else now
    i = info(d, now)
    if not i["exists"] or i["age_s"] is None or i["age_s"] >= max_age_h * 3600:
        return None
    try:
        with open(i["path"], "rb") as f:
            return f.read()
    except OSError:
        return None


def blocked_until(now=None, d=None):
    """Unix time before which nobody asks CelesTrak (a refusal is holding), or 0."""
    d = d or shared_dir()
    now = time.time() if now is None else now
    b = _read_state(d).get("blocked_until", 0)
    return b if b > now else 0


def note_refusal(code, by, now=None, d=None):
    """Record a refusal from a request made outside get_active (a single-satellite request), so the other program holds back too."""
    d = d or shared_dir()
    now = time.time() if now is None else now
    with _Lock(d):
        st = _read_state(d)
        if code in STOP_CODES:
            st["blocked_until"] = max(st.get("blocked_until", 0), now + (BLOCK_403_S if code == 403 else BLOCK_OTHER_S))
        st["last_error"] = "HTTP %s by %s" % (code, by)
        st["last_error_t"] = now
        _write_state(d, st)


def put_file(data, by, fetched=None, d=None):
    """Put a list the user saved by hand into the shared folder, dated `fetched` (default now), unless the folder already has a newer one.
    Returns True when it was installed.  This is no request to CelesTrak, so the request time and any refusal are left alone."""
    d = d or shared_dir()
    fetched = time.time() if fetched is None else fetched
    with _Lock(d):
        st = _read_state(d)
        path = os.path.join(d, FILE)
        have = st.get("fetched") or (os.path.getmtime(path) if os.path.exists(path) else 0)
        if have >= fetched:
            return False
        _write_atomic(path, data)
        st.update(fetched=fetched, by=by, n_bytes=len(data))
        _write_state(d, st)
        return True
