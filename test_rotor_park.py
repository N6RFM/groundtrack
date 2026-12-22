"""
Self-test for the rotor park position: rotor_settings.park_position / set_keys, set_rotor --park, and run_passes'
after_pass_action. Touches no real station and no rotor: it works on a temporary satellites.yaml.

    python3 test_rotor_park.py
"""
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import yaml

import rotor_settings as rs
import run_passes as rp

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def test_position():
    assert rs.park_position({}) is None
    assert rs.park_position({"rot_park_az": 5}) is None                    # both keys needed
    assert rs.park_position({"rot_park_az": 5, "rot_park_el": 15}) == (5.0, 15.0)
    assert rs.park_position({"rot_park_az": 400, "rot_park_el": 15}) is None
    assert rs.park_position({"rot_park_az": 5, "rot_park_el": 95}) is None
    assert rs.park_gap_min({}) == 20.0 and rs.park_gap_min({"rot_park_gap_min": 45}) == 45.0
    assert rs.park_problem(5, 15) is None and rs.park_problem(5, 120) and rs.park_problem(-1, 10)


def test_set_keys_keeps_comments():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "satellites.yaml")
        open(p, "w").write("rot_host: 127.0.0.1   # rotctld\nrot_port: 4533\nrot_threshold_deg: 5\n\nsatellites:\n  - name: X\n")
        rs.set_keys(p, {"rot_park_az": 5, "rot_park_el": 15})
        text = open(p).read()
        assert "rot_host: 127.0.0.1   # rotctld" in text and "rot_park_az: 5" in text and "rot_park_el: 15" in text
        assert text.index("rot_park_az") < text.index("satellites:")
        assert rs.park_position(yaml.safe_load(text)) == (5.0, 15.0)
        rs.set_keys(p, {"rot_park_az": None, "rot_park_el": None})
        assert "rot_park" not in open(p).read()


def test_set_rotor_cli():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "satellites.yaml"), "w").write("rot_host: 127.0.0.1\nrot_port: 4533\n\nsatellites:\n  - name: X\n")
        env = dict(os.environ, PYTHONPATH=HERE)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "set_rotor.py"), *a], cwd=d, env=env, capture_output=True, text=True)
        r = run("--park", "5", "15")
        assert r.returncode == 0 and "parks at azimuth 5, elevation 15" in r.stdout, r.stdout + r.stderr
        assert yaml.safe_load(open(os.path.join(d, "satellites.yaml")))["rot_park_el"] == 15
        assert run("--park", "5", "120").returncode != 0
        r = run("--no-park")
        assert r.returncode == 0 and "not parked" in r.stdout, r.stdout + r.stderr
        assert "rot_park" not in open(os.path.join(d, "satellites.yaml")).read()


def test_after_pass_action():
    far, near = NOW + timedelta(minutes=45), NOW + timedelta(minutes=10)
    park = (5.0, 15.0)
    assert rp.after_pass_action(park, 20, far, NOW, False) == "park"
    assert rp.after_pass_action(park, 20, None, NOW, False) == "park"           # no pass left
    assert rp.after_pass_action(park, 20, near, NOW, False) == "preposition"    # next pass is soon
    assert rp.after_pass_action(None, 20, far, NOW, False) == "preposition"     # no park position set
    assert rp.after_pass_action(park, 20, far, NOW, True) == "preposition"      # the lorascan scanner parks it


def test_rest_after_pass_parks():
    class Rot:
        def __init__(self): self.sent = []
        def point(self, az, el): self.sent.append((az, el))
    cfg = {"rot_park_az": 5, "rot_park_el": 15}
    rot = Rot()
    rp.rest_after_pass(rot, cfg, [], {}, {}, None, None, NOW)                     # no pass left: park
    assert rot.sent == [(5.0, 15.0)]
    rot = Rot()
    rp.rest_after_pass(rot, {}, [], {}, {}, None, None, NOW)                      # nothing set: nothing to point at either
    assert rot.sent == []
    rp.rest_after_pass(None, cfg, [], {}, {}, None, None, NOW)                    # no rotor: no error


def test_scanner_parks_needs_the_hold_script():
    assert rp.scanner_parks({}) is False
    assert rp.scanner_parks({"lorascan_hold_script": "x", "lorascan_url": "http://127.0.0.1:9"}, timeout=0.3) is False   # nothing listens


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
