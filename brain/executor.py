"""执行器：按顺序把计划里的工具逐个交给 body，任何一步失败就中止后续步骤。"""
import asyncio
import logging

from common.tools import describe
from common.route_plan import route_plan

from .behaviors import LOCAL_TOOLS
from .route_memory import RouteMemory

log = logging.getLogger("executor")


def failure_speech(desc, reason):
    if "初始化" in reason and "定位" in reason or "未定位" in reason or "定位未开启" in reason:
        return f"{desc}没成功，定位未就绪，请先初始化定位"
    if "回执通道断开" in reason or "连接断开" in reason:
        return f"{desc}没成功，连接异常，请检查"
    if "站稳" in reason or "站姿" in reason:
        return f"{desc}没成功，请先确认站稳"
    return f"{desc}没成功"


class Executor:
    def __init__(self, body, report=None, set_current=None, behaviors=None, guard=None, memory_path=None):
        self.memory = RouteMemory(memory_path)
        self.replacement = None
        self.body = body
        self.task = None
        self.navigation_started = False
        self.navigation_run = 0  # Display only. Survives idle and non-navigation tasks.
        self.steps = []
        self.index = 0
        self.control_pending = None
        self.tail_backup = None
        self.phase = ""
        self.active_tool = None
        self.route = False
        self.discard_tail = False
        self.behaviors = behaviors  # 可选：服务器端组合行为（find 等）
        self.guard = guard          # 可选：播报期间屏蔽麦克风的守卫
        # 可选：演示大屏的回调 report(kind, text) / set_current(text)
        self.report = report or (lambda kind, text: None)
        self.set_current = set_current or (lambda text: None)

    async def _wait_mic(self):
        """等播报屏蔽结束，保证「全部完成」出现时麦克风真的能听。"""
        if self.guard is None:
            return
        rest = self.guard.remaining()
        if rest > 0:
            await asyncio.sleep(rest)

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    async def start(self, steps, *, route=False):
        """开始执行新计划；如果旧计划还在跑，先打断（新指令优先）。"""
        await self.stop()
        self.replacement = None
        self.steps = list(steps)
        self.navigation_started = False
        self.tail_backup = None
        self.index = 0
        self.phase = ""
        self.control_pending = None
        self.route = route
        self.active_tool = None
        self.discard_tail = False
        self.task = asyncio.create_task(self._run(self.steps))

    def progress(self):
        if not self.running:
            return "当前没有执行中的任务"
        if not self.index:
            return "任务准备中"
        nav = self.body.state.get("nav") or {}
        if self.phase == "cancelled" or nav.get("control") == "cancelled":
            return "已取消续走，等待操作端处理"
        if self.route and len(self.memory.rows) >= self.index:
            return f"已处理{len(self.memory.rows)}步，正在反馈结果"
        label = describe(*self.steps[self.index-1])
        if self.replacement:
            label = "前往"+self.replacement
        paused = self.phase == "paused" or (not self.phase and nav.get("control") == "paused")
        prefix = "已暂停" if paused else "正在执行"
        if self.control_pending:
            prefix = "控制确认中"
        total = self.index if self.discard_tail else len(self.steps)
        msg = f"{prefix}，第{self.index}步，共{total}步，{label}"
        if self.index < total:
            msg += "，下一步"+describe(*self.steps[self.index])
        if self.route:
            for row in self.memory.rows:
                if row["skill"] == "survey" and row["args"].get("description","人") == "人":
                    k = row["count"]
                    msg += "，"+(row["place"] or "当前位置")+(
                        "人数未确认" if k is None else f"约{k}人" if k else "未检测到人")
        return msg

    def checkpoint(self, phase):
        if self.route:
            self.memory.write(phase=phase, index=self.index, completed=len(self.memory.rows),
                              replacement=self.replacement, discard_tail=self.discard_tail)

    def edit_can_resume(self):
        if self.tail_backup is None:
            return True
        key, _ = self.tail_backup
        nav = self.body.state.get("nav") or {}
        return (key == (self.task, self.index, nav.get("destination"), nav.get("topology"),
                        nav.get("configured_map")) and self._route_ready()
                and nav.get("control") == "paused"
                and all(n != "go_to" or a["place"] in (nav.get("places") or [])
                        for n, a in self.steps[self.index:]))

    def edit_tail(self, cmd):
        """Edit only steps after the held destination. No RPC and no implicit resume."""
        nav = self.body.state.get("nav") or {}
        if not (self.running and self.route and self.active_tool == "go_to"
                and not self.discard_tail and not self.control_pending
                and self.phase == "paused" and nav.get("control") == "paused"
                and self._route_ready() and nav.get("topology") == "lab_empty0"
                and nav.get("destination") == self.steps[self.index-1][1]["place"]):
            raise ValueError("仅能在组合导航已暂停时修改后续步骤")
        key = (self.task, self.index, nav["destination"], nav["topology"], nav.get("configured_map"))
        places = nav.get("places") or []
        if cmd == "放弃修改":
            if not self.tail_backup or self.tail_backup[0] != key:
                raise ValueError("没有可撤销的修改")
            tail = self.tail_backup[1]
            self.tail_backup = None
        else:
            if not cmd.startswith(("修改后续", "更改后续")):
                raise ValueError("无需确认修改，请核对大屏后单独说继续")
            suffix = cmd[4:].removeprefix("任务").removeprefix("步骤")
            if suffix == "到站结束":
                tail = []
            else:
                tail = route_plan("去"+nav["destination"]+"再"+suffix, places)[1:]
                if not tail or len(tail) + self.index > 8:
                    raise ValueError("请检查后续步骤，整条计划最多八步")
            if self.tail_backup is None:
                self.tail_backup = (key, self.steps[self.index:])
        self.steps[self.index:] = tail
        self.memory.write(phase="edit", index=self.index, remaining=tail)
        self.set_current(self.progress())
        desc = " → ".join(describe(n,a) for n,a in tail) or "结束"
        return f"仍去{nav['destination']}，到站后 {desc}。仍暂停，请核对后说阿波罗继续"

    def begin_control(self):
        token = (self.task, self.index, asyncio.Event())
        self.control_pending = token
        return token

    def end_control(self, token, intent, ok):
        if token is not self.control_pending or token[:2] != (self.task, self.index) or not self.running:
            token[2].set()
            return False
        self.control_pending = None
        token[2].set()
        if ok:
            action = intent["action"]
            if action != "pause":
                self.tail_backup = None
            self.phase = {"pause":"paused", "cancel":"cancelled", "release":"released"}.get(action,"running")
            if action == "replace":
                self.discard_tail = True
                self.replacement = intent["place"]
            self.checkpoint(action)
            self.set_current(self.progress())
        return True

    async def wait(self):
        # 用 asyncio.wait 而不是 gather：外层被取消时不会连带取消 self.task，
        # 这样随后的 stop() 还能看到它在运行，并通知 body 停下。
        if self.task:
            await asyncio.wait([self.task])

    async def stop(self):
        if not self.running:
            return
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.set_current("")
        await self.body.cancel()

    def ready(self):
        nav = self.body.state.get("nav") or {}
        return (nav.get("localized") and self.body.state.get("posture") == "standing"
                and getattr(self.body, "connected", True))

    def _route_ready(self):
        return self.ready() and getattr(self.body, "route_faults", 0) == self._faults

    async def _run(self, steps):
        if not self.route:
            return await self._steps(steps)
        self.memory.begin(steps)
        self._faults = getattr(self.body, "route_faults", 0)
        if self.behaviors:
            self.behaviors.route_guard = self._route_ready
        status = "任务中止"
        try:
            completed = await self._steps(steps)
            if self.phase in ("cancelled", "released"):
                status = "任务已取消"
            elif completed:
                status = "已换目标" if self.discard_tail else "任务完成"
        except asyncio.CancelledError:
            status = "任务已取消"
            raise
        except Exception as exc:
            log.exception("组合任务异常")
            self.report("error", str(exc))
        finally:
            if self.behaviors:
                self.behaviors.route_guard = None
            if len(self.memory.rows) < self.index:
                self.memory.add(self.index, *steps[self.index-1], False, status)
            summary = self.memory.finish(status)
            self.report("summary", summary)
            self.set_current("")
        if self.behaviors and any(n in ("survey","look","find") for n,a in steps):
            await self.behaviors.announce(summary)
        return status in ("任务完成", "已换目标")

    async def _steps(self, steps):
        self.index = 0
        # A confirmed edit can replace the unexecuted suffix while go_to is paused.
        while self.index < len(steps):
            n = len(steps)
            i = self.index + 1
            name, args = steps[i-1]
            if self.discard_tail:
                self.report("info", "已换目标，原计划剩余步骤已取消")
                break
            self.index = i
            if self.route:
                if not self._route_ready():
                    nav = self.body.state.get("nav") or {}
                    reason = ("定位未就绪，请先初始化定位" if not nav.get("localized")
                              else "定位、站姿或连接异常")
                    self.report("error", reason+"，已取消后续步骤")
                    self.memory.add(i, name, args, False, reason)
                    if self.behaviors:
                        await self.behaviors.announce("任务中止，"+reason)
                    self.set_current("")
                    return
            # One trace per command, even for a plan mixing patrol and waypoints.
            if name in ("go_to", "patrol", "reverse_patrol") and not self.navigation_started:
                self.navigation_run += 1
                self.navigation_started = True
            self.active_tool = name
            self.phase = ""
            self.checkpoint("started")
            desc = describe(name, args)
            print(f"  ▶ [{i}/{n}] {desc}", flush=True)
            self.report("say" if name == "speak" else "step", f"[{i}/{n}] {desc}")
            self.set_current(f"[{i}/{n}] {desc}")
            if self.route and name == "speak" and self.behaviors is not None:
                await self.behaviors.announce(args["text"])
                ok, msg = True, "已播报"
            elif self.behaviors is not None and name in LOCAL_TOOLS:
                ok, msg = await self.behaviors.run(name, args)
            else:
                ok, msg = await self.body.call(name, args)
                # A fast arrival must not advance the old tail before a switch ACK.
                if self.control_pending:
                    await self.control_pending[2].wait()
                if self.phase in ("cancelled", "released"):
                    return False
            n = len(steps)
            if self.route:
                if name == "go_to" and self.replacement:
                    args = {"place":self.replacement}
                k = getattr(self.behaviors,"last_count",None) if name == "survey" else None
                if ok and not self._route_ready():
                    ok, msg = False, "定位、连接或站姿异常"
                trace = getattr(self.behaviors, "survey_trace", None) if name == "survey" else None
                self.memory.add(i, name, args, ok, msg, k, trace)
                if name in ("survey","look","find") and self.memory.place:
                    msg = self.memory.place+"："+msg
            print(f"    {'✓' if ok else '✗'} {msg}", flush=True)
            if self.route and self.memory.rows[-1].get("uncertain"):
                self.report("info", msg)
            else:
                self.report("result" if ok else "error", msg)
            if not ok:
                if i < n:
                    print(f"  ⚠ 第 {i} 步失败，后面 {n - i} 步不执行了", flush=True)
                    self.report("error", f"第 {i} 步失败，后面 {n - i} 步不执行了")
                if self.behaviors is not None and msg != "被取消" and name != "find":  # find 自己会说
                    if "未确认导航停车" in msg:
                        await self.behaviors.announce(msg)
                    elif "初始化" in msg and "定位" in msg:
                        await self.behaviors.announce(failure_speech(desc, msg))
                    elif name in ("patrol", "reverse_patrol"):
                        await self.behaviors.announce(msg)
                    else:
                        await self.behaviors.announce(failure_speech(desc, msg))
                self.set_current("")
                return
            if name in ("go_to", "patrol", "reverse_patrol") and self.behaviors is not None:
                await self.behaviors.announce(msg)
        await self._wait_mic()
        if self.route and any(r.get("uncertain") for r in self.memory.rows):
            self.report("info", "执行结束，部分人数未确认")
            self.set_current("")
            return True
        print("  ✔ 全部完成", flush=True)
        self.report("result", "已完成新目标" if self.discard_tail else "全部完成")
        self.set_current("")
        return True
