"""A2-008 supervised PC2 diagnostic only. No production voice changes."""
import asyncio
import math
import signal
import sys
from pathlib import Path
from time import monotonic as clock

from body.nav import PcdSlamNav, planar_dist
from body.robot import RealRobot, LYING_MODES
from body.topology import TopologyPlaces, distance_to_edge


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def stable(a, b):
    return planar_dist(a, b) < .025 and abs(math.remainder(a["yaw"]-b["yaw"], math.tau)) < .05


def quiet(sm):
    return math.hypot(sm["vx"], sm["vy"]) < .05 and abs(sm["vyaw"]) < .08


async def trial(execute):
    home = Path.home()
    places = TopologyPlaces(home / "dist/files/topoSingle/lab_empty0/data.json")
    pcd = home / "lab_empty.pcd"
    places.verify_pcd(pcd)
    start, goal = [places.find(name)[1] for name in ("1号点", "2号点")]
    require(places.map == "lab_empty" and planar_dist(start, dict(x=0,y=0)) < .02
            and planar_dist(goal, dict(x=2,y=0)) < .02, "unexpected map")
    robot = RealRobot("eth0")
    nav = PcdSlamNav("127.0.0.1", pcd, places.map)
    log = (home / "graph_pid_ws/bin/logs/controller/INFO.log").open(errors="replace")
    task = asyncio.current_task()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(sig, task.cancel)
    await nav.start()
    active = False

    def sample():
        p, o, c = nav.pose(), robot.pose(), nav.ctrl()
        require(all(nav.ws_ok.values()) and p and p["age"] < .5 and p["map"] == places.map
                and c and c["age"] < .65 and o and o["age"] < .15, "stale telemetry")
        require(o["mode"] not in LYING_MODES and distance_to_edge(p, start, goal) < 1., "pose outside limits")
        return p, o, c

    def following(c):
        sm = c["stateMachine"]
        require(sm["state"] == "FOLLOWING" and not c["is_arrived"]
                and planar_dist(c["targetPose"], goal) < .02 and nav.result_seq == seq,
                "original task no longer following")
        return sm

    try:
        await asyncio.sleep(2)
        require(await asyncio.to_thread(nav.is_localized), "not localized")
        base, origin, _ = sample()
        for _ in range(12):
            await asyncio.sleep(.05)
            p, o, c = sample()
            require(stable(origin, o) and planar_dist(p,start) < .2 and abs(p["yaw"]) < .2
                    and c["stateMachine"]["state"].lower() == "ready", "start not ready")
        print("ready", p, o, flush=True)
        if not execute:
            return
        seq = nav.result_seq
        active = True
        began = clock()
        await asyncio.wait_for(asyncio.to_thread(nav.goto, goal, 0, .30), 1.5)
        while clock()-began < 3:
            p, o, c = sample()
            if clock()-began > 1:
                following(c)
            if planar_dist(p,base) > .48:
                break
            await asyncio.sleep(.04)
        following(c)
        require(planar_dist(origin,o) > .1, "no measured motion")
        log.seek(0, 2)
        sent = clock()
        ack = await asyncio.to_thread(nav.call, 1201)
        require(ack.get("errorCode", 0) == 0, "pause rejected")
        print("pause", ack, p, flush=True)
        planner = False
        anchor = None
        while True:
            await asyncio.sleep(.04)
            p, o, c = sample()
            sm = following(c)
            lines = log.read()
            require("PLANNER Stop" not in lines and "PLANNER Resume" not in lines, "controller changed")
            planner |= "PLANNER Pause" in lines
            if quiet(sm) and c["age"] < clock()-sent:
                if anchor is None or not stable(anchor[0],o) or not stable(anchor[1],p):
                    anchor = o, p, clock()
                if planner and clock()-anchor[2] >= .20:
                    break
            else:
                anchor = None
            require(clock()-sent < 1.25, "unconfirmed pause")
        require(clock()-sent < 1.35, "late pause")
        print("planner pause + quiet", clock()-sent, p, sm, flush=True)
        for i in range(45):
            await asyncio.sleep(.05)
            p, o, c = sample()
            sm = following(c)
            require(stable(anchor[0],o) and stable(anchor[1],p) and quiet(sm)
                    and "PLANNER " not in log.read(), "pause unstable")
            if i == 30:
                require(await asyncio.wait_for(asyncio.to_thread(nav.is_localized), .6), "localization lost")
        require(planar_dist(p,goal) > .45, "too near goal")
        print("resume same target", p, sm, flush=True)
        await asyncio.wait_for(asyncio.to_thread(nav.resume), 1.5)
        while clock()-began < 35:
            await asyncio.sleep(.05)
            p, o, c = sample()
            result = nav.result_since(seq)
            if result:
                print("result", result, p, flush=True)
                require(result.get("is_arrived") and not result["errorCode"]
                        and planar_dist(p, goal) <= .35, "arrival failed")
                await asyncio.sleep(.7)
                _, stop, _ = sample()
                await asyncio.sleep(.5)
                p, o, c = sample()
                require(stable(stop,o) and planar_dist(p,goal) <= .35, "check final stop")
                active = False
                print("stopped", p, "localized", await asyncio.to_thread(nav.is_localized))
                return
        raise RuntimeError("timeout")
    finally:
        try:
            if active:
                print("protective stop", flush=True)
                try:
                    await asyncio.to_thread(nav.terminate)
                finally:
                    await asyncio.to_thread(robot.stop_move)
        finally:
            log.close()
            await nav.close()


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--supervised-leg12"]), "unexpected arguments")
    asyncio.run(trial(bool(sys.argv[1:])))
