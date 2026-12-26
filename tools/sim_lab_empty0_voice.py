"""Exercise the patrol intent and body protocol with simulated motion."""
import argparse
import asyncio
from pathlib import Path

from body.nav import MockNav
from body.robot import MockRobot
from body.server import BodyServer
from body.skills import NavConfig, Skills
from body.topology import TopologyPlaces
from brain.body_client import BodyClient
from common.waypoints import patrol_requested, patrol_stop_requested


class RecordingNav(MockNav):
    def __init__(self):
        super().__init__(speedup=12.0)
        self.requests = []

    def goto(self, pose, mode=1, speed=0.3, gait=0):
        self.requests.append((pose, mode, speed))
        return super().goto(pose, mode, speed, gait)


async def verify(topology):
    places = TopologyPlaces(topology)
    route = places.patrol_route()
    expected = tuple(f"{i}\u53f7\u70b9" for i in range(1, 15))
    assert route == (*expected, expected[0])
    assert patrol_requested("\u5f00\u59cb\u5de1\u56de")
    assert patrol_stop_requested("\u505c\u6b62\u5de1\u56de")
    assert not patrol_requested("\u4e09\u53f7")

    robot = MockRobot()
    nav = RecordingNav()
    nav_cfg = NavConfig(mode=0, speed=0.30, patrol_edge_limits=dict.fromkeys(zip(route, route[1:]), 1.0))
    body = BodyServer(robot, Skills(robot, nav=nav, places=places, nav_cfg=nav_cfg))
    robot.stand_up()
    nav.localize_at(places.map, places.find(route[0])[1])
    await nav.start()
    server = await asyncio.start_server(body.handle, "127.0.0.1", 0)
    client = BodyClient("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await client.connect()
        while not nav.is_localized():
            await asyncio.sleep(0.05)
        assert not nav.requests
        ok, result = await asyncio.wait_for(client.call("patrol", {}), timeout=30)
        assert ok, result
        assert len(nav.requests) == 14
        for request, waypoint in zip(nav.requests, route[1:]):
            pose, mode, speed = request
            expected_pose = places.find(waypoint)[1]
            assert mode == 0 and speed == 0.30
            assert (pose["x"], pose["y"]) == (expected_pose["x"], expected_pose["y"])
        print("PASS: recognized patrol/stop intents and 14 TCP-driven mock legs at mode 0, 0.30 m/s")
        print(result)
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
        await nav.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("topology", type=Path)
    args = parser.parse_args()
    asyncio.run(verify(args.topology))
