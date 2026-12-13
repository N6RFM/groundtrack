#!/usr/bin/env python3
"""hold_wrapper: the launch command is wrapped only when satellites.yaml names the lorascan wrapper, and a satellite can opt out."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_passes as rp

FG = os.path.join("flowgraphs", "scionx.py")
WRAP = os.path.join("/opt/lorascan", "tools", "lorascan_hold.py")
cmd = [sys.executable, "-u", FG, "--record-iq", "1"]
sat = {"name": "SCIONX"}

assert rp.hold_wrapper(cmd, sat, {}) == cmd, "off unless configured"
cfg = {"lorascan_hold_script": WRAP}
w = rp.hold_wrapper(cmd, sat, cfg)
assert w == [sys.executable, "-u", WRAP, "--", FG, "--record-iq", "1"], w
w = rp.hold_wrapper(cmd, sat, dict(cfg, lorascan_url="http://127.0.0.1:8081"))
assert w[3:5] == ["--scanner", "http://127.0.0.1:8081"] and w[5] == "--" and w[6:] == cmd[2:], w
assert rp.hold_wrapper(cmd, {"name": "RTL", "lorascan_hold": False}, cfg) == cmd, "opt-out"
assert rp.hold_wrapper(cmd, sat, {"lorascan_hold_script": "~/x.py"})[2] == os.path.expanduser("~/x.py")
print("hold_wrapper OK")
