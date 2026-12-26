"""body 技能服务：运行在 PC2 上，接收 brain 的工具调用并驱动机器狗。

    python3 -m body.server                   # 真机（eth0 连 PC1）
    python3 -m body.server --mock            # 假机器人，任何机器都能跑
    python3 -m body.server --check           # 只读自检：连运控、读状态/里程计/音量，不发任何运动指令

安全机制：
- 同一时刻只执行一个工具；stop/cancel 立即打断并 StopMove。
- 看门狗：执行中超过 WATCHDOG_TIMEOUT 秒没收到 brain 的任何消息（心跳），自动打断并 StopMove。
- 连接断开、新连接顶替旧连接，都会打断并 StopMove。
- go_to（SLAM 导航）期间驱动狗的是导航系统，StopMove 不一定管用：所有打断都会先发 1201 暂停导航
  （失败则 1901 终止），急停和 body 退出直接 1901。body 退出时关闭定位（指南要求用完必须关闭）。
"""
import argparse
import asyncio
import hmac
import logging
import math
import os
import signal
import time
from pathlib import Path

from common.protocol import DEFAULT_PORT, WATCHDOG_TIMEOUT, decode, encode
from common.tools import describe, sanitize

from .nav import MockNav, PcdSlamNav, Places, SlamNav, describe_nav, idle_controller, pose_from_xyyaw
from .robot import FSM_NAMES, MockRobot, RealRobot
from .skills import MotionConfig, NavConfig, Skills
from .topology import TopologyPlaces
from .display import layout

log = logging.getLogger("body")

ROOT = Path(__file__).resolve().parent.parent


class BodyServer:
    def __init__(self, robot, skills: Skills, token: str = ""):
        self.robot = robot
        self.skills = skills
        if isinstance(skills.places, TopologyPlaces):
            from .nav import quat_yaw, NavError
            self.node_yaws = {n: round(math.degrees(quat_yaw(skills.places.find(n)[1])))
                              for n in skills.places.names()}
            try:
                skills.places.patrol_route(reverse=True)
                self.reverse_ready = True
            except NavError:
                self.reverse_ready = False
        skills.control_enabled = (os.getenv("A2_PAUSE_TRIAL") == "1"
                                  and isinstance(skills.places, TopologyPlaces)
                                  and isinstance(skills.nav, (MockNav, PcdSlamNav)))
        self.replace_enabled = (skills.control_enabled and isinstance(skills.nav, MockNav)
                                and os.getenv("A2_REPLACE_SIM") == "1")
        if skills.control_enabled and isinstance(skills.nav, PcdSlamNav):
            self.replace_enabled = (os.getenv("A2_REPLACE_TRIAL") == "1"
                                    and skills.places.path.parent.name == "lab_empty0"
                                    and skills.places.map == "lab_empty"
                                    and skills.nav_cfg.mode == 0 and 0 < skills.nav_cfg.speed <= .3)
        self.responses = set()
        self.display_layout = layout(skills.places)
        if self.display_layout and len(encode(self.display_layout)) > 48000:
            log.warning("地图超过握手包上限，未发送地图，导航逻辑不变")
            self.display_layout = None
        self.token = token
        self.writer = None
        self.task = None
        self.current = None
        self.last_rx = time.monotonic()
        self._abort_lock = asyncio.Lock()
        self._aborted_task = None

    # ---------- 发送 ----------
    async def send(self, writer, msg):
        if writer is None or writer.is_closing():
            return
        try:
            writer.write(encode(msg))
            await writer.drain()
        except (ConnectionError, RuntimeError) as e:
            log.warning("发送失败: %s", e)

    def state(self):
        p = self.robot.pose()
        pose = None
        if p is not None:
            pose = {"x": round(p["x"], 3), "y": round(p["y"], 3), "yaw": round(p["yaw"], 3),
                    "mode": FSM_NAMES[p["mode"]] if 0 <= p["mode"] < len(FSM_NAMES) else p["mode"],
                    "age": round(p["age"], 2)}
        nav = describe_nav(self.skills.nav)
        if self.skills.places is not None and nav.get("enabled"):
            nav["places"] = self.skills.places.names()
            nav["busy"] = self.skills.nav_busy
            if self.skills.control_enabled:
                leg = self.skills.leg
                nav["replace"] = self.replace_enabled
                nav["control"] = leg.phase if leg else "idle"
                nav["destination"] = leg.name if leg else None
            if isinstance(self.skills.places, TopologyPlaces):
                nav["topology"] = self.skills.places.path.parent.name
                nav["node_yaws"] = self.node_yaws
                nav["reverse_ready"] = self.reverse_ready
                nav["configured_map"] = self.skills.places.map
                position = self.skills.topology_pose()
                nav["localized"] = position is not None
                if self.skills.control_enabled:
                    nav.update(status_probe=True, stop_unconfirmed=self.skills.nav_stop_unconfirmed,
                               last_control_failure=self.skills.last_control_failure,
                               held_unfinished=bool(self.skills.nav_dirty and not self.skills.nav_busy),
                               node=self.skills._node_match(position)[0] if position else None)
        return {"posture": self.skills.current_posture(), "busy": self.current, "pose": pose, "nav": nav}

    # ---------- 执行 ----------
    def busy(self):
        return self.task is not None and not self.task.done()

    async def abort(self, reason: str, hard: bool = False):
        """打断当前工具并停止运动。hard=True：导航直接 1901 终止（急停 / body 退出）。"""
        async with self._abort_lock:
            if self.skills.leg and self.skills.leg.phase != "running":
                hard = True
            if self.skills.nav_busy:
                log.warning("导航中被打断（%s），%s导航", reason, "终止" if hard else "暂停")
                await self.skills.nav_halt(hard=hard)
            elif hard and self.skills.nav_dirty:
                await self.skills.nav_halt(hard=True)
            if not self.busy():
                return
            task = self.task
            if task is not self._aborted_task:
                log.warning("打断 %s：%s", self.current, reason)
                self._aborted_task = task
                task.cancel()
            await asyncio.wait([task], timeout=3.0)
            try:
                await asyncio.to_thread(self.robot.stop_move)
            except Exception as e:
                log.error("StopMove 失败: %s", e)

    async def run_tool(self, writer, call_id, name, args):
        self.current = name
        log.info("执行 #%s %s", call_id, describe(name, args))
        t0 = time.monotonic()
        try:
            msg = await getattr(self.skills, name)(**args)
            log.info("完成 #%s %s（%.1fs）", call_id, msg, time.monotonic() - t0)
            await self.send(writer, {"type": "result", "id": call_id, "ok": True, "msg": msg})
        except asyncio.CancelledError:
            await self.send(writer, {"type": "result", "id": call_id, "ok": False, "msg": "被取消"})
        except Exception as e:
            log.error("失败 #%s %s: %s", call_id, name, e)
            await self.send(writer, {"type": "result", "id": call_id, "ok": False, "msg": str(e)})
        finally:
            self.current = None

    async def control_result(self, writer, call_id, future):
        ok, msg = await asyncio.shield(future)
        await self.send(writer, {"type": "result", "id": call_id, "ok": ok, "msg": msg})

    async def on_call(self, writer, msg):
        call_id, name = msg.get("id"), msg.get("tool")
        if name == "leg_control" and self.skills.control_enabled:
            args = msg.get("args") or {}
            action = args.get("action")
            leg = self.skills.leg
            if action == "release" and leg and leg.phase == "cancelled":
                await self.abort("操作者明确终止并关闭定位", hard=True)
                ok = not self.skills.nav_stop_unconfirmed
                await self.send(writer, {"type": "result", "id": call_id, "ok": ok,
                                         "msg": "已结束并关闭定位" if ok else "终止未确认，请接管"})
                return
            if (not leg or self.skills.nav_abort or action not in ("pause", "resume", "cancel", "replace")
                    or (action == "replace" and (not self.replace_enabled or self.current != "go_to"
                        or leg.phase != "paused" or args.get("place") not in self.skills.places.names()))
                    or (action == "resume" and args.get("patrol") and self.current != "patrol")):
                await self.send(writer, {"type": "result", "id": call_id, "ok": False,
                                         "msg": "当前没有匹配的可控任务"})
                return
            future = leg.submit(action, args.get("place"))
            response = asyncio.create_task(self.control_result(writer, call_id, future))
            self.responses.add(response)
            response.add_done_callback(self.responses.discard)
            return
        # Dedicated operations outside the language model's tool list.
        if name in ("initialize_node", "verify_node", "release_location", "reverse_patrol", "read_location"):
            args = msg.get("args", {})
            valid = (isinstance(self.skills.places, TopologyPlaces) and self.skills.control_enabled
                     and not self.busy() and isinstance(args, dict))
            if name in ("release_location", "read_location"):
                valid = valid and not args
            elif name in ("initialize_node", "verify_node"):
                valid = valid and ((name == "verify_node" and not args) or
                                   (set(args) == {"place"} and isinstance(args["place"], str)
                                    and args["place"] in self.node_yaws))
            else:
                valid = valid and not args and self.reverse_ready
                name, args = "patrol", {"reverse": True}
            if not valid:
                await self.send(writer, {"type":"result", "id":call_id, "ok":False,
                                         "msg":"状态、地图或操作参数不符，拒绝执行"})
                return
            self.task = asyncio.create_task(self.run_tool(writer, call_id, name, args))
            return
        try:
            args = sanitize(name, msg.get("args") or {})
        except ValueError as e:
            await self.send(writer, {"type": "result", "id": call_id, "ok": False, "msg": f"参数错误: {e}"})
            return
        if name == "stop":
            await self.abort("stop 指令")
            await self.run_tool(writer, call_id, name, args)
            return
        if self.busy():
            await self.send(writer, {"type": "result", "id": call_id, "ok": False,
                                     "msg": f"正在执行 {self.current}，请先 cancel"})
            return
        self.task = asyncio.create_task(self.run_tool(writer, call_id, name, args))

    # ---------- 连接 ----------
    async def handshake(self, reader, writer, peer) -> bool:
        """第一条消息必须是 hello；配置了口令（A2_TOKEN）就校验。失败则拒绝，不影响已有连接。"""
        try:
            msg = decode(await asyncio.wait_for(reader.readline(), 3.0))
        except (asyncio.TimeoutError, ValueError, ConnectionError):
            msg = {}
        if msg.get("type") != "hello":
            await self.send(writer, {"type": "denied", "msg": "需要先发 hello"})
        elif self.token and not hmac.compare_digest(str(msg.get("token", "")), self.token):
            await self.send(writer, {"type": "denied", "msg": "口令错误（检查 A2_TOKEN）"})
        else:
            greeting = {"type": "welcome"}
            if msg.get("display") == 1:
                greeting["layout"] = self.display_layout
                greeting["mock"] = isinstance(self.robot, MockRobot)
            await self.send(writer, greeting)
            return True
        log.warning("拒绝连接 %s", peer)
        writer.close()
        return False

    async def handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        if not await self.handshake(reader, writer, peer):
            return
        if self.writer is not None:
            log.warning("新连接 %s 顶替旧连接", peer)
            await self.abort("新连接接入")
            self.writer.close()
        self.writer = writer
        self.last_rx = time.monotonic()
        log.info("brain 已连接: %s", peer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                self.last_rx = time.monotonic()
                try:
                    msg = decode(line)
                except ValueError:
                    log.warning("无法解析: %r", line[:200])
                    continue
                t = msg.get("type")
                if t == "ping":
                    state = self.state()
                    reply = {"type": "pong", "state": state}
                    if msg.get("display") == 1:
                        view = {"layout_id": (self.display_layout or {}).get("id")}
                        if (state["pose"] or {}).get("age", 10) < .5:
                            view["speed"] = getattr(self.robot, "display_speed", None)
                        signals = getattr(self.skills.nav, "display", None)
                        if signals:
                            view.update(signals.snapshot(self.skills, state))
                        reply["display"] = view
                    await self.send(writer, reply)
                elif t == "call":
                    await self.on_call(writer, msg)
                elif t == "cancel":
                    await self.abort("brain 取消")
                    await self.send(writer, {"type": "ack", "of": "cancel"})
                elif t == "say":
                    # 自动播报：不占用工具执行位，不等结果（TtsMaker 本身立即返回）
                    text = str(msg.get("text", "")).strip()[:30]
                    if text:
                        asyncio.create_task(self._say(text))
                elif t == "damp":
                    await self.abort("急停", hard=True)
                    try:
                        await asyncio.to_thread(self.robot.damp)
                        self.skills.posture = "lying"
                    except Exception as e:
                        log.error("Damp 失败: %s", e)
                    await self.send(writer, {"type": "ack", "of": "damp"})
        except (ConnectionError, asyncio.IncompleteReadError) as e:
            log.warning("连接异常: %s", e)
        finally:
            if self.writer is writer:
                log.info("brain 断开: %s", peer)
                self.writer = None
                await self.abort("连接断开")
            writer.close()

    async def _say(self, text: str):
        try:
            await asyncio.to_thread(self.robot.speak, text)
        except Exception as e:
            log.warning("播报失败：%s", e)

    async def watchdog(self):
        while True:
            await asyncio.sleep(0.1)
            if self.busy() and time.monotonic() - self.last_rx > WATCHDOG_TIMEOUT:
                await self.abort(f"{WATCHDOG_TIMEOUT}s 没收到心跳")


def self_check(robot: RealRobot, nav=None, places=None):
    """只读自检，不发任何运动指令。"""
    print("GetState:", robot.get_state())
    for _ in range(20):
        p = robot.pose()
        if p:
            break
        time.sleep(0.1)
    print("rt/sportmodestate:", p)
    try:
        print("音量:", robot._audio.GetVolume())
    except Exception as e:
        print("音量读取失败:", e)
    if nav is not None:
        try:
            print("导航定位已开启:", nav.is_localized())
        except Exception as e:
            print("导航接口不可用:", e)
        if places is not None:
            print(f"地点表 {places.path}: 地图「{places.map or '未设置'}」，地点 {places.names() or '无'}")


MOCK_PLACES = {"map": "mock", "places": {
    "起点": pose_from_xyyaw(0.0, 0.0, 0.0),
    "门口": pose_from_xyyaw(3.0, 0.0, 0.0),
    "桌子": pose_from_xyyaw(1.5, 1.5, math.pi / 2),
}}


def build_nav(args):
    """返回 (nav, places)。--no-nav 时都是 None。"""
    if args.no_nav:
        return None, None
    if args.topology:
        places = TopologyPlaces(args.topology)
        if args.mock:
            return MockNav(speedup=args.mock_nav_speedup), places
        places.verify_pcd(args.pcd)
        return PcdSlamNav(args.nav_host, args.pcd, places.map), places
    places_path = Path(args.places or (ROOT / "data" / ("places_mock.json" if args.mock else "places.json")))
    places = Places(places_path)
    if args.mock:
        if not places_path.exists():
            places.save(MOCK_PLACES)
            log.info("mock 地点表已生成: %s", places_path)
        return MockNav(speedup=args.mock_nav_speedup), places
    return SlamNav(args.nav_host), places


async def amain(args):
    robot = MockRobot() if args.mock else RealRobot(args.iface)
    nav, places = build_nav(args)
    if args.check:
        self_check(robot, nav, places)
        return
    cfg = MotionConfig()
    mode = args.nav_mode if args.nav_mode is not None else (0 if args.topology else 1)
    nav_cfg = NavConfig(speed=args.nav_speed, mode=mode)
    if args.patrol_edge_limit is not None:
        route = places.patrol_route()
        nav_cfg.patrol_edge_limits = dict.fromkeys(zip(route, route[1:]), args.patrol_edge_limit)
    if args.max_speed:
        cfg.walk_speed = min(cfg.walk_speed, args.max_speed)
        cfg.run_speed = min(cfg.run_speed, args.max_speed)
        nav_cfg.speed = min(nav_cfg.speed, args.max_speed)
    if args.topology:
        nav_cfg.speed = min(nav_cfg.speed, 0.3)
    if args.mock:
        cfg.stand_wait = 1.0
    token = os.environ.get("A2_TOKEN", "")
    skills = Skills(robot, cfg, nav=nav, places=places, nav_cfg=nav_cfg)
    srv = BodyServer(robot, skills, token=token)
    if nav is not None:
        await nav.start()
        log.info("导航已启用（%s）：速度 %.2f，%s，地点表 %s（地图「%s」，地点 %s）",
                 "MOCK" if args.mock else args.nav_host, nav_cfg.speed,
                 "停障" if nav_cfg.mode == 1 else "绕障", places.path, places.map or "未设置",
                 "、".join(places.names()) or "无")
    server = await asyncio.start_server(srv.handle, args.host, args.port)
    log.info("body 服务已启动 %s:%s（%s，%s）", args.host, args.port,
             "MOCK" if args.mock else f"真机 {args.iface}", "口令已启用" if token else "未设口令")
    if not token and args.host in ("0.0.0.0", "::"):
        log.warning("监听所有网卡且未设口令：同网段任何人都能连上来控制狗，建议设置 A2_TOKEN")
    asyncio.create_task(srv.watchdog())
    # SIGTERM（kill / systemd stop）默认会直接退出、不走清理，这里改成取消主任务，走到下面的 finally
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        async with server:
            await server.serve_forever()
    finally:
        # Ctrl-C / SIGTERM：退出前先停车；导航直接终止
        if srv.busy() or skills.nav_busy:
            await srv.abort("body 退出", hard=True)
        if nav is not None:
            if skills.nav_used or skills.nav_dirty:
                # 指南：用完必须关闭定位
                try:
                    idle = (isinstance(nav, PcdSlamNav) and not skills.nav_dirty
                            and not skills.leg and not skills.nav_stop_unconfirmed
                            and not skills.nav_busy and idle_controller(nav.ctrl()))
                    await asyncio.to_thread(nav.terminate_idle if idle else nav.terminate)
                    log.info("已关闭导航定位（1901）")
                except Exception as e:
                    log.error("关闭导航定位失败：%s", e)
            await nav.close()
        robot.close()


def main():
    ap = argparse.ArgumentParser(description="A2 body 技能服务")
    ap.add_argument("--host", default=os.environ.get("A2_BODY_BIND", "0.0.0.0"),
                    help="监听地址，默认所有网卡（可只绑某个网口，如 192.168.124.162）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--iface", default="eth0", help="连 PC1 的网卡（123 网段）")
    ap.add_argument("--mock", action="store_true", help="不连真机，用假机器人（导航也用假的）")
    ap.add_argument("--check", action="store_true", help="只读自检后退出")
    ap.add_argument("--max-speed", type=float, default=None, help="线速度上限覆盖（m/s），同时限制导航速度")
    nav = ap.add_argument_group("SLAM 导航（go_to）")
    nav.add_argument("--no-nav", action="store_true", help="不启用导航，go_to 会直接报错")
    nav.add_argument("--nav-host", default="127.0.0.1", help="导航服务地址（body 跑在 PC2 上就是本机）")
    nav.add_argument("--places", default=None,
                     help="地点表路径，默认 data/places.json（mock 时 data/places_mock.json）")
    nav.add_argument("--topology", help="单层拓扑 data.json，提供编号去点和固定巡航")
    nav.add_argument("--pcd", help="单层拓扑关联的原始 PCD 路径")
    nav.add_argument("--nav-speed", type=float, default=0.3, help="导航最大速度 m/s（默认 0.3）")
    nav.add_argument("--nav-mode", type=int, choices=[0, 1],
                     help="单点导航 0 绕障 / 1 停障（单层拓扑默认 0），lab_empty0 巡回沿用该模式")
    nav.add_argument("--patrol-edge-limit", type=float,
                     help="固定巡回允许偏离每条拓扑边的距离（米，默认 0.55）")
    nav.add_argument("--mock-nav-speedup", type=float, default=1.0, help="mock 导航的时间加速倍数")
    args = ap.parse_args()
    if args.topology and (args.no_nav or args.places):
        ap.error("--topology 不能和 --no-nav 或 --places 一起使用")
    if (args.topology and not args.mock and not args.pcd) or (args.pcd and not args.topology):
        ap.error("真机的 --topology 需要同时指定 --pcd")
    if args.topology and (not math.isfinite(args.nav_speed) or args.nav_speed <= 0):
        ap.error("单层拓扑的导航速度必须为正数")
    if args.patrol_edge_limit is not None and (
        not args.topology or not math.isfinite(args.patrol_edge_limit) or args.patrol_edge_limit <= 0
    ):
        ap.error("--patrol-edge-limit 需要单层拓扑和有效的正距离")
    if args.max_speed is not None and (not math.isfinite(args.max_speed) or args.max_speed <= 0):
        ap.error("--max-speed 必须为有效的正速度")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    try:
        asyncio.run(amain(args))
    except (KeyboardInterrupt, asyncio.CancelledError):  # Ctrl-C / SIGTERM，已在 amain 里停车
        log.info("body 已退出")


if __name__ == "__main__":
    main()
