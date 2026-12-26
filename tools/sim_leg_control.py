"""Local TCP simulation, synthetic map, no robot or cloud."""
import asyncio
import json
import os
import tempfile
from pathlib import Path

from body.nav import MockNav
from body.robot import MockRobot
from body.server import BodyServer
from body.skills import Skills
from body.topology import TopologyPlaces
from brain.body_client import BodyClient
from common.waypoints import leg_intent


async def test_brain(server, nav, skills, start, body):
    from types import SimpleNamespace
    from unittest.mock import patch
    from brain import main
    from brain.behaviors import Behaviors
    from unittest.mock import AsyncMock
    nav.ws_ok["mock"] = True
    nav.localize_at("lab_empty", start)
    nav.calls.clear()
    args = SimpleNamespace(host="127.0.0.1", port=server.sockets[0].getsockname()[1],
                           model="mock", chat_model="mock", no_mic=True, video="off",
                           dashboard=False, quiet=True, hfov=80, wake=False, followup=False)
    queue_ready = asyncio.get_running_loop().create_future()

    def feed(loop, queue, *_):
        loop.call_soon_threadsafe(queue_ready.set_result, queue)

    async def until(condition):
        for _ in range(120):
            if condition():
                return
            await asyncio.sleep(.05)
        raise AssertionError(nav.calls)

    with patch.object(main, "input_thread", feed), patch.object(main, "OpenAI"), \
            patch.object(main.config, "DASHSCOPE_API_KEY", "mock"), \
            patch.object(main.Planner, "plan", side_effect=AssertionError("unexpected LLM")):
        brain = asyncio.create_task(main.amain(args))
        done, _ = await asyncio.wait([brain, queue_ready], return_when=asyncio.FIRST_COMPLETED)
        if brain in done:
            await brain
            raise AssertionError("brain exited")
        q = await queue_ready
        nav.terminate()
        nav.calls.clear()
        await asyncio.sleep(.55)
        with patch.object(Behaviors, "announce", new_callable=AsyncMock) as spoken:
            q.put_nowait(("voice", "你现在是什么状态？"))
            await until(lambda: spoken.await_count == 1)
            assert "定位未开启" in spoken.await_args.args[0]
            q.put_nowait(("voice", "你现在定位还开启着吗？"))
            await until(lambda: spoken.await_count == 2)
            assert "定位未开启" in spoken.await_args.args[0] and not nav.calls
            print("PASS reported status locally without navigation or cloud planning")
        q.put_nowait(("voice", "逆向巡航一圈"))
        await asyncio.sleep(.1)
        q.put_nowait(("voice", "确认一号点定位"))
        await asyncio.sleep(.1)
        q.put_nowait(("voice", "我在一号点，请初始化定位"))
        await asyncio.sleep(1.3)
        q.put_nowait(("voice", "确认二号点定位"))
        await asyncio.sleep(.1)
        assert not nav.calls
        for phrase in ("你完成定位了吗？", "去一号点进行定位", "请在一号点完成定位。", "确认一号艇就位。"):
            q.put_nowait(("voice", phrase))
            await asyncio.sleep(1.3)
        assert not nav.calls
        q.put_nowait(("voice", "确定一号点定位"))
        await until(lambda: nav.is_localized())
        await asyncio.sleep(.6)
        assert nav.calls == ["localize_auto"], nav.calls
        for phrases in (("请开启定位，你在一号点。",),
                        ("你现在在一号点，请完成初始化定位。",),
                        ("请开启定位", "你在一号点"),
                        ("请核实当前位置并完成定位", "一号点")):
            nav.terminate()
            nav.calls.clear()
            await asyncio.sleep(.45)
            for phrase in phrases:
                assert not nav.calls
                q.put_nowait(("voice", phrase))
                await asyncio.sleep(1.3)
            await until(lambda: nav.is_localized())
            await asyncio.sleep(.5)
            assert nav.calls == ["localize_auto"], nav.calls
        for phrase in ("检查一下我在哪", "请在当前位置完成定位", "核实当前位置并完成定位", "去二号点定位"):
            q.put_nowait(("voice", phrase))
            await asyncio.sleep(1.3)
        q.put_nowait(("voice","你现在在一号点，请完成初始化定位。"))
        await asyncio.sleep(1.3)
        q.put_nowait(("voice","你在五号点请开启定位"))
        await asyncio.sleep(1.3)
        assert nav.calls == ["localize_auto"] and nav.is_localized()
        nav.calls.clear()
        print("PASS explicit seed in either order, missing point follow-up, repeat and conflict")
        for phrase in ("不要解除定位", "解除定位再去二号点", "请关闭定位", "解除定位"):
            q.put_nowait(("voice", phrase))
            await asyncio.sleep(1.3)
        assert nav.calls == ["terminate"] and not nav.is_localized()
        q.put_nowait(("voice", "你在一号点请开启定位"))
        await until(nav.is_localized)
        await asyncio.sleep(.65)
        assert nav.calls == ["terminate", "localize_auto"]
        nav.calls.clear()
        print("PASS voice idle release, repeated release and explicit re-seed")
        q.put_nowait(("voice", "去二号点"))
        await until(lambda: skills.leg and nav.pose()["x"] > .1)
        q.put_nowait(("voice", "解除定位"))
        q.put_nowait(("voice", "任务进度"))
        q.put_nowait(("voice", "你现在是什么状态"))
        q.put_nowait(("voice", "停下来"))
        q.put_nowait(("voice", "继续"))
        await until(lambda: skills.leg and skills.leg.phase == "paused")
        await asyncio.sleep(.2)
        with patch.object(Behaviors, "announce", new_callable=AsyncMock) as spoken:
            q.put_nowait(("voice", "汇报一下当前状态"))
            await until(lambda: spoken.await_count == 1)
            assert "已暂停" in spoken.await_args.args[0] and "定位有效" in spoken.await_args.args[0]
            assert skills.leg.phase == "paused" and nav.calls == ["goto","pause"]
        q.put_nowait(("voice", "关闭定位"))
        q.put_nowait(("voice", "去五号点"))
        q.put_nowait(("voice", "继续去五号点"))
        await asyncio.sleep(.2)
        assert nav.calls == ["goto", "pause"]
        q.put_nowait(("voice", "继续去二号点"))
        await until(lambda: not skills.nav_busy)
        assert nav.calls == ["goto", "pause", "resume"] and nav.pose()["x"] > 1.65
        body.replace_enabled = True
        q.put_nowait(("voice", "去四号点"))
        await until(lambda: skills.leg and skills.leg.name == "4号点")
        q.put_nowait(("voice", "去三号点"))
        await asyncio.sleep(.3)
        assert skills.leg.name == "4号点"
        q.put_nowait(("stop_only", "别动"))
        await until(lambda: skills.leg and skills.leg.phase == "paused")
        await asyncio.sleep(.4)
        q.put_nowait(("ignored", "去三号点"))
        q.put_nowait(("voice", "去九十九号点"))
        await asyncio.sleep(.25)
        assert skills.leg.phase == "paused" and skills.leg.name == "4号点"
        q.put_nowait(("voice", "去三号点"))
        await until(lambda: not skills.nav_busy)
        assert nav.calls[-3:] == ["goto","pause","goto"] and nav.is_localized()
        assert abs(nav.pose()["x"]-4.) < .35
        print("PASS voice replacement")
        await asyncio.sleep(.5)
        before = len(nav.calls)
        q.put_nowait(("voice", "先去四号点，再去九十九号点"))
        await asyncio.sleep(.3)
        assert len(nav.calls) == before
        q.put_nowait(("voice", "先去四号点，停一秒，再去五号点"))
        await until(lambda: body.current == "wait")
        assert abs(nav.pose()["x"]-6) < .35
        await until(lambda: not skills.nav_busy and abs(nav.pose()["x"]-8) < .35)
        assert nav.calls[before:] == ["goto","goto"]
        await asyncio.sleep(.5)
        q.put_nowait(("voice", "去五号点等五秒再去六号点"))
        await until(lambda: body.current == "wait")
        q.put_nowait(("stop_only", "别动"))
        await until(lambda: body.current is None)
        await asyncio.sleep(.5)
        assert nav.calls[before:] == ["goto","goto"]
        print("PASS voice route: reject invalid tail, timed wait, stop during wait")
        q.put_nowait(("voice", "先去四号点，原地转一圈，再去三号点"))
        await until(lambda: body.current == "turn")
        await asyncio.sleep(10)
        await until(lambda: not skills.nav_busy and abs(nav.pose()["x"]-4) < .35)
        assert nav.is_localized()
        assert nav.calls[before:] == ["goto"]*4
        print("PASS voice route: go, full turn, go with localization")
        await asyncio.sleep(.5)
        q.put_nowait(("voice", "先去五号点再去六号点"))
        await until(lambda: skills.leg and nav.pose()["x"]>4.2)
        q.put_nowait(("stop_only", "别动"))
        await until(lambda: skills.leg and skills.leg.phase=="paused")
        await asyncio.sleep(.4)
        q.put_nowait(("voice", "你现在执行到哪里了"))
        q.put_nowait(("voice", "上次八号点有几个人"))
        q.put_nowait(("voice", "去四号点"))
        await until(lambda: not skills.nav_busy and abs(nav.pose()["x"]-6) < .35)
        await asyncio.sleep(.5)
        assert not skills.nav_busy and nav.calls[before+4:] == ["goto","pause","goto"]
        print("PASS paused replacement clears route tail")
        q.put_nowait(("voice", "先去五号点等五秒再去三号点"))
        await until(lambda: skills.leg and nav.pose()["x"] > 6.15)
        q.put_nowait(("stop_only", "菠萝停下"))
        await until(lambda: skills.leg and skills.leg.phase == "paused")
        await asyncio.sleep(.5)
        q.put_nowait(("voice", "修改后续任务，等两秒再去四号点。"))
        await asyncio.sleep(.5)
        assert skills.leg.phase == "paused" and skills.leg.name == "5号点"
        q.put_nowait(("voice", "继续"))
        await until(lambda: body.current == "wait")
        await until(lambda: body.current == "go_to")
        await until(lambda: not skills.nav_busy and abs(nav.pose()["x"]-6) < .35)
        assert nav.calls[-4:] == ["goto","pause","resume","goto"]
        print("PASS voice edit held until explicit resume, arrived at changed destination")
        q.put_nowait(("eof", ""))
        await brain
        print("PASS brain dispatch", nav.calls)


async def test_controller(root):
    from unittest.mock import patch
    from body.nav import PcdSlamNav
    from body.leg_control import LegControl
    from types import SimpleNamespace

    path = root / "graph_pid_ws/bin/logs/controller/INFO.log"
    path.parent.mkdir(parents=True)
    path.write_text("PLANNER Pause\n")
    fixed = dict(x=0., y=0., yaw=0., age=0.)
    goal = dict(x=2., y=0.)
    sm = dict(state="FOLLOWING", isPause=False, vx=0., vy=0., vyaw=0.)

    class FakePC(PcdSlamNav):
        def __init__(self):
            self.result_seq = 0
            self.write_pause = False

        def call(self, api):
            assert api == 1201
            if self.write_pause:
                with path.open("a") as stream:
                    stream.write("PLANNER Pause\n")
            return {"errorCode": 0}

        def ctrl(self):
            return dict(targetPose=goal, stateMachine=sm, age=0., is_arrived=False)

        def is_localized(self):
            return True

    nav = FakePC()
    skills = SimpleNamespace(nav=nav, nav_abort=False, robot=SimpleNamespace(pose=lambda: fixed),
                             current_posture=lambda: "standing", topology_pose=lambda: fixed)
    with patch.object(Path, "home", return_value=root):
        for phase, emit, speed, expected in (
                ("FOLLOWING", False, 0., False), ("FOLLOWING", True, .3, False),
                ("FOLLOWING", True, 0., True), ("ADJUSTMENT", True, 0., True),
                ("ROTATION", True, 0., True), ("ADJUSTMENT", False, 0., False)):
            sm["state"] = phase
            nav.write_pause = emit
            sm["vx"] = speed
            leg = LegControl(skills, "2号点", goal, 0)
            try:
                await leg.pause()
            except RuntimeError as exc:
                assert str(exc) == "停车未确认" and not expected
            else:
                assert expected and leg.phase == "paused"
                leg.check_hold()
                for change in (dict(vyaw=.1), dict(state="FINISHED"), dict(state="OTHER")):
                    with patch.dict(sm, change):
                        try:
                            leg.check_hold()
                        except RuntimeError:
                            pass
                        else:
                            raise AssertionError(change)
        print("PASS fresh planner evidence and stable hold in following, rotation and adjustment")
    async def exercise(code=15, wrong=False, abort=False, fast=False, history=True):
        nav.result_seq = 0
        dest = dict(x=3., y=0.)
        def goto(*args):
            nav.result_seq += 1
        nav.goto = goto
        nav.result_since = lambda seq: None if seq else dict(errorCode=code, targetNodeName=9999, is_arrived=False)
        frames = iter([(goal,"FINISHED"),(dest,"ROTATION"),(dest,"FOLLOWING")])
        if fast:
            next(frames)
        nav.finished_since = lambda sent, target: history and target == goal
        def ctrl():
            target,state = next(frames)
            if abort and state=="ROTATION":
                skills.nav_abort = True
            return dict(targetPose=fixed if wrong else target, stateMachine=dict(state=state), age=.0)
        nav.ctrl = ctrl
        leg = LegControl(skills, "2号点", goal, 0)
        skills.nav_abort = False
        await leg.switch_real(dest, SimpleNamespace(mode=0, speed=.3))
        assert leg.seq==1 and leg.switch_start == fixed

    await exercise()
    await exercise(fast=True)
    for case in [dict(fast=True, history=False), dict(code=43),dict(wrong=True),dict(abort=True)]:
        try:
            await exercise(**case)
        except RuntimeError:
            pass
        else:
            raise AssertionError(case)
    print("PASS PC2 replacement and rejection")
    print("PASS synthetic PC2 stale marker / motion / stable + new marker, isPause=false")


async def run(root):
    await test_controller(root)
    os.environ["A2_PAUSE_TRIAL"] = "1"
    path = root / "lab_empty0" / "data.json"
    path.parent.mkdir()
    path.write_text(json.dumps(dict(version=1, pcds=["lab_empty"],
        vertices={str(i): dict(pcd="lab_empty", pos=[(i-1)*2, 0, 0], rpy=[0, 0, 0])
                  for i in range(1, 15)},
        edges={str(i): dict(v=[i, i % 14 + 1]) for i in range(1, 15)})))
    places = TopologyPlaces(path)
    robot, nav = MockRobot(), MockNav(speedup=3, localize_delay=0)
    robot.stand_up()
    start = places.find("1号点")[1]
    nav.localize_at(places.map, start)
    skills = Skills(robot, nav=nav, places=places)
    body = BodyServer(robot, skills)
    server = await asyncio.start_server(body.handle, "127.0.0.1", 0)
    client = BodyClient("127.0.0.1", server.sockets[0].getsockname()[1])

    async def control(text, ok=True):
        intent = leg_intent(text) if text != "停下来" else {"action": "pause"}
        result, msg = await asyncio.wait_for(client.call("leg_control", intent), 3)
        print(text, result, msg)
        assert result == ok

    async def begin(patrol=False):
        nav.localize_at(places.map, start)
        t = asyncio.create_task(client.call("patrol", {}) if patrol else
                                client.call("go_to", {"place": "2号点"}))
        for _ in range(60):
            if skills.leg and nav.pose()["x"] > .1:
                return t
            await asyncio.sleep(.03)
        raise AssertionError(t)

    try:
        await client.connect()
        assert not leg_intent("不要继续") and not leg_intent("继续去五号点再去六号点")
        await control("继续", False)
        task = await begin()
        await asyncio.gather(control("停下来"), control("停下来"))
        await control("停下来")
        await control("继续去五号点", False)
        await control("继续巡回", False)
        assert nav.calls.count("pause") == 1 and nav.is_localized()
        await control("阿波罗，继续去二号点")
        assert (await task)[0] and nav.calls.count("goto") == 1
        task = await begin(True)
        await control("停下来")
        await control("继续巡回")
        while nav.calls.count("goto") < 3:
            await asyncio.sleep(.05)
        assert skills.leg.name == "3号点"
        await control("取消任务")
        await control("继续", False)
        assert not (await client.call("go_to", {"place": "4号点"}))[0]
        assert skills.leg.phase == "cancelled"
        await asyncio.sleep(.4)
        assert nav.calls.count("goto") == 3 and nav.is_localized()
        await control("/terminate-nav")
        assert not (await task)[0] and not nav.is_localized()
        task = await begin()
        await control("停下来")
        nav.ws_ok["mock"] = False
        assert not (await asyncio.wait_for(task, 3))[0] and not nav.is_localized()
        assert nav.calls.count("resume") == 2
        print("PASS", nav.calls)
        nav.ws_ok["mock"] = True
        task = await begin()
        replace = {"action": "replace", "place": "3号点"}
        assert not (await client.call("leg_control", replace))[0]
        body.replace_enabled = True
        await control("停下来")
        assert not (await client.call("leg_control", dict(replace, place="99号点")))[0]
        assert (await client.call("leg_control", replace))[0]
        assert (await task) == (True, "已到达3号点")
        body.replace_enabled = False
        print("PASS replacement simulation")
        await client.close()
        await asyncio.sleep(.2)
        await test_brain(server, nav, skills, start, body)
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
        await nav.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(asyncio.wait_for(run(Path(root)), 155))
