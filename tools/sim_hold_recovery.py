"""Regression for A2-010. Synthetic topology, no SDK, cloud, microphone or real controller."""
import asyncio
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from body.nav import MockNav, NavError
from body.robot import MockRobot
from body.skills import Skills, SkillError
from body.topology import TopologyPlaces
from brain.device_status import status_answer, status_question


class StageNav(MockNav):
    phase = "FOLLOWING"
    arrived = False
    error = False

    def ctrl(self):
        ctrl = super().ctrl()
        if not ctrl["is_arrived"]:
            ctrl["stateMachine"]["state"] = self.phase
            ctrl.update(is_arrived=self.arrived, feedback_error=self.error)
        return ctrl


async def rejected(coro):
    try:
        await coro
    except SkillError as exc:
        return str(exc)
    raise AssertionError("unsafe acceptance")


async def run(root):
    path = root / "lab_empty0" / "data.json"
    path.parent.mkdir()
    path.write_text(json.dumps(dict(version=1, pcds=["lab_empty"],
        vertices={str(i): dict(pcd="lab_empty", pos=[(i-1)*2,0,0], rpy=[0,0,0])
                  for i in range(1,15)},
        edges={str(i): dict(v=[i,i%14+1]) for i in range(1,15)})))
    places = TopologyPlaces(path)
    robot, nav = MockRobot(), StageNav(localize_delay=0)
    robot.stand_up()
    nav.localize_at(places.map, places.find("1号点")[1])
    s = Skills(robot, nav=nav, places=places)
    s.control_enabled = True

    async def start():
        task = asyncio.create_task(s.patrol())
        while not s.leg and not task.done():
            await asyncio.sleep(.01)
        if task.done():
            await task
            raise AssertionError("failed to start")
        return task

    async def request(action):
        return await asyncio.wait_for(s.leg.submit(action, None), 3)

    try:
        task = await start()
        for stage in ("FOLLOWING", "ROTATION", "ADJUSTMENT"):
            nav.phase = stage
            assert (await request("pause"))[0]
            assert s.leg.phase == "paused" and nav.is_localized()
            before = nav.calls[:]
            assert (await request("pause"))[0] and nav.calls == before
            await asyncio.sleep(.22)
            assert s.leg.phase == "paused" and nav.calls == before
            assert (await request("resume"))[0] and nav.calls[-1] == "resume"
        assert nav.calls.count("goto") == 1 and "terminate" not in nav.calls
        print("PASS same leg: follow, turn, adjustment, duplicate stop, explicit resume")
        nav.phase = "UNKNOWN"
        ok, reason = await request("pause")
        assert not ok and "暂停未确认" in reason and "恢复" not in reason and "定位已关闭" in reason
        assert "暂停未确认" in await rejected(task)
        await s.stop()
        assert s.nav_abort and not s.nav_busy and not s.nav_dirty and not s.leg
        assert not s.nav_stop_unconfirmed and nav.calls[-2:] == ["pause","terminate"]
        assert await s.read_location() == "off" and s.nav_abort
        print("PASS unsupported controller state stops, named failure, read-only status")
        before = nav.calls[:]
        for ctrl in [None, dict(nav.ctrl(), age=2), dict(nav.ctrl(), feedback_error=True),
                     dict(nav.ctrl(), stateMachine=dict(nav.ctrl()["stateMachine"], vx=.20))]:
            with patch.object(nav, "ctrl", return_value=ctrl):
                await rejected(s.initialize_node("1号点"))
        for flag in ("nav_busy", "nav_dirty", "nav_stop_unconfirmed", "leg"):
            with patch.object(s, flag, True):
                await rejected(s.initialize_node("1号点"))
        with patch.object(s, "_abort_ack", None):
            await rejected(s.initialize_node("1号点"))
        with patch.object(nav, "is_localized", return_value=True):
            await rejected(s.initialize_node("1号点"))
        with patch.object(nav, "is_localized", side_effect=NavError("no feedback")):
            assert await s.read_location() == "unknown"
            await rejected(s.verify_node())
        with patch.object(robot, "pose", return_value=None):
            await rejected(s.initialize_node("1号点"))
        assert nav.calls == before and s.nav_abort
        assert await s.verify_node() == {"localized":False} and not s.nav_abort
        assert "成功" in await s.initialize_node("1号点")
        assert nav.calls[len(before):] == ["localize_auto"]
        assert await s.read_location() == "on" and not s.last_control_failure
        print("PASS recovery gated by ACK, idle, odom, 1936, no extra initialize")
        for condition in ("arrived", "error", "bad_resume", "bad_terminate"):
            nav.phase = "ADJUSTMENT"
            task = await start()
            if condition == "bad_resume":
                assert (await request("pause"))[0]
                with patch.object(nav, "resume", side_effect=NavError("bad ack")):
                    ok, reason = await request("resume")
                    assert not ok and "恢复未确认" in reason and "暂停或恢复" not in reason
            elif condition == "bad_terminate":
                nav.phase = "FINISHED"
                with patch.object(nav, "terminate", side_effect=NavError("no ack")):
                    ok, reason = await request("pause")
                    assert not ok and "终止未确认" in reason and "定位已关闭" not in reason
            else:
                with patch.object(nav, condition, True):
                    assert not (await request("pause"))[0]
            await rejected(task)
            if condition == "bad_terminate":
                await rejected(s.initialize_node("1号点"))
                assert s.nav_stop_unconfirmed and s.nav_abort and await s.read_location() == "unknown"
            else:
                assert s.nav_abort and not nav.is_localized()
                assert "成功" in await s.initialize_node("1号点") and not s.nav_abort
        print("PASS arrived, error, recovery without prior query, resume failure, unconfirmed hard stop")
    finally:
        robot.close()
        await nav.close()


async def questions():
    for text in ("你现在是什么状态？", "你现在什么状态", "汇报一下当前状态",
                 "你现在定位还开启着吗？", "你现在在哪里", "你现在还有定位吗", "你还能继续巡航吗？", "定位状态"):
        assert status_question(text), text
    for text in ("继续", "暂停", "取消任务", "你在一号点请开启定位",
                 "解除定位", "你现在什么状态然后去二号点", "不要动", "开始巡航"):
        assert not status_question(text), text
    ex = SimpleNamespace(control_pending=None, running=False)
    nav = dict(localized=False, control="idle", status_probe=True, last_control_failure="暂停")
    body = SimpleNamespace(connected=True, pong_at=time.monotonic(), state=dict(nav=nav, posture="standing"),
                           call=AsyncMock(return_value=(True,"off")))
    msg = await status_answer(body, ex, idle=True)
    assert "原任务已终止" in msg and "定位未开启" in msg and "重新定位" in msg
    body.call.assert_awaited_once_with("read_location", {})
    nav.update(localized=True, pose={"age":.1}, localization_map="x", configured_map="x",
               node="1号点", last_control_failure=None)
    body.call.return_value = (True, "on")
    assert "1号点附近" in await status_answer(body, ex, idle=True)
    body.call.reset_mock()
    nav.update(destination="7号点", busy=True)
    for phase, result in [("running","正在导航"), ("paused","可说继续"), ("cancelled","不能续走")]:
        nav["control"] = phase
        assert result in await status_answer(body, ex, idle=False)
    nav.update(control="paused", pose={"age":5})
    msg = await status_answer(body, ex, idle=False)
    assert "未确认" in msg and "可说继续" not in msg
    nav.update(pose={"age":0}, configured_map="mismatch")
    assert "未确认" in await status_answer(body, ex, idle=False)
    body.pong_at -= 5
    assert "心跳异常" in await status_answer(body, ex, idle=True)
    body.call.assert_not_awaited()
    print("PASS local status intents, terminal reason, no motion RPC, stale/mismatched state")


if __name__ == "__main__":
    asyncio.run(questions())
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(asyncio.wait_for(run(Path(folder)), 32))
