"""组合行为（在服务器上执行）：截帧 → 云端看图 → 调用 body 的基础动作。

阶段二：find（原地找人 / 找物体，找到后对准）。
阶段三：approach、report 也放在这里。

依赖都通过构造参数注入，方便用假视觉 / 假机器人测试（见 tools/sim_find.py）：
    grab()                         -> (BGR 帧 或 None, 帧序号)
    locate(frame, description)     -> [Target]（brain.vision.locate 的签名）
    body                           -> BodyClient（call / say）
"""
import asyncio
import logging
import math
from .survey import SurveyEvidence, InvalidObservation, wrap
import re
import time
from dataclasses import dataclass

from common.tools import describe

log = logging.getLogger("behaviors")

LOCAL_TOOLS = {"find", "look", "survey", "chat"}  # 这些工具由服务器执行，其余交给 body

SPEECH_MAX = 28   # PC2 的 body 把 say 截到 30 字，这里留余量


def split_speech(text: str, max_len: int = SPEECH_MAX):
    """把长文本按标点切成 ≤max_len 的片段，尽量保持语义完整。"""
    text = (text or "").strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。！？；，、,.!?;])", text)
    out, buf = [], ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(buf) + len(p) <= max_len:
            buf += p
        else:
            if buf:
                out.append(buf)
            while len(p) > max_len:
                out.append(p[:max_len])
                p = p[max_len:]
            buf = p
    if buf:
        out.append(buf)
    return out


@dataclass
class FindConfig:
    hfov_deg: float = 110.0      # 相机水平视场角（广角，估计值，待实测标定）
    step_deg: float = 45.0       # 没找到时每次转多少度（小于视场角，相邻两次画面有重叠）
    settle_s: float = 0.6        # 转完后等画面稳定再截帧
    center_tol_deg: float = 6.0  # 目标偏离中心小于这个角度就不再转
    refine: bool = True          # 对准后再看一眼确认


class Behaviors:
    def __init__(self, body, grab, locate, look=None, chatter=None, guard=None,
                 report=None, show_boxes=None, quiet=False, find_cfg=None):
        self.body = body
        self.grab = grab
        self.locate = locate
        self.look_impl = look
        self.chatter = chatter
        self.guard = guard
        self.report = report or (lambda kind, text: None)
        self.show_boxes = show_boxes or (lambda boxes, ttl=4.0: None)
        self.quiet = quiet
        self.last_count = None
        self.route_guard = None
        self.cfg = find_cfg or FindConfig()

    # ---------------- 通用 ----------------
    async def announce(self, text: str):
        """狗开口说一句（不占用 body 的执行位），同时显示在大屏上。

        长文本（比如 look 的回答）会拆成 ≤28 字的片段逐句说，
        否则会被 PC2 的 30 字上限截断，听起来就是"说到一半停下"。
        """
        self.report("say", text)
        if self.quiet:
            return
        if self.guard is not None:
            self.guard.said(text)
        for chunk in split_speech(text):
            # 说每个分句之前，把"正在说话 + 混响尾巴"这段时间的麦克风屏蔽掉，
            # 否则狗会把自己刚说的话重新识别一遍（自激）。
            if self.guard is not None:
                self.guard.block(len(chunk) * 0.22 + 0.6 + self.guard.tail_s)
            try:
                await self.body.say(chunk)
            except Exception as e:
                log.warning("播报失败：%s", e)
                return
            await asyncio.sleep(len(chunk) * 0.22 + 0.6)

    async def run(self, name: str, args: dict):
        """执行一个本地组合行为，返回 (ok, msg)。"""
        try:
            return await getattr(self, name)(**args)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("%s 出错", name)
            return False, f"{describe(name, args)}出错：{e}"

    async def _primitive(self, name: str, args: dict):
        ok, msg = await self.body.call(name, args)
        if not ok:
            raise RuntimeError(msg)
        return msg

    async def _fresh_frame(self, timeout: float = 3.0):
        """等画面稳定，取一帧比当前更新的画面（避免拿到转动前缓存的帧）。"""
        await asyncio.sleep(self.cfg.settle_s)
        _, seq0 = self.grab()
        t = time.monotonic()
        while time.monotonic() - t < timeout:
            f, seq = self.grab()
            if f is not None and seq > seq0:
                return f
            await asyncio.sleep(0.05)
        return None

    async def _look_for(self, description: str):
        frame = await self._fresh_frame()
        if frame is None:
            raise RuntimeError("没有视频画面")
        t = time.monotonic()
        targets = await asyncio.to_thread(self.locate, frame, description)
        dt = time.monotonic() - t
        if targets:
            self.show_boxes([{"box": tg.box, "label": tg.label or description} for tg in targets])
            self.report("vision", f"看到 {len(targets)} 个「{description}」（{dt:.1f}s）")
        else:
            self.report("vision", f"没看到「{description}」（{dt:.1f}s）")
        return targets

    def _offset_deg(self, target) -> float:
        """目标中心相对画面中心的水平角度：正 = 在右边。按视场角线性近似（广角边缘会有误差，refine 会修正）。"""
        cx = (target.box[0] + target.box[2]) / 2.0
        return (cx - 0.5) * self.cfg.hfov_deg

    async def _turn(self, deg: float):
        """deg 正 = 向右转。"""
        if abs(deg) < 1:
            return
        if self.route_guard and not self.route_guard():
            raise RuntimeError("定位或站姿异常，取消视觉转向")
        await self._primitive("turn", {"direction": "right" if deg > 0 else "left", "angle_deg": abs(deg)})

    # ---------------- find：原地找目标 ----------------
    async def find(self, description: str):
        c = self.cfg
        n_looks = max(1, int(round(360.0 / c.step_deg)))
        await self.announce(f"我找一下{description}")
        turned = 0.0
        for i in range(n_looks):
            targets = await self._look_for(description)
            if targets:
                off = self._offset_deg(targets[0])
                if abs(off) > c.center_tol_deg:
                    await self._turn(off)
                    turned += off
                    if c.refine:  # 转完再看一眼，修正广角边缘的估计误差
                        again = await self._look_for(description)
                        if again:
                            off2 = self._offset_deg(again[0])
                            if abs(off2) > c.center_tol_deg:
                                await self._turn(off2)
                                turned += off2
                await self.announce(f"我看到{description}了")
                return True, f"找到「{description}」，第 {i + 1} 次看到，累计转了 {turned:+.0f}°"
            if i < n_looks - 1:
                await self._turn(-c.step_deg)  # 没看到：向左转一格继续找
                turned -= c.step_deg
        await self.announce(f"转了一圈，没找到{description}")
        return False, f"转了一圈没有找到「{description}」"

    # ---------------- survey：转一圈统计 ----------------
    async def survey(self, description: str = "人", face: bool = False):
        """按实测朝向关联各视角，仅组合任务的人数统计允许一次补看。"""
        c = self.cfg
        self.last_count = None
        self.survey_trace = []
        people = bool(self.route_guard and description == "人" and not face)
        evidence = SurveyEvidence(self.survey_trace)
        n = max(4, int(round(360.0 / c.step_deg)))

        def check():
            if self.route_guard and not self.route_guard():
                raise RuntimeError("定位、连接或站姿异常，终止环视")

        def heading(nominal):
            check()
            pose = ((self.body.state.get("nav") or {}).get("pose") or {})
            if origin is None:
                return nominal
            if pose.get("yaw") is None:
                raise RuntimeError("环视期间定位朝向丢失")
            return wrap(math.degrees(origin - pose["yaw"]))

        async def observe(nominal, retry=False):
            check()
            try:
                targets = await self._look_for(description)
            except InvalidObservation:
                if not people:
                    raise
                targets = None
            evidence.add(heading(nominal), targets, c.hfov_deg, retry)

        await self.announce(f"我转一圈，看看有几个{description}")
        origin = (((self.body.state.get("nav") or {}).get("pose") or {}).get("yaw")
                  if self.route_guard else None)
        for i in range(n):
            await observe(-i * c.step_deg)
            await self._turn(-c.step_deg)
        check()
        if people and evidence.unresolved():
            await self.announce("人数还不确定，我补看一次")
            start = heading(0)
            delta = wrap(evidence.retry_angle() - start)
            if abs(delta) >= 5:
                await self._turn(delta)
            await observe(start + delta if abs(delta) >= 5 else start, True)
            if abs(delta) >= 5:
                await self._turn(-delta)
            check()
            if evidence.unresolved():
                return True, "补看后人数仍未确认"
        clusters = [g for g in evidence.groups if len(g) >= 2]
        if evidence.groups and not clusters:
            return False, f"只有单帧线索，无法确认{description}的数量"
        k = len(clusters)
        self.last_count = k
        msg = (f"环视估计看到 {k} 个「{description}」" if k
               else f"本次环视未检测到{description}")

        if face and clusters:
            # 选「被看到次数最多」的那一簇（多帧都看到更可信），平手时选转角最小的
            clusters.sort(key=lambda cl: (-len(cl), abs(sum(cl) / len(cl))))
            aim = sum(clusters[0]) / len(clusters[0])
            aim = (aim + 180) % 360 - 180
            await self._turn(aim)                       # 转回那个方位（世界角）
            again = await self._look_for(description)
            if again:                                   # 转完再看一眼微调
                off = self._offset_deg(again[0])
                if abs(off) > c.center_tol_deg:
                    await self._turn(off)
            msg += f"，已转回去对准（{aim:+.0f}°）"

        await self.announce(msg)
        return True, msg

    # ---------------- chat：闲聊 ----------------
    async def chat(self, question: str):
        """闲聊：交给对话模型（带人格和历史），把回答念出来。"""
        if self.chatter is None:
            raise RuntimeError("聊天模型没接上（chatter 为空）")
        ans = await asyncio.to_thread(self.chatter.reply, question)
        await self.announce(ans)
        return True, ans[:40]

    # ---------------- look：看一眼回答问题 ----------------
    async def look(self, question: str):
        """看一眼当前画面，念出答案，并把看到的物体框在画面上。"""
        if self.look_impl is None:
            raise RuntimeError("视觉接口没接上（look_impl 为空）")
        frame = await self._fresh_frame()
        if frame is None:
            raise RuntimeError("没有视频画面")
        t = time.monotonic()
        res = await asyncio.to_thread(self.look_impl, frame, question)
        dt = time.monotonic() - t
        if getattr(res, "targets", None):
            self.show_boxes([{"box": tg.box, "label": tg.label} for tg in res.targets])
        self.report("vision", f"{res.answer}（{dt:.1f}s）")
        await self.announce(res.answer)
        return True, res.answer[:120]
