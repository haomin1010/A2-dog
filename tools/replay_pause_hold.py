"""Offline SLAM replay only. No SDK, live subscriptions or writes to the robot."""
import argparse
import asyncio
import io
import math
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from body import leg_control
from body.nav import PcdSlamNav, planar_dist, quat_yaw


def samples(path, start_ns, end_ns):
    rows = []
    with path.open() as stream:
        for line in stream:
            if line.startswith("#"):
                continue
            ts, *parts = line.strip().split(",")
            if start_ns <= int(ts) <= end_ns:
                p = dict(zip(("x", "y", "z", "q_x", "q_y", "q_z", "q_w"), map(float, parts)))
                p["yaw"] = quat_yaw(p)
                rows.append(((int(ts) - start_ns) / 1e9, p))
    if len(rows) < 5 or any(not 0 < b[0]-a[0] <= .21 for a,b in zip(rows,rows[1:])):
        raise ValueError("missing or discontinuous SLAM samples")
    return [(t - rows[0][0], p) for t, p in rows]


async def replay(rows, delay=0.):
    # Compare a fixed early reference to the actual pause and hold path.
    # Control speed and independent body odometry were not recorded.
    first = rows[0][1]
    old = next((t for t,p in rows if planar_dist(first,p) >= .025 or
                abs(math.remainder(first["yaw"] - p["yaw"], math.tau)) >= .05), None)
    clock = [-.197]
    marker = io.StringIO()
    goal = dict(x=10., y=0.)
    def stamp():
        return clock[0]

    def pose():
        t, p = next((t,p) for t,p in reversed(rows) if t+delay <= stamp())
        return dict(p, age=stamp()-t)

    class FakeNav(PcdSlamNav):
        def __init__(self):
            self.result_seq = 0

        def ctrl(self):
            return dict(targetPose=goal, age=0., is_arrived=False,
                        stateMachine=dict(state="FOLLOWING", isPause=False, vx=0., vy=0., vyaw=0.))

        def call(self, api):
            assert api == 1201
            marker.write("PLANNER Pause\n")
            marker.seek(0)
            clock[0] = -.095
            return {"errorCode": 0}

        def is_localized(self):
            return True

    async def call(fn, *args):
        return fn(*args)

    async def sleep(seconds):
        clock[0] += seconds
        # The trace starts at the candidate anchor. Skip unrecorded polls.
        while clock[0] < delay:
            clock[0] += seconds

    odom = dict(x=0., y=0., yaw=0., age=0.)
    skills = NS(nav=FakeNav(), nav_abort=False, topology_pose=pose,
                current_posture=lambda:"standing", robot=NS(pose=lambda:odom))
    leg = leg_control.LegControl(skills, "10号点", goal, 0)
    with patch.object(leg_control, "monotonic", stamp), \
            patch.object(leg_control, "asyncio", NS(sleep=sleep, to_thread=call)), \
            patch.object(Path, "open", return_value=marker):
        await leg.pause()
        anchor = leg.anchor
        remaining = [(t,p) for t,p in rows if t+delay >= stamp()]
        assert remaining, "log ends before hold"
        for t,p in remaining:
            clock[0] = t+delay
            leg.check_hold()
            assert leg.anchor is anchor
        peak = max(planar_dist(anchor[0],p) for t,p in remaining)
        print(f"first-to-last={planar_dist(first,rows[-1][1])*1000:.3f}mm old_first_fail={old} "
              f"delay={delay:.2f}s anchor_t={anchor[2]:.3f}s hold_peak={peak*1000:.3f}mm "
              f"frames={len(remaining)} phase={leg.phase}")
        assert leg.phase == "paused"
        return old


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("odom", type=Path)
    parser.add_argument("start_ns", type=int)
    parser.add_argument("end_ns", type=int)
    args = parser.parse_args()
    data = samples(args.odom, args.start_ns, args.end_ns)
    for dt in (0., .04, .09):
        asyncio.run(replay(data, dt))
