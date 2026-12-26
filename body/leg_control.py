"""Opt-in supervised A2 trial. One control mailbox per in-flight topology leg."""
import asyncio
import logging
import math
from pathlib import Path
from time import monotonic

from .nav import PcdSlamNav, planar_dist
from .topology import distance_to_edge

log = logging.getLogger(__name__)
HOLD_M, HOLD_RAD = .025, .05
QUIET_MPS, QUIET_RADPS = .05, .08
SETTLE_M, SETTLE_RAD = .010, .020


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def delta(a, b):
    return planar_dist(a, b), abs(math.remainder(a["yaw"] - b["yaw"], math.tau))


def settled(a, b):
    distance, yaw = delta(a, b)
    return distance < SETTLE_M and yaw < SETTLE_RAD


def snapshot(p, o, c):
    # Keep coordinates in the PC2 process log only, never in the spoken error.
    def pose(v):
        return tuple(round(v[k], 6) for k in ("x", "y", "yaw", "age"))
    sm = c["stateMachine"]
    return dict(slam=pose(p), odom=pose(o), state=sm["state"], ctrl_age=c["age"],
                velocity=tuple(sm.get(k) for k in ("vx", "vy", "vyaw")))


def old_interrupt(result, elapsed, before_ack, old_finished, seen_new, consumed):
    # Both targets use 9999. Only quarantine one pre-ack interruption.
    return (before_ack and old_finished and not seen_new and not consumed
            and 0 <= elapsed < 1.5 and result.get("errorCode") == 15
            and result.get("targetNodeName") == 9999 and result.get("is_arrived") is False)


def check_deadlines(elapsed, acquired, following, last_turn):
    if acquired is None:
        require(elapsed < 1.5, "target confirmation timeout")
    elif not following:
        require(elapsed - acquired < 12, "rotation timeout")
        require(elapsed - last_turn < 8, "rotation stalled")


class LegControl:
    def __init__(self, skills, name, target, seq):
        self.skills, self.nav = skills, skills.nav
        self.name, self.target, self.seq = name, target, seq
        self.phase = "running"
        self.request = None
        self.changed = asyncio.Event()
        self.new_name = None
        self.anchor = None
        self.held_state = None
        self.switch_start = None
        self.real = isinstance(self.nav, PcdSlamNav)

    def submit(self, action, place):
        future = asyncio.get_running_loop().create_future()
        if self.phase == "cancelled":
            future.set_result((action in ("pause", "cancel"), "已取消，不能继续"))
        elif self.request:
            if action in ("pause", "cancel") and action == self.request[0]:
                return self.request[1]
            future.set_result((False, "停车或恢复处理中，请稍后重试"))
        elif action == "resume" and (self.phase != "paused" or place and place != self.name):
            future.set_result((False, "没有匹配的暂停任务"))
        elif action == "pause" and self.phase == "paused":
            future.set_result((True, "已暂停，仍保留原任务"))
        else:
            if action == "replace":
                self.new_name = place
            self.request = action, future
            self.changed.set()
        return future

    def reply(self, ok, msg):
        if self.request:
            _, future = self.request
            self.request = None
            self.changed.clear()
            if not future.done():
                future.set_result((ok, msg))

    def sample(self):
        p, o, c = self.skills.topology_pose(), self.skills.robot.pose(), self.nav.ctrl()
        require(not self.skills.nav_abort and self.nav.result_seq == self.seq, "原任务已变化")
        require(p and 0 <= p["age"] < .5 and o and 0 <= o["age"] < .15 and c and 0 <= c["age"] < .65
                and not c.get("feedback_error") and self.skills.current_posture() == "standing",
                "定位、姿态或回执异常")
        sm = c.get("stateMachine") or {}
        state = str(sm.get("state", "")).upper()
        require(c.get("is_arrived") is False and state not in ("FINISHED", "READY"),
                "已到达或原任务不再活动，无法确认暂停")
        require(state in ("FOLLOWING", "FOLLOW", "ROTATION", "ADJUSTMENT"),
                f"控制阶段不支持暂停（{state or '未知'}）")
        if self.real:
            require(c.get("targetPose") and planar_dist(c["targetPose"], self.target) < .02,
                    "目标变化或缺失")
        return p, o, c

    def quiet(self, c):
        sm = c["stateMachine"]
        if not self.real:
            return sm["isPause"] is True
        return math.hypot(sm["vx"], sm["vy"]) < QUIET_MPS and abs(sm["vyaw"]) < QUIET_RADPS

    def check_hold(self):
        p, o, c = self.sample()
        require(c["stateMachine"]["state"].upper() == self.held_state, "暂停期间控制阶段变化")
        sm = c["stateMachine"]
        faults = []
        if self.real:
            if not math.hypot(sm["vx"], sm["vy"]) < QUIET_MPS:
                faults.append("控制线速度")
            if not abs(sm["vyaw"]) < QUIET_RADPS:
                faults.append("控制角速度")
        elif not self.quiet(c):
            faults.append("暂停标志")
        drift = {}
        for label, ref, now in (("SLAM", self.anchor[0], p), ("里程计", self.anchor[1], o)):
            distance, yaw = delta(ref, now)
            drift[label] = (round(distance, 7), round(yaw, 7))
            if not distance < HOLD_M:
                faults.append(label + "位移")
            if not yaw < HOLD_RAD:
                faults.append(label + "航向")
        if faults:
            reason = "、".join(faults)
            log.error("hold_fault goal=%s elapsed=%.3f cause=%s drift_m_rad=%s "
                      "limits_m_rad_mps_radps=%s sample=%s", self.name,
                      monotonic() - self.anchor[2], reason, drift,
                      (HOLD_M, HOLD_RAD, QUIET_MPS, QUIET_RADPS), snapshot(p, o, c))
            raise RuntimeError("暂停期间异常：" + reason)

    async def pause(self):
        self.phase = "stopping"
        planner_log = None
        try:
            if self.real:
                planner_log = (Path.home() / "graph_pid_ws/bin/logs/controller/INFO.log").open(errors="replace")
                planner_log.seek(0, 2)
            sent = monotonic()
            if self.real:
                ack = await asyncio.to_thread(self.nav.call, 1201)
                require(ack.get("errorCode", 0) == 0, "暂停被拒绝")
            else:
                await asyncio.to_thread(self.nav.pause)
            seen = False
            self.anchor = None
            candidate = None
            self.held_state = None
            while True:
                await asyncio.sleep(.04)
                p, o, c = self.sample()
                now = monotonic()
                if now - sent >= 1.35:
                    log.error("settle_timeout goal=%s elapsed=%.3f planner_pause=%s sample=%s",
                              self.name, now - sent, seen, snapshot(p, o, c))
                    raise RuntimeError("停车未确认")
                if planner_log:
                    lines = planner_log.read()
                    require("PLANNER RECOVER" not in lines and "PLANNER Stop" not in lines, "任务已变化")
                    seen |= "PLANNER Pause" in lines
                state = c["stateMachine"]["state"].upper()
                # Wait for new, stationary evidence from all three streams. A transition
                # into final alignment restarts the dwell time, never the stop deadline.
                if self.quiet(c) and max(p["age"], o["age"], c["age"]) < now - sent:
                    if (not candidate or self.held_state != state or
                            not settled(candidate[0], p) or not settled(candidate[1], o)):
                        candidate = p.copy(), o.copy(), now
                        self.held_state = state
                    dwell = now - candidate[2]
                    if (dwell >= .25 and max(p["age"], o["age"], c["age"]) < dwell
                            and (seen or c["stateMachine"].get("isPause") is True)):
                        # Freeze once, at the END of settling. Never follow a creeping body.
                        self.anchor = p.copy(), o.copy(), now
                        log.info("hold_anchor goal=%s elapsed=%.3f dwell=%.3f "
                                 "settle_limits_m_rad=%s sample=%s", self.name, now - sent,
                                 dwell, (SETTLE_M, SETTLE_RAD), snapshot(p, o, c))
                        break
                else:
                    candidate = None
        finally:
            if planner_log:
                planner_log.close()
        require(await asyncio.to_thread(self.nav.is_localized), "定位未开启")
        self.check_hold()
        self.phase = "paused"

    async def switch_real(self, dest, cfg):
        start = self.skills.topology_pose()
        sent = monotonic()
        operation = asyncio.create_task(asyncio.to_thread(self.nav.goto, dest, cfg.mode, cfg.speed))
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            # The RPC can land after abort. Force cleanup after it settles.
            try:
                await operation
            finally:
                self.skills.nav_dirty = True
            raise
        ack_seq = self.nav.result_seq
        acquired = last_turn = None
        consumed = False
        while True:
            await asyncio.sleep(.05)
            p, o, c = self.skills.topology_pose(), self.skills.robot.pose(), self.nav.ctrl()
            elapsed = monotonic() - sent
            require(not self.skills.nav_abort and p and p["age"] < .6 and o and o["age"] < .2
                    and c and c["age"] < .7 and self.skills.current_posture() == "standing",
                    "换点期间定位或姿态异常")
            require(distance_to_edge(p, start, dest) < 1, "换点偏离过大")
            check_deadlines(elapsed, acquired, False, last_turn)
            state = c["stateMachine"]["state"]
            same = planar_dist(c["targetPose"], dest) < .03
            old = planar_dist(c["targetPose"], self.target) < .03
            fresh = c["age"] < elapsed
            require(same or (acquired is None and old), "换点目标异常")
            result = self.nav.result_since(self.seq)
            if result:
                finished = fresh and old and state == "FINISHED"
                if fresh and same and state in ("ROTATION", "FOLLOWING"):
                    finished = self.nav.finished_since(sent, self.target)
                require(self.nav.result_seq == self.seq + 1 and old_interrupt(
                    result, elapsed, self.seq + 1 == ack_seq, finished,
                    acquired is not None, consumed), "换点中断回执异常")
                self.seq += 1
                consumed = True
            if not (fresh and same and state in ("ROTATION", "FOLLOWING")):
                continue
            require(consumed, "未确认原任务结束")
            if acquired is None:
                acquired = last_turn = elapsed
                yaw = p["yaw"]
                require(await asyncio.to_thread(self.nav.is_localized), "换点定位失效")
            if abs(math.remainder(p["yaw"] - yaw, math.tau)) > .05:
                last_turn, yaw = elapsed, p["yaw"]
            if state == "FOLLOWING":
                require(not self.skills.nav_abort and self.nav.result_seq == self.seq, "新任务已变化")
                self.switch_start = start
                return

    async def poll(self):
        if self.phase in ("paused", "cancelled"):
            self.check_hold()
        if not self.request:
            return
        action, _ = self.request
        if action == "replace":
            if self.phase != "paused" or self.new_name == self.name:
                self.reply(False, "请先停稳再更换目标")
                return
            require(await asyncio.to_thread(self.nav.is_localized), "定位未开启")
            self.check_hold()
            _, dest = self.skills.places.find(self.new_name)
            cfg = self.skills.nav_cfg
            dist = planar_dist(self.skills.topology_pose(), dest)
            if not cfg.arrive_tol < dist <= cfg.max_dist:
                self.reply(False, "新目标距离不合适，原任务保留暂停")
                return
            self.phase = "replacing"
            if self.real:
                await self.switch_real(dest, cfg)
            else:
                await asyncio.to_thread(self.nav.goto, dest, cfg.mode, cfg.speed)
                old = self.nav.result_since(self.seq)
                require(old and old.get("errorCode") == 15, "未收到旧任务中断")
                self.seq = self.nav.result_seq
            self.name, self.target = self.new_name, dest
            self.phase = "running"
            self.reply(True, f"已切换至{self.name}")
        elif action in ("pause", "cancel"):
            if self.phase != "paused":
                await self.pause()
            if action == "cancel":
                self.phase = "cancelled"
                self.reply(True, "已取消续走，保留定位，原厂任务仍暂停")
                return
            self.reply(True, f"已停稳，保留前往{self.name}的进度和定位")
        else:
            require(action == "resume" and self.phase == "paused", "未确认有效的继续指令")
            require(await asyncio.to_thread(self.nav.is_localized), "定位未开启")
            self.check_hold()
            self.phase = "resuming"
            operation = asyncio.create_task(asyncio.to_thread(self.nav.resume))
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                try:
                    await operation
                finally:
                    self.skills.nav_dirty = True
                raise
            self.phase = "running"
            self.reply(True, f"已请求继续前往{self.name}")
