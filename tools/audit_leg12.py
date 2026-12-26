"""Offline summary of a single supervised pause. Never drives the robot."""
import json
import math
import sys
from pathlib import Path


def summarize(path):
    rows = sorted(map(json.loads, Path(path).read_text().splitlines()), key=lambda r: r["t_ns"])
    calls = [r for r in rows if r["kind"] == "request"]
    pauses = [r for r in calls if r["data"]["api"] == 1201]
    if len(pauses) != 1:
        raise ValueError("Expected one pause, found %d" % len(pauses))
    zero = pauses[0]["t_ns"]
    end = next(r["t_ns"] for r in calls if r["t_ns"] > zero and r["data"]["api"] in (1202, 1901))
    frames = [r["data"]["data"]["stateMachine"] for r in rows
              if zero <= r["t_ns"] < end and r["kind"] == "ctrl_info"]
    print(path, "requests", [r["data"]["api"] for r in calls])
    print("duration", (end-zero)/1e9, "frames", len(frames),
          "pause flags", sum(s["isPause"] is True for s in frames))
    for label, start, stop in (("before", zero-300000000, zero), ("hold", zero, end)):
        samples = [r["data"] for r in rows if start <= r["t_ns"] < stop and r["kind"] == "odom"]
        if len(samples) < 3:
            print(label, "insufficient odometry")
            continue
        print(label, "max speed m/s", round(max(math.hypot(o["vx"],o["vy"]) for o in samples), 4),
              "max displacement m", round(max(math.hypot(o["x"]-samples[0]["x"], o["y"]-samples[0]["y"])
                                              for o in samples), 4))


if __name__ == "__main__":
    for filename in sys.argv[1:]:
        summarize(filename)
