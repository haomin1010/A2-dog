"""技能层：每个工具一个 async 方法，名字和 common/tools.py 里的 TOOL_SPECS 对应。

约定：
- 返回一句给人看的结果描述；失败抛异常（RobotError / SkillError）。
- 可以被 asyncio 取消（task.cancel()）；运动类技能在 finally 里一定会 StopMove。
- 位移/转角优先用 rt/sportmodestate 里程计闭环；收不到里程计时退化为按时间估算。
"""
import asyncio
import logging
import math
import time
from dataclasses import dataclass, field

from .nav import NavError, NavRejected, Places, err_text, idle_controller, planar_dist, quat_yaw
from .leg_control import LegControl
from .robot import LYING_MODES, RobotBase
from .topology import TopologyPlaces, distance_to_edge

log = logging.getLogger("skills")


CONTROL_LABEL = {"pause": "暂停", "resume": "恢复", "replace": "换点", "cancel": "取消"}


class SkillError(RuntimeError):
    pass


@dataclass
class NavConfig:
    speed: float = 0.3            # 单段的最大速度（m/s）
    mode: int = 1                 # 1 停障（遇障停下）/ 0 绕障
    max_dist: float = 10.0        # 指南建议单次位姿导航 ≤10m
    arrive_tol: float = 0.35      # 离目标多近算到达（米）
    pose_max_age: float = 1.5     # 定位位姿超过这么久没更新 = 定位丢失
    localize_timeout: float = 30.0
    obstacle_timeout: float = 20.0  # 停障模式下连续被挡这么久 → 放弃
    time_slack: float = 20.0      # 超时 = 距离 / 速度 × 2.5 + time_slack
    # go_to 没走完（被停/取消/失败）后，导航任务处于"暂停"状态。真机上暂停的导航会不会和 SDK Move 抢控制
    # 还没测（runbook T4 5.5）。为保险，下一次 move/turn 前先 1901 释放导航（代价：下次 go_to 要重新定位）。
    release_before_motion: bool = True
    patrol_edge_limits: dict[tuple[str, str], float] = field(default_factory=dict)


@dataclass
class MotionConfig:
    # 速度上限（m/s, rad/s）。保守起步，实测后再调大。
    walk_speed: float = 0.4
    run_speed: float = 0.8
    lateral_speed: float = 0.25   # 横移
    backward_speed: float = 0.3   # 后退
    turn_speed: float = 0.6       # 转向角速度 rad/s
    control_dt: float = 0.1       # Move 下发周期（秒）
    stand_wait: float = 3.0       # 站起/趴下动作的等待时间（秒），待实测校准
    odom_max_age: float = 0.5     # 里程计超过这个秒数没更新就视为不可用


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


class Skills:
    def __init__(self, robot: RobotBase, cfg: MotionConfig = None,
                 nav=None, places: Places = None, nav_cfg: NavConfig = None):
        self.robot = robot
        self.cfg = cfg or MotionConfig()
        self.posture = "unknown"  # standing / lying / unknown；有里程计 mode 时以 mode 为准
        self.nav = nav            # SlamNav / MockNav / None（未启用导航）
        self.places = places
        self.nav_cfg = nav_cfg or NavConfig()
        self.nav_busy = False     # go_to 正在让 SLAM 驱动狗
        self.nav_abort = False    # 停止期间，禁止启动后续路段
        self.nav_dirty = False    # 有一个没走完的导航任务（暂停中），下次 SDK 运动前要释放
        self.nav_stop_unconfirmed = False
        self.initialization_pending = False
        self.nav_used = False     # 本次运行开启过定位（body 退出时要关闭定位）
        self.control_enabled = False
        self.leg = None
        self._nav_stop_lock = asyncio.Lock()
        self._abort_ack = None   # Unique proof of successful hard termination, never a soft pause.
        self.last_control_failure = None

    async def _io(self, fn, *a):
        return await asyncio.to_thread(fn, *a)

    # ---------------- 导航的停止 / 释放 ----------------
    async def nav_halt(self, hard: bool = False):
        """让 SLAM 停止驱动狗。hard=False：1201 暂停（保留定位）；hard=True 或暂停失败：1901 终止。"""
        if self.nav is None:
            return
        self.nav_abort = True
        async with self._nav_stop_lock:
            self._abort_ack = None
            if not hard:
                try:
                    await self._io(self.nav.pause)
                    self.nav_dirty = True
                    self.nav_stop_unconfirmed = False
                    log.warning("已暂停导航（1201）")
                    return
                except Exception as e:
                    log.error("暂停导航失败，改为终止：%s", e)
            try:
                await self._io(self.nav.terminate)
                self.nav_dirty = False
                self.nav_stop_unconfirmed = False
                self._abort_ack = object()
                log.warning("已终止导航（1901，定位已关闭）")
            except Exception as e:
                self.nav_dirty = True
                self.nav_stop_unconfirmed = True
                log.error("终止导航失败：%s", e)

    async def _release_nav(self):
        """SDK 运动（move/turn/站/趴）前调用：有暂停中的导航任务就先终止，免得 SLAM 和我们抢控制。"""
        if self.nav is not None and self.nav_dirty and self.nav_cfg.release_before_motion:
            log.info("释放暂停中的导航任务（1901），下次 go_to 会重新定位")
            try:
                await self._io(self.nav.terminate)
            except Exception as e:
                raise SkillError(f"释放导航失败，为安全起见不执行运动：{e}")
            self.nav_dirty = False
            self.nav_stop_unconfirmed = False

    def _fresh_pose(self):
        p = self.robot.pose()
        return p if p and p["age"] < self.cfg.odom_max_age else None

    def current_posture(self) -> str:
        p = self._fresh_pose()
        if p is not None:
            return "lying" if p["mode"] in LYING_MODES else "standing"
        return self.posture

    async def _ensure_standing(self, release_nav: bool = True):
        if release_nav:
            await self._release_nav()
        if self.current_posture() != "standing":
            log.info("当前不是站立状态，先自动站起")
            await self.stand_up(release_nav=release_nav)
            return
        p = self._fresh_pose()
        if p is not None and p["mode"] == 2:  # STAND_UP（关节锁定站立）还不能走，切到平衡站立
            await self._io(self.robot.balance_stand)
            await asyncio.sleep(0.5)

    # ---------------- 工具实现 ----------------
    async def stand_up(self, release_nav: bool = True):
        if release_nav:
            await self._release_nav()
        await self._io(self.robot.stand_up)
        await asyncio.sleep(self.cfg.stand_wait)
        # StandUp 只是把腿撑起来，进入平衡站立后才能接受 Move
        await self._io(self.robot.balance_stand)
        await asyncio.sleep(0.5)
        self.posture = "standing"
        return "已站起"

    async def lie_down(self):
        await self._release_nav()
        try:
            await self._io(self.robot.stop_move)
        except Exception as e:  # 趴着时 StopMove 失败无所谓
            log.debug("StopMove: %s", e)
        await self._io(self.robot.lie_down)
        await asyncio.sleep(self.cfg.stand_wait)
        self.posture = "lying"
        return "已趴下"

    async def stop(self):
        if self.nav_stop_unconfirmed:
            await self.nav_halt(hard=True)
        await self._io(self.robot.stop_move)
        if self.nav_stop_unconfirmed:
            raise SkillError("未确认导航停车，请立即用遥控器接管")
        return "已停止"

    async def move(self, direction: str, distance_m: float, gait: str = "walk"):
        await self._ensure_standing()
        c = self.cfg
        if direction == "forward":
            speed, ux, uy = (c.run_speed if gait == "run" else c.walk_speed), 1.0, 0.0
        elif direction == "backward":
            speed, ux, uy = c.backward_speed, -1.0, 0.0
        elif direction == "left":
            speed, ux, uy = c.lateral_speed, 0.0, 1.0
        else:
            speed, ux, uy = c.lateral_speed, 0.0, -1.0

        start = self._fresh_pose()
        use_odom = start is not None
        t0 = time.monotonic()
        timeout = distance_m / speed * 2.0 + 3.0
        done = 0.0
        try:
            while True:
                now = time.monotonic()
                if use_odom:
                    p = self._fresh_pose()
                    if p is None:
                        raise SkillError("里程计中断")
                    done = math.hypot(p["x"] - start["x"], p["y"] - start["y"])
                else:
                    done = speed * (now - t0)
                remaining = distance_m - done
                if remaining <= 0.03:
                    break
                if now - t0 > timeout:
                    raise SkillError(f"移动超时（只走了 {done:.2f} 米，可能被挡住了）")
                # 最后 0.3 米线性减速，避免冲过头
                scale = 1.0 if remaining > 0.3 else max(0.35, remaining / 0.3)
                v = speed * scale
                await self._io(self.robot.move, ux * v, uy * v, 0.0)
                await asyncio.sleep(c.control_dt)
        finally:
            await self._io(self.robot.stop_move)
        src = "里程计" if use_odom else "按时间估算"
        return f"移动了 {done:.2f} 米（{src}）"

    async def turn(self, direction: str, angle_deg: float):
        await self._ensure_standing()
        c = self.cfg
        target = math.radians(angle_deg)
        sign = 1.0 if direction == "left" else -1.0
        start = self._fresh_pose()
        use_odom = start is not None
        prev_yaw = start["yaw"] if use_odom else 0.0
        t0 = time.monotonic()
        # 保险（见 docs/known_issues.md I1）：超时收紧，读数失效时也不会大幅过转
        timeout = target / c.turn_speed * 1.3 + 1.0
        done = 0.0
        try:
            while True:
                now = time.monotonic()
                if use_odom:
                    p = self._fresh_pose()
                    if p is None:
                        raise SkillError("里程计中断")
                    done += sign * _wrap(p["yaw"] - prev_yaw)
                    prev_yaw = p["yaw"]
                    # 保险：已经发了 1.5 秒转向指令，朝向几乎没变 → 读数不可信，立即停
                    if now - t0 > 1.5 and abs(done) < math.radians(3):
                        raise SkillError("朝向读数不更新（转了 1.5 秒仍不到 3°），已停止")
                    # 保险：转的方向和读数相反 → 符号错了，立即停
                    if done < -math.radians(10):
                        raise SkillError(f"朝向变化方向与指令相反（{math.degrees(done):.0f}°），已停止")
                else:
                    done = c.turn_speed * (now - t0)
                remaining = target - done
                if remaining <= math.radians(2):
                    break
                if now - t0 > timeout:
                    raise SkillError(f"转向超时（只转了 {math.degrees(done):.0f}°）")
                scale = 1.0 if remaining > math.radians(20) else max(0.35, remaining / math.radians(20))
                await self._io(self.robot.move, 0.0, 0.0, sign * c.turn_speed * scale)
                await asyncio.sleep(c.control_dt)
        finally:
            await self._io(self.robot.stop_move)
        return f"转了 {math.degrees(done):.0f}°"

    async def speak(self, text: str):
        await self._io(self.robot.speak, text)
        # TtsMaker 立即返回；粗略按语速等一下，保证"先说再做"的顺序感
        await asyncio.sleep(min(0.5 + 0.22 * len(text), 8.0))
        return f"说了「{text}」"

    async def wait(self, seconds: float):
        await asyncio.sleep(seconds)
        return f"等了 {seconds:.1f} 秒"

    # ---------------- go_to：SLAM 位姿导航 ----------------
    def _fresh_nav_pose(self):
        p = self.nav.pose() if self.nav is not None else None
        return p if p is not None and p["age"] < self.nav_cfg.pose_max_age else None

    async def _ensure_localized(self, map_name: str):
        """已在本地图上定位就直接返回；否则 1006 自动定位（狗此时站着、静止），等到有定位位姿。"""
        p = self._fresh_nav_pose()
        if p is not None and (not p.get("map") or p["map"] == map_name):
            return p
        if p is not None:
            raise SkillError(f"当前定位用的地图是「{p['map']}」，地点表用的是「{map_name}」，请先统一")
        log.info("尚未定位，1006 自动定位（地图 %s）", map_name)
        self.nav_used = True
        try:
            await self._io(self.nav.localize_auto, map_name)
        except NavError as e:
            raise SkillError(f"自动定位失败：{e}。把狗放回起点附近再试，或用 tools/nav_cli.py localize")
        t0 = time.monotonic()
        while time.monotonic() - t0 < self.nav_cfg.localize_timeout:
            p = self._fresh_nav_pose()
            if p is not None:
                log.info("定位成功：(%.2f, %.2f) yaw %.0f°", p["x"], p["y"], math.degrees(p["yaw"]))
                return p
            await asyncio.sleep(0.2)
        raise SkillError("自动定位后一直收不到定位位姿（pos_info），放弃导航")

    async def go_to(self, place: str):
        if self.nav is None or self.places is None:
            raise SkillError("导航没有启用（body 启动时加了 --no-nav？）")
        name, target = self.places.find(place)
        if target is None:
            known = "、".join(self.places.names()) or "（还没有标记任何地点）"
            raise SkillError(f"没有标记过「{place}」，可去：{known}")
        map_name = self.places.map
        if not map_name:
            raise SkillError("地点表里没有记录地图名（data/places.json 的 map 字段）")

        if isinstance(self.places, TopologyPlaces):
            start = self._require_topology_start()
        else:
            await self._ensure_standing(release_nav=False)
            start = await self._ensure_localized(map_name)
        self.nav_abort = False
        self._abort_ack = self.last_control_failure = None
        self.nav_busy = True
        try:
            return await self._drive_leg(name, target, start)
        finally:
            self.nav_busy = False

    def topology_pose(self):
        if self.initialization_pending:
            return None
        pose = self._fresh_nav_pose()
        if pose and pose.get("map") == self.places.map and all(self.nav.ws_ok.values()):
            return pose

    def _require_topology_start(self):
        if self.nav_stop_unconfirmed:
            raise SkillError("旧导航的停车状态尚未确认，请先用遥控器接管")
        if self.current_posture() != "standing":
            raise SkillError("请先用遥控器让三号站稳")
        start = self.topology_pose()
        if start is None:
            raise SkillError(f"请先在已知节点停稳并初始化「{self.places.map}」定位，确认回执通道在线")
        return start

    def _node_match(self, pose):
        # Resolve by distance first. Never use heading or a spoken hint to break ties.
        hits = []
        for name, radius in self.places.node_radii.items():
            _, target = self.places.find(name)
            if planar_dist(pose, target) <= radius:
                hits.append(name)
        if not hits:
            return None, "当前位置未落在已知点内"
        if len(hits) != 1:
            return None, f"当前位置同时接近{'和'.join(hits)}，请核对"
        name = hits[0]
        _, target = self.places.find(name)
        delta = abs(math.degrees(_wrap(pose["yaw"] - quat_yaw(target))))
        if delta > 15 + 1e-8:
            return name, f"在{name}附近，朝向偏差约{round(delta)}度"
        return name, None

    async def read_location(self):
        """Idle-only status probe. No initialization, writes, motion or latch reset."""
        def available():
            return (not self.nav_busy and not self.leg and not self._nav_stop_lock.locked()
                    and not self.nav_stop_unconfirmed and not self.nav_dirty
                    and len(self.nav.ws_ok) == 2 and all(self.nav.ws_ok.values()))

        if not available():
            return "unknown"
        try:
            active = await self._io(self.nav.is_localized)
        except (NavError, OSError, ValueError, KeyError):
            return "unknown"
        if not available():
            return "unknown"
        if active is False and self.nav.pose() is None:
            return "off"
        if active is True and self.topology_pose() is not None:
            return "on"
        return "unknown"

    async def verify_node(self, place=None):
        """Read only. Only a verified negative status can open a reply window."""
        return await self._check_node(place, initialize=False)

    async def initialize_node(self, place):
        """An operator supplied the robot's position. Recheck before any write."""
        return await self._check_node(place, initialize=True)

    async def release_location(self):
        """Idle only, independent of pause/cancel and outside the planner tools."""
        return await self._check_node(None, initialize=False, release=True)

    def _require_idle_controller(self):
        if not idle_controller(self.nav.ctrl()):
            raise SkillError("无法确认导航空闲且停稳，未解除定位")

    async def _check_node(self, place, *, initialize, release=False):
        if (not isinstance(self.places, TopologyPlaces) or not self.nav
                or self.places.path.parent.name != "lab_empty0" or self.places.map != "lab_empty"
                or ((initialize or place is not None) and place not in self.places.names())):
            raise SkillError("地图或定位节点不匹配")
        anchor = self._fresh_pose()
        # Only an explicit, stationary node check can retire the previous abort.
        # Keep the latch while a task unwinds or termination remains uncertain.
        recovery = self._abort_ack if self.nav_abort else None

        def stationary():
            p = self._fresh_pose()
            if (not anchor or not p or self.current_posture() != "standing"
                    or not planar_dist(p, anchor) <= .05
                    or not abs(_wrap(p["yaw"] - anchor["yaw"])) <= math.radians(5)):
                raise SkillError("请先站稳，定位未确认")
            if (self.nav_busy or self.nav_dirty or self.nav_stop_unconfirmed or self.leg
                    or self._nav_stop_lock.locked() or recovery is not self._abort_ack
                    or self.nav_abort != (recovery is not None)):
                raise SkillError("请先结束任务并确认停稳")
            if recovery is not None and not idle_controller(self.nav.ctrl()):
                raise SkillError("终止后控制器空闲状态未确认，请核对停车回执")
            if len(self.nav.ws_ok) != 2 or not all(self.nav.ws_ok.values()):
                raise SkillError("导航回执通道未就绪，定位未确认")

        async def status():
            try:
                flag = await self._io(self.nav.is_localized)
            except (NavError, OSError, ValueError, KeyError) as exc:
                raise SkillError("未收到有效定位状态，无法核实") from exc
            stationary()
            if not isinstance(flag, bool):
                raise SkillError("定位状态未确认")
            return flag

        def fresh(p):
            return (p and p.get("map") == self.places.map and 0 <= p["age"] < 1
                    and all(math.isfinite(p[k]) for k in ("x", "y", "yaw")))

        def stable(a, b):
            return (planar_dist(a, b) <= .05
                    and abs(_wrap(a["yaw"] - b["yaw"])) <= math.radians(5))

        stationary()
        start = time.monotonic()
        first = self.nav.pose()
        for _ in range(6):
            await asyncio.sleep(.15)
            stationary()
            if release:
                self._require_idle_controller()
        existing = await status()
        p = self.nav.pose()
        if recovery is not None:
            # stationary() checked the same acknowledgement, odometry and controller
            # over 0.9 s and again after 1936. Never clear a newer interruption.
            if existing or first is not None or p is not None:
                raise SkillError("终止后定位状态不一致，未重置")
            self.nav_abort = False
            self._abort_ack = recovery = None
            log.info("已核实上次终止、控制器空闲及停稳，解除旧中止标记")
        if release:
            self._require_idle_controller()
            if not existing:
                if first is not None or p is not None:
                    raise SkillError("定位状态与位姿不一致，未执行解除")
                self.nav_used = self.initialization_pending = False
                return "定位已经关闭，无需重复解除"
            if not (fresh(first) and fresh(p) and p["age"] < time.monotonic() - start
                    and stable(first, p)):
                raise SkillError("地图或位姿未核实，未解除定位")
            # Block navigation on inconclusive or interrupted termination.
            self.initialization_pending = True
            log.info("空闲原地解除定位，调用 1901")
            request = asyncio.create_task(self._io(self.nav.terminate_idle))
            try:
                await asyncio.shield(request)
                if await status() or self._fresh_nav_pose():
                    raise SkillError("解除定位未确认，请检查定位状态")
            except asyncio.CancelledError:
                await asyncio.gather(request, return_exceptions=True)
                raise
            except (NavError, OSError) as exc:
                log.warning("1901 回执异常: %s", exc)
                raise SkillError("解除定位未确认，请检查定位状态") from exc
            self.nav_used = self.initialization_pending = False
            return "定位已解除，下次导航前请重新定位"
        if existing:
            if not fresh(first) or not fresh(p) or p["age"] >= time.monotonic() - start:
                raise SkillError("定位已开启，但地图或位姿更新未确认")
            if not stable(first, p):
                raise SkillError("地图位姿不稳定，请稍后核实")
            name, issue = self._node_match(p)
            if place and name and name != place:
                raise SkillError(f"测得位置接近{name}，与{place}不符，未覆盖定位")
            if issue:
                if self.initialization_pending:
                    raise SkillError("上次初始化尚未确认，请核对点位和朝向")
                issue += "，已保留定位"
                if initialize or place:
                    raise SkillError(issue)
                return issue
            if self.initialization_pending:
                if not initialize or place != name:
                    raise SkillError("上次初始化尚未确认，请核对机器狗所在点")
                self.initialization_pending = False
            return f"已在{name}定位，无需重新初始化"
        if first is not None or p is not None:
            raise SkillError("定位状态与位姿不一致，请稍后核对")
        if not initialize:
            return {"localized": False}
        _, target = self.places.find(place)
        self.initialization_pending = True
        self.nav_used = True
        log.info("原地初始化 %s，调用 1804", place)
        sent = time.monotonic()
        request = asyncio.create_task(self._io(self.nav.localize_at, self.places.map, target))
        try:
            await asyncio.shield(request)
        except asyncio.CancelledError:
            await asyncio.gather(request, return_exceptions=True)
            raise
        except (NavError, OSError) as exc:
            log.warning("1804 %s: %s", place, exc)
            raise SkillError(f"{place}初始化回执异常，定位未确认") from exc
        deadline = time.monotonic() + self.nav_cfg.localize_timeout
        while time.monotonic() < deadline:
            stationary()
            before = time.monotonic()
            a = self.nav.pose()
            if fresh(a) and a["age"] < before - sent:
                await asyncio.sleep(.3)
                stationary()
                if await status():
                    b = self.nav.pose()
                    if fresh(b) and b["age"] < time.monotonic() - before and stable(a, b):
                        name, issue = self._node_match(b)
                        if name == place and not issue:
                            self.initialization_pending = False
                            self.last_control_failure = None
                            return f"{place}定位成功，保持原地"
                        if name == place:
                            last_issue = issue
                        else:
                            last_issue = "实测位置无法唯一匹配所报点位"
                        # Allow initial SLAM convergence before reporting a stable mismatch.
                        if time.monotonic() - sent >= 3:
                            raise SkillError(f"{place}初始化未通过，{last_issue}")
            await asyncio.sleep(.2)
        raise SkillError(f"{place}定位未确认，未收到稳定有效的定位回执")

    async def patrol(self, *, first_leg_only=False, reverse=False):
        if not isinstance(self.places, TopologyPlaces) or self.nav is None:
            raise SkillError("固定路线巡航需要启用单层拓扑")
        route = self.places.patrol_route(reverse=reverse)
        if first_leg_only:
            route = route[:2]
        start = self._require_topology_start()
        first = route[0]
        _, origin = self.places.find(first)
        log.info("固定巡航 %s", " → ".join(route))
        self.nav_abort = False
        self._abort_ack = self.last_control_failure = None
        self.nav_busy = True
        try:
            if planar_dist(start, origin) > self.nav_cfg.arrive_tol:
                log.info("巡航开始前先回到 %s", first)
                try:
                    await self._drive_leg(first, origin, start, mode=0)
                except SkillError as exc:
                    raise SkillError(f"回起点失败，{exc}") from exc
            for source, destination in zip(route, route[1:]):
                if self.nav_abort:
                    raise SkillError("导航已停止")
                start = self.topology_pose()
                if start is None:
                    raise SkillError("定位或导航回执通道断开，后续路段已取消")
                _, source_pose = self.places.find(source)
                _, target = self.places.find(destination)
                if planar_dist(start, source_pose) > self.places.node_radii[source]:
                    raise SkillError(f"离开了{source}的起步范围，请重新核对当前位置")
                try:
                    lab_empty_route = (self.places.map, self.places.path.parent.name) == ("lab_empty", "lab_empty0")
                    leg_mode = self.nav_cfg.mode if lab_empty_route else 1
                    edge_limit = self.nav_cfg.patrol_edge_limits.get((source, destination), 0.55)
                    await self._drive_leg(
                        destination, target, start, source_pose=source_pose,
                        mode=leg_mode, edge_deviation_limit=edge_limit,
                    )
                except SkillError as exc:
                    raise SkillError(f"{source}到{destination}失败，{exc}") from exc
            if route[-1] == first:
                return f"已巡航一圈，回到{first}"
            return f"已完成巡航，到达{route[-1]}"
        finally:
            self.nav_busy = False

    async def _drive_leg(self, name, target, start, source_pose=None, mode=None,
                         *, edge_deviation_limit=0.55):
        nav, c = self.nav, self.nav_cfg
        strict = isinstance(self.places, TopologyPlaces)
        mode = c.mode if mode is None else mode
        dist = planar_dist(start, target)
        if dist <= c.arrive_tol and source_pose is None:
            if strict:
                return f"已经在{name}"
            return f"已经在「{name}」了（相距 {dist:.2f} 米）"
        if dist > c.max_dist:
            raise SkillError(f"「{name}」离这里 {dist:.1f} 米，超过单次导航上限 {c.max_dist:.0f} 米")

        timeout = dist / max(c.speed, 0.05) * 2.5 + c.time_slack
        t0 = time.monotonic()
        arrived = False
        blocked_since = None
        blocked_pose = None
        near_since = None
        # 导航请求的状态：pending 在路上 / acked 已受理 / rejected 被明确拒绝 / unknown 不确定
        goto_state = "pending"
        goto_fut = None
        reported_arrival = False
        leg = None
        control_error = None
        was_dirty = self.nav_dirty
        self.nav_used = True
        try:
            log.info("导航去「%s」：%.2f 米，速度 %.2f，%s", name, dist, c.speed, "停障" if mode == 1 else "绕障")
            self.nav_dirty = True
            seq0 = nav.result_seq
            # 请求放在独立的 future 里：被取消时不能丢下还在路上的请求（见 finally）
            goto_fut = asyncio.ensure_future(self._io(nav.goto, target, mode, c.speed))
            try:
                await asyncio.shield(goto_fut)
                goto_state = "acked"
            except NavRejected as e:
                goto_state = "rejected"
                raise SkillError(f"导航请求被拒绝：{e}")
            except NavError as e:
                goto_state = "unknown"
                raise SkillError(f"导航请求失败：{e}")
            if not strict:
                seq0 = nav.result_seq
            elif self.control_enabled:
                self.leg = leg = LegControl(self, name, target, seq0)
            while True:
                if leg:
                    try:
                        await asyncio.wait_for(leg.changed.wait(), .1)
                    except asyncio.TimeoutError:
                        pass
                    if self.nav_abort:
                        raise SkillError("导航已停止")
                    if leg.phase != "running" or leg.request:
                        if leg.phase == "running":
                            held_since = time.monotonic()
                        try:
                            await leg.poll()
                        except Exception as exc:
                            verb = CONTROL_LABEL[leg.request[0]] if leg.request else "暂停保持"
                            control_error = f"{verb}未确认（{exc}）"
                            self.last_control_failure = verb
                            raise SkillError(f"导航控制异常，保护性终止：{control_error}") from exc
                        if leg.phase != "running":
                            continue
                        if leg.seq != seq0:
                            name, target, seq0 = leg.name, leg.target, leg.seq
                            if leg.switch_start is not None:
                                source_pose, edge_deviation_limit = leg.switch_start, 1.0
                            reported_arrival = False
                            t0 = time.monotonic()
                            timeout = planar_dist(self.topology_pose(), target) / max(c.speed, .05) * 2.5 + c.time_slack
                        else:
                            t0 += time.monotonic() - held_since
                        blocked_since = blocked_pose = None
                else:
                    await asyncio.sleep(0.2)
                if self.nav_abort:
                    raise SkillError("导航已停止")
                now = time.monotonic()
                p = self.topology_pose() if strict else self._fresh_nav_pose()
                if p is None:
                    raise SkillError("导航中定位丢失，已停止")
                if source_pose is not None:
                    deviation = distance_to_edge(p, source_pose, target)
                    if deviation > edge_deviation_limit:
                        raise SkillError(f"导航偏离拓扑边 {deviation:.2f} 米（上限 {edge_deviation_limit:.2f} 米），已停止")
                d = planar_dist(p, target)
                if leg and leg.switch_start is not None:
                    current = nav.ctrl()
                    if not current or planar_dist(current["targetPose"], target) >= .03:
                        raise SkillError("换点后控制目标发生变化")
                    if now - t0 > 6 and planar_dist(p, leg.switch_start) <= .1:
                        raise SkillError("换点后未起步")
                r = nav.result_since(seq0)
                if r is not None:
                    seq0 = nav.result_seq
                    if r.get("is_arrived") is True and not r.get("errorCode"):
                        reported_arrival = True
                    elif r.get("errorCode") == 15 and not strict:
                        # 15 =「被新任务或停止指令中断」：新 1106 顶替暂停中的旧任务时，旧任务会补报这一条。
                        # 我们自己的暂停只会在退出这个循环之后发生，所以这里收到的 15 不是本任务的，忽略
                        log.info("忽略旧导航任务的中断报告（15）")
                        continue
                    else:
                        raise SkillError(f"导航失败：{err_text(r.get('errorCode'))}")
                if reported_arrival and (not strict or d <= c.arrive_tol):
                    if leg and leg.switch_start is not None:
                        if d >= .35 or not await asyncio.to_thread(nav.is_localized):
                            raise SkillError("换点到达定位未确认")
                    arrived = True
                    break
                ctrl = nav.ctrl() or {}
                if strict and (not ctrl or ctrl.get("age", 0.0) >= c.pose_max_age):
                    raise SkillError("导航控制状态断开，请核对停车状态")
                # task_result 万一漏了的兜底：ctrl_info 报到达 + 位置到了，且**持续 3 秒**才算
                # （ctrl_info 的 is_arrived 可能是上一个任务的残留值；持续一会儿也给 SLAM 留出转到目标朝向的时间）
                if not strict and ctrl.get("is_arrived") and d <= c.arrive_tol:
                    near_since = near_since or now
                    if now - near_since > 3.0:
                        log.warning("没收到 task_result，按 ctrl_info 判定到达")
                        arrived = True
                        break
                else:
                    near_since = None
                if (ctrl.get("obsInfo") or {}).get("state"):
                    if blocked_since is None or (mode == 0 and planar_dist(p, blocked_pose) >= 0.15):
                        blocked_since, blocked_pose = now, p
                    elif now - blocked_since > c.obstacle_timeout:
                        raise SkillError(f"前面被挡住 {c.obstacle_timeout:.0f} 秒了，放弃（还差 {d:.1f} 米）")
                else:
                    blocked_since = blocked_pose = None
                if now - t0 > timeout:
                    raise SkillError(f"导航超时（还差 {d:.1f} 米）")
        finally:
            self.leg = None
            if leg and (leg.request or leg.phase != "running" or leg.switch_start is not None) and not arrived:
                try:
                    if self.nav_dirty:
                        await self.nav_halt(hard=True)
                finally:
                    if leg.request:
                        verb = CONTROL_LABEL[leg.request[0]]
                        detail = control_error or f"{verb}未确认"
                        result = ("导航已终止，定位已关闭" if self._abort_ack is not None
                                  else "终止未确认，请立即用遥控器接管")
                        leg.reply(False, detail + "，" + result)
            landed_late = False
            if goto_fut is not None and not goto_fut.done():
                # 被取消时请求还在路上：等它落地再暂停，否则暂停可能先到、狗随后又走起来
                landed_late = True
                done, _ = await asyncio.wait([goto_fut], timeout=12.0)
                if done and goto_fut.exception() is None:
                    goto_state = "acked"
                elif done and isinstance(goto_fut.exception(), NavRejected):
                    goto_state = "rejected"
                else:
                    goto_state = "unknown"
            if arrived:
                self.nav_dirty = False
            elif goto_state == "rejected" and (not strict or not was_dirty):
                self.nav_dirty = False   # 服务端明确没受理：没有任务可停，别为此去终止定位
            elif (goto_state == "unknown" or self.nav_dirty or landed_late) and not self.nav_stop_unconfirmed:
                # 被取消 / 失败 / 超时，或请求送没送到不确定：一定让 SLAM 停下（暂停失败会自动改用终止）。
                # nav_dirty 已为 False 说明打断方（急停 / body 退出）已经 1901 终止过了，不用再暂停；
                # 请求可能在那之后才落地（landed_late），这种情况再停一次
                await self.nav_halt(hard=False)
            if not arrived:
                try:
                    await self._io(self.robot.stop_move)
                except Exception as e:
                    log.debug("StopMove: %s", e)
                if self.nav_stop_unconfirmed:
                    raise SkillError("未确认导航停车，请立即用遥控器接管")
        if strict:
            return f"已到达{name}"
        p = self._fresh_nav_pose()
        err = planar_dist(p, target) if p else float("nan")
        return f"到达「{name}」（误差 {err:.2f} 米，用时 {time.monotonic() - t0:.0f} 秒）"
