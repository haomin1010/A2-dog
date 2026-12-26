"""Run one supervised clockwise/topology-numbered lap directly, without voice."""
import asyncio
import logging
import math
import signal
from argparse import ArgumentParser, Namespace
from pathlib import Path

from body.nav import NavError, PcdSlamNav
from body.robot import RealRobot
from body.skills import NavConfig, SkillError, Skills
from body.topology import TopologyPlaces
from tools.nav_cli import cmd_localize_node, fmt_pose

log = logging.getLogger("lab_empty0")
home = Path.home()
topology = home / "dist/files/topoSingle/lab_empty0/data.json"
pcd = home / "lab_empty.pcd"


async def monitor(nav):
    seq = nav.result_seq
    last_collision = None
    while True:
        result = nav.result_since(seq)
        if result is not None:
            seq = nav.result_seq
            log.info("TASK_RESULT %s | %s", result, fmt_pose(nav.pose()))
        collision = nav.collision() or {}
        if collision and collision.get("age", 10) < 1:
            if collision.get("code") != last_collision:
                last_collision = collision.get("code")
                log.info("COLLISION %s | %s", collision, fmt_pose(nav.pose()))
        else:
            last_collision = None
        await asyncio.sleep(0.10)


async def main(first_leg_only, first_edge_trial=False, full_lap_trial=False):
    places = TopologyPlaces(topology)
    places.verify_pcd(pcd)
    route = places.patrol_route()
    log.info("ROUTE %s", " -> ".join(route))
    robot = RealRobot("eth0")
    nav = PcdSlamNav("127.0.0.1", str(pcd), places.map)
    if full_lap_trial:
        edge_limits = dict.fromkeys(zip(route, route[1:]), 1.00)
    elif first_leg_only or first_edge_trial:
        edge_limits = {(route[0], route[1]): 1.00}
    else:
        edge_limits = {}
    cfg = NavConfig(speed=0.3, mode=0, patrol_edge_limits=edge_limits)
    skills = Skills(robot, nav=nav, places=places, nav_cfg=cfg)
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, task.cancel)
    watcher = None
    try:
        if await cmd_localize_node(nav, places, Namespace(number=1)):
            return 1
        _, first = places.find(route[0])
        pose = skills._require_topology_start()
        distance = math.hypot(pose["x"] - first["x"], pose["y"] - first["y"])
        if distance > skills.nav_cfg.arrive_tol:
            raise SkillError(f"Start is {distance:.2f} m from point 1; no motion sent")
        log.info("PATROL_START mode=%d speed=%.2f error=%.2fm", skills.nav_cfg.mode, skills.nav_cfg.speed, distance)
        watcher = asyncio.create_task(monitor(nav))
        if full_lap_trial:
            log.info("FULL_LAP_OVERRIDE %d directed edges edge_limit=1.00 m", len(edge_limits))
        elif edge_limits:
            log.info("FIRST_EDGE_OVERRIDE %s -> %s edge_limit=%.2f m first_leg_only=%s",
                     route[0], route[1], edge_limits[(route[0], route[1])], first_leg_only)
        result = await skills.patrol(first_leg_only=first_leg_only)
        log.info("PATROL_COMPLETE %s | %s", result, fmt_pose(nav.pose()))
        return 0
    except (NavError, SkillError) as exc:
        log.error("PATROL_STOPPED %s | %s", exc, fmt_pose(nav.pose()))
        return 1
    except asyncio.CancelledError:
        log.info("PATROL_CANCELLED | %s", fmt_pose(nav.pose()))
        return 130
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        await nav.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    parser = ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--first-leg", action="store_true", help="Test only 1 -> 2 with the 1.00 m edge limit")
    scope.add_argument("--first-edge-trial", action="store_true", help="One lap with 1.00 m only on the first edge")
    scope.add_argument("--full-lap-trial", action="store_true", help="One lap with a 1.00 m limit on each edge")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.first_leg, args.first_edge_trial, args.full_lap_trial)))
