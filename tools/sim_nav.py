"""go_to 安全回归测试：同一进程里起 body（MockRobot + MockNav）和 brain 的 BodyClient，不动真狗、不调大模型。

    python tools/sim_nav.py

逐项检查：正常到达、地点匹配、各种打断（cancel / stop / 看门狗 / 断线 / 急停）时导航是否被暂停或终止、
障碍超时、遥控器接管、距离上限、打断后再做 SDK 运动前是否释放导航、释放后能否重新定位再导航。
"""
import argparse
import asyncio
import logging
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from body.nav import (API_IS_LOCALIZED, API_PAUSE, API_TERMINATE, MockNav, PcdSlamNav, Places,  # noqa: E402
                      SlamNav, planar_dist, pose_from_xyyaw)
from body.robot import MockRobot  # noqa: E402
from body.server import BodyServer  # noqa: E402
from body.skills import MotionConfig, NavConfig, Skills  # noqa: E402
from body.topology import TopologyPlaces  # noqa: E402
from brain.body_client import BodyClient  # noqa: E402
from common.waypoints import numbered_destination, patrol_requested, patrol_stop_requested  # noqa: E402

PLACES = {"map": "mock", "places": {
    "起点": pose_from_xyyaw(0.0, 0.0, 0.0),
    "门口": pose_from_xyyaw(3.0, 0.0, 0.0),
    "桌子": pose_from_xyyaw(1.5, 1.5, math.pi / 2),
    "远处": pose_from_xyyaw(20.0, 0.0, 0.0),
}}

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(f"  {'✓' if cond else '✗'} {name}{('  ' + detail) if detail and not cond else ''}", flush=True)


class Ctx:
    async def start(self, topology=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.robot = MockRobot()
        self.nav = MockNav(speedup=60.0 if topology else 6.0, localize_delay=0.2)
        self.places = topology or Places(Path(self.tmp.name) / "places.json")
        if topology is None:
            self.places.save(PLACES)
        self.skills = Skills(self.robot, MotionConfig(stand_wait=0.2), nav=self.nav, places=self.places,
                             nav_cfg=NavConfig(mode=0 if topology else 1, obstacle_timeout=1.5, time_slack=5.0))
        self.srv = BodyServer(self.robot, self.skills)
        self.server = await asyncio.start_server(self.srv.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.wd = asyncio.create_task(self.srv.watchdog())
        await self.connect()
        return self

    async def connect(self):
        self.client = BodyClient("127.0.0.1", self.port)
        await self.client.connect()
        await asyncio.sleep(0.4)

    def calls_since(self, n):
        return self.nav.calls[n:]

    async def go_bg(self, place):
        """后台发起 go_to，等它真正开始走（导航已下发）再返回。"""
        n = len(self.nav.calls)
        task = asyncio.create_task(self.client.call("go_to", {"place": place}))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if "goto" in self.nav.calls[n:]:
                break
        await asyncio.sleep(0.3)
        return task, n

    async def stop(self):
        self.wd.cancel()
        await self.client.close()
        self.server.close()
        await self.nav.close()
        self.robot.close()
        self.tmp.cleanup()


async def test_topology(path):
    from brain.main import WAKE_WORDS_DEFAULT, match_wake

    places = TopologyPlaces(path)
    names = places.names()
    spoken = "一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五".split()
    check("语音和拓扑点号 1–15 一一对应", names == [f"{i}号点" for i in range(1, 16)] and all(
        numbered_destination(f"阿波罗，去{cn}号点") == name for cn, name in zip(spoken, names)))
    check("旧名字与点号均不唤醒", all(
        match_wake(text, WAKE_WORDS_DEFAULT) == (None, "")
        for text in ("三号", "三号，去五号点", "去三号点", "3号，去3号点")))
    check("阿波罗唤醒并保留点号", all(
        match_wake("阿波罗，" + cmd, WAKE_WORDS_DEFAULT) == ("阿波罗", cmd)
        for cmd in ("去三号点", "去3号点")))
    check("拒绝无效点号和非指令", places.find("16号点") == (None, None)
          and numbered_destination("不要去三号点") is None)
    check("只响应明确的一圈巡航和停车指令", patrol_requested("阿波罗，开始巡航")
          and patrol_requested("巡航一圈") and not patrol_requested("不要巡航")
          and not patrol_requested("巡航两圈") and patrol_stop_requested("阿波罗，取消巡航"))

    route = places.patrol_route()
    check("实际拓扑按 1→2→…→15→1 闭合", route == (*names, names[0]))
    origin = places.find(names[0])[1]
    off_node = pose_from_xyyaw(4.4, -1.8, 0.0)
    check("选定的起始位姿远离全部标记点", all(
        planar_dist(off_node, places.find(n)[1]) > places.node_radii[n] for n in names))
    c = await Ctx().start(places)
    issued = []
    native_goto = c.nav.goto

    def capture_goto(pose, mode, speed):
        issued.append((pose, mode))
        native_goto(pose, mode, speed)

    async def place_mock(pose):
        c.nav.localize_at(places.map, pose)
        await asyncio.sleep(0.25)

    c.nav.goto = capture_goto
    try:
        await c.client.call("stand_up", {})
        ok, msg = await c.client.call("go_to", {"place": "15号点"})
        check("未定位时拒绝去点", not ok and not issued and "定位" in msg, msg)
        ok, msg = await c.client.call("patrol", {})
        check("未定位时拒绝巡航", not ok and not issued and "定位" in msg, msg)
        await place_mock(origin)
        ok, msg = await c.client.call("go_to", {"place": names[0]})
        check("当前节点收到同点指令时原地应答", ok and not issued and "已经在" in msg, msg)

        failed = []
        for node in names:
            issued.clear()
            await place_mock(off_node)
            ok, msg = await c.client.call("go_to", {"place": node})
            if not ok or issued != [(places.find(node)[1], 0)]:
                failed.append(f"{node} {msg}")
        check("从非节点出发，15 个目标全部直交 SLAM 绕障模式", not failed, str(failed))

        closing = (names[-1], names[0])
        places.edges.remove(closing)
        places.edges.add(closing[::-1])
        issued.clear()
        ok, msg = await c.client.call("patrol", {})
        check("收口连边反向时，巡航拒绝起步", not ok and not issued and "缺少连边" in msg, msg)
        places.edges.remove(closing[::-1])
        places.edges.add(closing)

        patrol_legs = [(places.find(node)[1], 1) for node in route[1:]]
        await place_mock(origin)
        ok, msg = await c.client.call("patrol", {})
        check("在1号点开始，停障模式按顺序走15段后返回1号点",
              ok and issued == patrol_legs and "回到1号点" in msg, msg)

        issued.clear()
        await place_mock(off_node)
        ok, msg = await c.client.call("patrol", {})
        check("非节点起步，先绕障去1号点再按固定顺序走一圈",
              ok and issued == [(origin, 0), *patrol_legs], msg)

        issued.clear()
        await place_mock(origin)
        c.nav.drop_results = True
        task = asyncio.create_task(c.client.call("patrol", {}))
        await asyncio.sleep(1.0)
        check("缺少到达回执时不启动下一段", len(issued) == 1 and not task.done())
        await c.client.cancel()
        ok, msg = await task
        check("取消后仍只下发第一段", not ok and len(issued) == 1 and c.nav._paused, msg)

        issued.clear()
        c.nav.drop_results = False
        c.nav.block(True)
        await place_mock(origin)
        ok, msg = await c.client.call("patrol", {})
        check("巡航遇障时中止并报告被挡路段", not ok and len(issued) == 1
              and "1号点到2号点" in msg and "被挡住" in msg, msg)
    finally:
        await c.stop()

    native = PcdSlamNav.__new__(PcdSlamNav)
    SlamNav.__init__(native)
    calls = []

    def fake_call(api, data=None, timeout=None):
        calls.append(api)
        if api in (API_PAUSE, API_TERMINATE):
            state = "FOLLOWING" if api == API_PAUSE else "FINISHED"
            native._on_info({"type": "ctrl_info", "data": {"stateMachine": {"state": state, "isPause": False}}})
        return {"succeed": True, "data": {"isRelocation": False}}

    native.call = fake_call
    skills = Skills(c.robot, nav=native, places=places)
    await skills.nav_halt()
    check("1201 回执成功但仍 FOLLOWING 时，自动 1901 并确认终止",
          calls == [API_PAUSE, API_TERMINATE, API_IS_LOCALIZED] and not skills.nav_stop_unconfirmed,
          str(calls))


async def main(topology=None):
    c = await Ctx().start()

    async def call(tool, args):          # 每次取当前 client（⑪ 断线后会换成新连接）
        return await c.client.call(tool, args)

    print("① 正常导航")
    ok, msg = await call("go_to", {"place": "门口"})
    check("去门口：到达", ok and "到达" in msg, msg)
    check("先自动定位再导航", c.nav.calls[:2] == ["localize_auto", "goto"], str(c.nav.calls))
    check("到达后没有遗留导航任务", not c.skills.nav_dirty)
    check("pong 状态带地点表", "门口" in (c.client.state.get("nav") or {}).get("places", []), str(c.client.state))
    ok, msg = await call("go_to", {"place": "门口"})
    check("已经在门口：不再导航", ok and "已经在" in msg, msg)
    ok, msg = await call("go_to", {"place": "大门口"})
    check("「大门口」模糊匹配到门口", ok and "门口" in msg, msg)
    ok, msg = await call("go_to", {"place": "厨房"})
    check("未标记地点：报错并列出可去地点", not ok and "没有标记过" in msg and "起点" in msg, msg)
    ok, msg = await call("go_to", {"place": "远处"})
    check("超过 10m：拒绝", not ok and "上限" in msg, msg)

    print("② brain 取消（说「停」时 brain 先 cancel）")
    task, n = await c.go_bg("起点")
    await c.client.cancel()
    ok, msg = await task
    check("go_to 返回被取消", not ok and msg == "被取消", msg)
    check("导航被暂停（1201）", "pause" in c.calls_since(n), str(c.calls_since(n)))
    check("没有终止定位", "terminate" not in c.calls_since(n))
    check("标记为有暂停中的导航", c.skills.nav_dirty)

    print("③ 之后做 SDK 运动：先释放导航")
    n = len(c.nav.calls)
    ok, msg = await call("turn", {"direction": "left", "angle_deg": 30})
    check("turn 执行成功", ok, msg)
    check("turn 前先 1901 释放", c.calls_since(n)[:1] == ["terminate"], str(c.calls_since(n)))
    check("释放后定位已关闭", c.nav.pose() is None)

    print("④ 释放后再 go_to：自动重新定位")
    n = len(c.nav.calls)
    ok, msg = await call("go_to", {"place": "桌子"})
    check("重新定位并到达桌子", ok and c.calls_since(n)[:2] == ["localize_auto", "goto"], f"{msg} {c.calls_since(n)}")

    print("⑤ stop 工具打断导航")
    task, n = await c.go_bg("起点")
    ok2, msg2 = await call("stop", {})
    ok, msg = await task
    check("stop 成功、go_to 被取消", ok2 and not ok and msg == "被取消", f"{msg2} / {msg}")
    check("导航被暂停", "pause" in c.calls_since(n), str(c.calls_since(n)))

    print("⑥ 暂停中直接发新 go_to：顶替旧任务，不丢定位")
    n = len(c.nav.calls)
    ok, msg = await call("go_to", {"place": "门口"})
    check("新 go_to 到达，且没有重新定位", ok and "localize_auto" not in c.calls_since(n), f"{msg} {c.calls_since(n)}")

    print("⑦ 看门狗：brain 心跳停了")
    task, n = await c.go_bg("起点")
    c.client._tasks[1].cancel()              # 停掉心跳，模拟网络卡死
    ok, msg = await asyncio.wait_for(task, 5)
    check("看门狗打断 go_to", not ok and msg == "被取消", msg)
    check("导航被暂停", "pause" in c.calls_since(n), str(c.calls_since(n)))
    c.client._tasks[1] = asyncio.create_task(c.client._heartbeat())
    await asyncio.sleep(0.4)

    print("⑧ 障碍：停障模式下一直被挡")
    c.nav.block(True)
    n = len(c.nav.calls)
    ok, msg = await call("go_to", {"place": "门口"})
    c.nav.block(False)
    check("超时放弃并说明被挡住", not ok and "挡住" in msg, msg)
    check("导航被暂停", "pause" in c.calls_since(n), str(c.calls_since(n)))

    print("⑨ 遥控器接管（task_result errorCode=14）")
    task, n = await c.go_bg("起点")
    c.nav.fail(14)
    ok, msg = await task
    check("go_to 失败并说明原因", not ok and "遥控器" in msg, msg)
    check("导航被暂停", "pause" in c.calls_since(n), str(c.calls_since(n)))

    print("⑩ 急停 damp：直接终止导航")
    task, n = await c.go_bg("门口")
    await c.client.damp()
    ok, msg = await task
    check("go_to 被取消", not ok, msg)
    check("导航被终止（1901）", "terminate" in c.calls_since(n), str(c.calls_since(n)))

    print("⑪ brain 断线")
    ok, msg = await call("stand_up", {})
    task, n = await c.go_bg("起点")
    await c.client.close()
    await asyncio.sleep(1.0)
    check("断线后导航被暂停", "pause" in c.calls_since(n), str(c.calls_since(n)))
    check("body 不再执行任何工具", not c.srv.busy() and not c.skills.nav_busy)
    await c.connect()

    print("⑫ 1106 还在路上时被取消：等请求落地后再暂停")
    ok, msg = await call("stand_up", {})
    ok, msg = await call("go_to", {"place": "起点"})     # 先回到起点，保证下面有路可走
    c.nav.goto_delay = 0.6
    n = len(c.nav.calls)
    task = asyncio.create_task(call("go_to", {"place": "门口"}))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if "goto" in c.calls_since(n):
            break
    await asyncio.sleep(0.1)                  # 此时 1106 还要 0.5s 才"送达"
    await c.client.cancel()
    ok, msg = await task
    await asyncio.sleep(0.8)
    c.nav.goto_delay = 0.0
    after = c.calls_since(n)
    x0 = c.nav.pose()["x"]
    await asyncio.sleep(1.0)
    check("go_to 被取消", not ok and msg == "被取消", msg)
    check("1106 落地后又暂停了一次", after.count("pause") >= 2 and after.index("goto") < len(after) - 1, str(after))
    check("狗没有在取消后走起来", c.nav._paused and abs(c.nav.pose()["x"] - x0) < 0.01,
          f"paused={c.nav._paused} x {x0:.2f}->{c.nav.pose()['x']:.2f}")

    print("⑬ 1106 被服务端明确拒绝：报错，但不终止定位")
    ok, msg = await call("go_to", {"place": "门口"})       # 先走完一个，清掉暂停中的任务
    c.nav.reject_next = True
    n = len(c.nav.calls)
    ok, msg = await call("go_to", {"place": "起点"})
    check("返回被拒绝的原因", not ok and "拒绝" in msg, msg)
    check("没有暂停/终止（没有任务可停）", not ({"pause", "terminate"} & set(c.calls_since(n))), str(c.calls_since(n)))
    check("定位仍在", c.nav.pose() is not None and not c.skills.nav_dirty)

    print("⑭ 没收到 task_result：按 ctrl_info 持续 3 秒判定到达")
    c.nav.drop_results = True
    t = asyncio.get_running_loop().time()
    ok, msg = await call("go_to", {"place": "起点"})
    c.nav.drop_results = False
    dt = asyncio.get_running_loop().time() - t
    check("仍然判定到达", ok and "到达" in msg, msg)
    check("至少等了 3 秒才判定", dt >= 3.0, f"{dt:.1f}s")

    print("⑮ 地点表边界")
    check("空地点名不匹配任何地点", c.places.find("") == (None, None) and c.places.find("  ") == (None, None))
    c.places.path.write_text("{坏掉的 json", encoding="utf-8")
    check("地点表坏了：沿用上次内容", "门口" in c.places.names())
    c.places.save(PLACES)

    await c.stop()
    if topology:
        await test_topology(topology)
    bad = [r for r in results if not r[1]]
    print(f"\n{'全部通过' if not bad else '有失败'}：{len(results) - len(bad)}/{len(results)}")
    return 1 if bad else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--topology", help="附加验证 new_0 的 15 节点路线及语音点号")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    sys.exit(asyncio.run(main(args.topology)))
