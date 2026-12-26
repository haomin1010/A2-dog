"""A2-008 isolated PC2 trial. Default checks only. No retries."""
import asyncio
import math
import signal
import sys
from pathlib import Path
from time import monotonic as now
from body.leg_control import LegControl, stable, require
from body.nav import PcdSlamNav, planar_dist
from body.robot import RealRobot
from body.skills import Skills
from body.topology import TopologyPlaces, distance_to_edge


from body.leg_control import check_deadlines, old_interrupt


async def main():
    home = Path.home()
    places = TopologyPlaces(home / "dist/files/topoSingle/lab_empty0/data.json")
    pcd = home / "lab_empty.pcd"
    places.verify_pcd(pcd)
    first, old, new = (places.find(str(i)+"号点")[1] for i in (1, 10, 6))
    for p, xy in zip((first, old, new), [(0,0),(4.91,-2.06),(8,0)]):
        require((p["x"],p["y"]) == xy, "map changed")
    robot = RealRobot()
    nav = PcdSlamNav("127.0.0.1", pcd, places.map)
    skills = Skills(robot, nav=nav, places=places)
    task = asyncio.current_task()
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, task.cancel)

    def sample():
        p, o, c = skills.topology_pose(), robot.pose(), nav.ctrl()
        require(p and p["age"] < .6 and o and o["age"] < .2 and c and c["age"] < .7
                and skills.current_posture() == "standing", "lost telemetry/posture")
        return p, o, c

    async def check_location():
        require(await asyncio.to_thread(nav.is_localized), "no localization")
        p = sample()[0]
        print("localized", now(), p["x"], p["y"])

    await nav.start()
    active = False
    try:
        await asyncio.sleep(2)
        await check_location()
        base, origin, _ = sample()
        for _ in range(10):
            await asyncio.sleep(.05)
            p, o, c = sample()
            require(stable(origin,o) and planar_dist(p,first)<.18 and abs(p["yaw"])<.2
                    and c["stateMachine"]["state"].upper() in ("FINISHED","READY"), "start")
        if sys.argv[1:] != ["--once-1-10-6"]:
            return
        seq = nav.result_seq
        leg = LegControl(skills,"10号点",old,seq)
        active = True
        began = now()
        await asyncio.to_thread(nav.goto,old,0,.30)
        while True:
            await asyncio.sleep(.05)
            p,o,c = sample()
            require(now()-began < 16, "first leg timeout")
            require(nav.result_seq == seq, "first leg ended")
            require(distance_to_edge(p,base,old)<1, "first leg deviation")
            if planar_dist(p,base) >= .45 and planar_dist(p,old)>2:
                leg.sample()
                break
        print("pause requested",now(),p["x"],p["y"])
        await leg.pause()
        for _ in range(30):
            await asyncio.sleep(.05)
            leg.check_hold()
        await check_location()
        leg.check_hold()
        start = sample()[0]
        print("switch",now(),start["x"],start["y"])
        require(nav.result_seq == seq, "old task ended before switch")
        sent = now()
        await asyncio.to_thread(nav.goto,new,0,.30)
        ack_seq = nav.result_seq
        acquired = last_turn = following_at = None
        seen_new = False
        confirmed = False
        interrupted = False
        blocked = None
        while True:
            await asyncio.sleep(.05)
            p,o,c = sample()
            elapsed = now()-sent
            require(elapsed < 85 and distance_to_edge(p,start,new)<1, "timeout/deviation")
            sm = c["stateMachine"]
            same = planar_dist(c["targetPose"],new)<.03
            old_finished = planar_dist(c["targetPose"],old)<.03 and sm["state"]=="FINISHED"
            fresh = c["age"] < elapsed
            require(same or (not seen_new and planar_dist(c["targetPose"],old)<.03),
                    "unexpected target")
            check_deadlines(elapsed, acquired, confirmed, last_turn)
            r = nav.result_since(seq)
            if r:
                print("result",now(),r)
                require(nav.result_seq == seq+1, "ambiguous multiple results")
                seq += 1
                if old_interrupt(r, elapsed, seq==ack_seq, fresh and old_finished,
                                 seen_new, interrupted):
                    interrupted = True
                    print("pending old interruption",now())
                    continue
                require(confirmed and not r["errorCode"] and r["is_arrived"]
                        and planar_dist(p,new)<.35,"unexpected result")
                break
            if fresh and same and sm["state"] in ("ROTATION","FOLLOWING"):
                if not seen_new:
                    acquired = last_turn = elapsed
                    turn_yaw = p["yaw"]
                    seen_new = True
                    print("controller target 6",now(),sm["state"])
                    await check_location()
                if abs(math.remainder(p["yaw"]-turn_yaw, 2*math.pi)) > .05:
                    last_turn, turn_yaw = elapsed, p["yaw"]
                if sm["state"]=="FOLLOWING" and not confirmed:
                    following_at = elapsed
                    print("following",now(),"transition",elapsed-acquired)
                    confirmed = True
            if c.get("obsInfo",{}).get("state"):
                blocked = blocked or now()
                require(now()-blocked<12,"blocked")
            else:
                blocked = None
            if confirmed and elapsed-following_at>6:
                require(planar_dist(p,start)>.1,"no progress")
        await asyncio.sleep(1)
        anchor=sample()[1]
        for _ in range(30):
            await asyncio.sleep(.1)
            p,o,c=sample()
            require(stable(anchor,o) and planar_dist(p,new)<.35 and c["is_arrived"]
                    and c["stateMachine"]["state"]=="FINISHED","final hold")
        active=False
        await check_location()
        print("PASS",now(),"interruption receipt",interrupted)
    finally:
        try:
            if active:
                print("protective termination",now())
                try:
                    await asyncio.to_thread(nav.terminate)
                finally:
                    await asyncio.to_thread(robot.stop_move)
        finally:
            await nav.close()


if __name__ == "__main__":
    asyncio.run(main())
