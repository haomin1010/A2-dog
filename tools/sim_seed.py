"""Offline initialization and directed loop checks."""
import asyncio
import json
import math
import tempfile
from unittest.mock import patch
from brain.main import location_intent, match_wake, reply_matches
from body.nav import PcdSlamNav, SlamNav
from pathlib import Path
from brain.main import explicit_seed, node_request, reverse_command, location_question
from brain.executor import failure_speech
from body.skills import Skills, SkillError
from body.topology import TopologyPlaces
from body.nav import MockNav, NavError
from body.robot import MockRobot


async def reject(fn):
    try:
        await fn
    except (SkillError, NavError):
        return
    raise AssertionError("expected rejection")


async def test_pcd(robot, places):
    # Exercise the real 1804/1936 wrappers, without loading the SDK or opening sockets.
    nav = PcdSlamNav.__new__(PcdSlamNav)
    SlamNav.__init__(nav, "localhost")
    nav.map_name, nav.pcd = places.map, places.path.resolve().with_suffix(".pcd")
    nav.ws_ok = {18082: True, 18083: True}
    calls = []
    pose = places.find("1号点")[1]

    def call(api, data=None):
        calls.append(api)
        if api == 1936:
            return {"data": {"isRelocation": 1804 in calls and 1901 not in calls}}
        if api == 1901:
            assert data == {"action": "stop_all"}
            return {}
        assert api == 1804 and data["address"] == str(nav.pcd)
        return {}

    async def updates():
        while True:
            state = "ready"  # As observed on an initialized PC2 before the first leg.
            sm = dict(state=state, isPause=False, vx=.001, vy=.0, vyaw=.0)
            nav._on_info(dict(type="ctrl_info", data=dict(stateMachine=sm)))
            if 1804 in calls and 1901 not in calls:
                nav._on_info(dict(type="pos_info", data=dict(address=str(nav.pcd), currentPose=pose)))
            await asyncio.sleep(.1)

    nav.call = call
    skills = Skills(robot, nav=nav, places=places)
    skills.nav_cfg.localize_timeout = 2
    stream = asyncio.create_task(updates())
    try:
        assert await skills.verify_node() == {"localized": False}
        assert calls == [1936]
        assert "成功" in await skills.initialize_node("1号点")
        assert "无需" in await skills.verify_node()
        await reject(skills.initialize_node("2号点"))
        assert calls.count(1804) == 1 and set(calls) == {1936, 1804}
        print("PASS simulated PCD calls", calls)
        assert "已解除" in await skills.release_location()
        assert "无需重复" in await skills.release_location()
        assert calls.count(1901) == 1 and calls[-3:] == [1936]*3
        assert not skills.nav_used and not nav.pose()
        print("PASS simulated PCD idle ready release", calls)
        try:
            await asyncio.to_thread(nav._confirm_stopped, 0, False)
        except NavError:
            pass
        else:
            raise AssertionError("ready must not authorize a moving stop")
        print("PASS moving termination still requires FINISHED")
    finally:
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)


async def test(root):
    assert node_request("我现在在一号点请帮我初始化定位")== (False,"1号点")
    assert node_request("确认三号点定位")== (True,"3号点")
    for s in ("去一号点定位","在一号点和二号点定位","定位","确认一号点定位再去二号点"):
        assert node_request(s)[1] is None
    for phrase in ("开启定位，你在一号点", "你在一号点，请开启定位", "你在一号点，请初始化定位",
                   "请在一号点完成定位", "请初始化定位我现在在一号点", "一号点定位"):
        assert node_request(phrase) == (False, "1号点"), phrase
    for phrase in ("确认一号点", "确定一号点定位", "确认在一号点定位"):
        assert node_request(phrase) == (True, "1号点")
    for phrase in ("确认一号艇就位", "不要定位一号点", "去一号点进行定位", "一号点定位再去二号点"):
        assert node_request(phrase)[1] is None
    for phrase in ("请开启定位，你在一号点", "你现在在一号点，请完成初始化定位",
                   "你在1号点请开启定位", "你在一号点请完成定位", "你在一号点请完成确认定位"):
        assert explicit_seed(phrase) == "1号点", phrase
    for phrase in ("我在一号点请定位","请你在一号点完成定位","请在一号点完成定位",
                   "你不在一号点请开启定位", "你在一号点请开启定位吗", "你在一号点去二号点定位",
                   "请开启定位","确认一号点","你在一号点","你在一号点请开启定位再去三号点"):
        assert explicit_seed(phrase) is None, phrase
    assert node_request("确认一号点。阿波罗确认一号点") == (True, "1号点")
    assert location_question("你完成定位了吗")
    assert "初始化定位" in failure_speech("去3号点","请先在已知节点停稳并初始化「lab_empty」定位，确认回执通道在线")
    assert reverse_command("逆向巡航") and reverse_command("反向巡回一圈")
    assert not reverse_command("不要逆向巡航")
    for phrase in ("核实当前位置并完成定位", "请在当前位置完成定位", "请开启定位",
                   "先核实一下当前的位置，然后完成定位", "在这里定位", "开始定位"):
        assert location_intent(phrase) == ("request", None), phrase
    for phrase in ("检查一下我在哪", "你在几号点", "现在定位了吗", "你在三号点请定位吗",
                   "核实当前位置", "你在三号点请定位？"):
        assert location_intent(phrase) == ("query", None), phrase
    for phrase in ("去二号点定位", "你在三号点不要定位", "先定位再去二号点", "在三号点和四号点定位",
                   "比如说你在三号点请开启定位", "别在三号点定位"):
        assert location_intent(phrase) == ("reject", None), phrase
    assert location_intent("你在三号点请定位") == ("seed", "3号点")
    assert location_intent("请开启定位，你在三号点") == ("seed", "3号点")
    assert location_intent("我在三号点请定位") == ("request", "3号点")
    assert location_intent("请在三号点定位") == ("request", "3号点")
    assert location_intent("一号点") == ("reply", "1号点")
    for phrase in ("解除定位", "请关闭定位", "退出定位", "取消定位", "请你解除当前的定位吧"):
        assert location_intent(phrase) == ("release_location", None), phrase
    for phrase in ("不要解除定位", "关闭定位然后去二号点", "解除定位吗", "关闭定位？",
                   "解除定位再初始化", "定位", "停下来", "取消导航", "请问怎么解除定位"):
        assert location_intent(phrase) != ("release_location", None), phrase
    assert not match_wake("比如说阿波罗解除定位", ["阿波罗"])[0]
    assert location_intent("去三号点") is None
    assert location_intent("看看椅子在哪里") is None
    assert location_intent("一号点？") == ("query", None)
    assert location_intent("确认一号点？") == ("query", None)
    assert location_intent("你在一号点？") == ("query", None)
    assert not match_wake("比如说阿波罗你在三号点请定位", ["阿波罗"])[0]
    key = ("1号点", "lab_empty0", "lab_empty", (("1号点", 0),))
    waiting = dict(key=(None, *key[1:]), expires=30)
    assert reply_matches(waiting, key, 29) and not reply_matches(waiting, key, 31)
    assert not reply_matches(waiting, (*key[:3], ()), 29)
    assert not reply_matches(dict(key=key, expires=30), ("2号点", *key[1:]), 29)
    for bad in ({}, {"data": {}}, {"data": {"isRelocation": "false"}}):
        with patch.object(SlamNav, "call", return_value=bad):
            try:
                SlamNav("localhost").is_localized()
            except NavError:
                pass
            else:
                raise AssertionError(bad)
    print("PASS query/request/seed/reply, expiry, map change, quotes and malformed 1936")
    path = root / "lab_empty0" / "data.json"
    path.parent.mkdir()
    data = dict(version=1, pcds=["lab_empty"],
                vertices={str(i): dict(pcd="lab_empty", pos=[i,0,0],rpy=[0,0,0]) for i in range(1,15)},
                edges={str(i):dict(v=[i,i%14+1]) for i in range(1,15)})
    data["vertices"]["8"]["pos"][0] = 7.57
    data["vertices"]["9"]["rpy"][2] = math.radians(179)
    path.write_text(json.dumps(data))
    nav = MockNav(localize_delay=0)
    robot = MockRobot()
    robot.stand_up()
    b = Skills(robot, nav=nav, places=TopologyPlaces(path))
    await test_pcd(robot, b.places)
    await reject(b.patrol(reverse=True))
    await reject(b.initialize_node("99号点"))
    nav.ws_ok["mock"] = False
    await reject(b.initialize_node("1号点"))
    nav.ws_ok["mock"] = True
    assert not nav.calls
    assert await b.verify_node() == {"localized": False}
    assert not nav.calls
    with patch.object(nav, "is_localized", return_value=None):
        await reject(b.initialize_node("1号点"))
    assert not nav.calls
    assert "成功" in await b.initialize_node("1号点")
    assert "无需" in await b.initialize_node("1号点")
    await reject(b.initialize_node("2号点"))
    nav._yaw = math.pi
    await reject(b.initialize_node("1号点"))
    for x, deg, expected in [(1, 0, "已在1号点"), (3, 42, "在3号点附近，朝向偏差约42度"),
                             (7.28, 0, "7号点和8号点"), (2, 0, "已在2号点"),
                             (9, -179, "已在9号点"), (0, 0, "未落在已知点内")]:
        nav._x, nav._yaw = x, math.radians(deg)
        answer = await b.verify_node()
        assert expected in answer, answer
        print("PASS", answer)
    nav._x = 1
    for change in ({"map":"other"}, {"age":3}, {"age":.99}):
        with patch.object(nav, "pose", return_value=dict(nav.pose(), **change)):
            await reject(b.verify_node())
    with patch.object(nav, "is_localized", return_value=False):
        await reject(b.initialize_node("1号点"))
    with patch.object(nav, "ws_ok", {"only":True}):
        await reject(b.initialize_node("1号点"))
    with patch.object(b, "nav_busy", True):
        await reject(b.initialize_node("1号点"))
    with patch.object(robot, "move", side_effect=AssertionError("unexpected motion")):
        assert "已在1号点" in await b.verify_node()
    assert nav.calls == ["localize_auto"]
    for flag in ("nav_busy", "nav_abort", "nav_dirty", "leg", "nav_stop_unconfirmed"):
        with patch.object(b, flag, True):
            await reject(b.release_location())
    for sm in (dict(isPause=True), dict(state="following"), dict(vx=.2), dict(vyaw=.2)):
        ctrl = nav.ctrl()
        ctrl["stateMachine"].update(sm)
        with patch.object(nav, "ctrl", return_value=ctrl):
            await reject(b.release_location())
    for ctrl in (None, dict(nav.ctrl(), age=2)):
        with patch.object(nav, "ctrl", return_value=ctrl):
            await reject(b.release_location())
    with patch.object(nav, "ws_ok", {"a":True, "b":False}):
        await reject(b.release_location())
    with patch.object(nav, "is_localized", return_value=None):
        await reject(b.release_location())
    with patch.object(nav, "pose", return_value=dict(nav.pose(), map="other")):
        await reject(b.release_location())
    with patch.object(nav, "terminate", return_value=None):
        await reject(b.release_location())
        assert b.initialization_pending and not b.topology_pose()
    assert nav.calls == ["localize_auto"]
    print("PASS release refused under motion, pause, stale ctrl, missing ACK and map conflict")
    nav.terminate()
    nav.calls.clear()
    b.nav_cfg.localize_timeout = .5
    with patch.object(nav, "pose", return_value=None):
        try:
            await b.initialize_node("1号点")
        except SkillError as exc:
            assert "未确认" in str(exc) and "朝向" not in str(exc)
        else:
            raise AssertionError("no post-seed position fix")
    assert b.topology_pose() is None and nav.calls == ["localize_auto"]
    print("PASS conflict/stale/one channel/busy/no post-seed fix, no retries")
    for i in range(1,15):
        data["edges"][str(i+14)] = dict(v=[i%14+1,i])
    path.write_text(json.dumps(data))
    t = TopologyPlaces(path)
    assert t.patrol_route(reverse=True) == t.patrol_route()[::-1]
    print("PASS stationary seed, wrong point/yaw, missing feedback, directed cycle")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(test(Path(tmp)))
