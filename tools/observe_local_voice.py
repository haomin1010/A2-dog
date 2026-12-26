"""Rehearse recognition without a robot client. No command handler or speech playback."""
import argparse
import asyncio
import os
import time
from types import SimpleNamespace

from aiohttp import web
from openai import OpenAI

from brain import config
from brain.asr import Recorder
from brain.dashboard import Dashboard
from brain.local_voice import LocalASR, QueryWindow, route_local
from brain.main import MicGuard, match_wake, short_stop, read_query, local_meaning
from brain.panel import Panel
from brain.route_memory import RouteMemory
from brain.voice_intent import Meaning, understand


class ListenOnly(Dashboard):
    def _guard(self, request):
        raise web.HTTPForbidden(text="只听测试不接受指令")


class Rehearsal(Panel):
    """Feed the real microphone state directly to the screen, without reading logs."""

    def __init__(self, dash, mic, client=None, *, moving=False, queries=False, preview=False):
        body = SimpleNamespace(layout=None, state={}, connected=False)
        mock = SimpleNamespace(memory=RouteMemory(), progress=lambda: "")
        super().__init__(body, mock, mic, MicGuard())
        mic.local = True
        mic.in_motion = lambda: moving
        self.client, self.dash = client, dash
        self.window = QueryWindow(enabled=queries)
        self.preview = preview
        self.pending = None
        self.turn = 0
        self.last = {}
        self.ignored = ""
        self.expires = 0.
        dash.panel = self
        dash.listening = True
        dash.wake_words = ["阿波罗"]

    def read(self, known_trail=None):
        now = time.monotonic()
        if now >= self.expires:
            self.ignored = ""
        stamp, rms = self.recorder.meter
        return dict(online=False, mic_test=True, signals={}, task=None, layout_id=None,
                    voice=self.voice(now), level=min(1., rms/3000) if now-stamp < .5 else 0,
                    recognition=self.last, semantic=bool(self.client),
                    preview_text=self.ignored)

    def emit(self, kind, message):
        self.dash.emit(kind, message)
        print(time.strftime("%H:%M:%S"), self.turn, kind, message, flush=True)

    def finish(self, turn, result):
        if turn != self.turn:
            return
        elapsed = round(1000 * (time.monotonic() - self.started))
        self.last.update(meaning=result.label, source=result.source, elapsed=elapsed,
                         pending=False, kind=result.kind)
        self.emit("meaning", f"{result.label} · {result.source} · {elapsed} ms")
        if result.kind == "query" or (result.kind == "wake" and self.window.enabled):
            self.window.replied(self.window.version, self.guard)

    async def resolve(self, turn, cmd):
        result = await understand(self.client, config.LLM_MODEL, cmd)
        self.finish(turn, result)

    def accept(self, raw, onset):
        moving = self.recorder.in_motion()
        event = route_local(raw, onset, moving, self.guard, self.window, match_wake, short_stop)
        if event is None:
            # In stationary mode show a short stop as a counterfactual, never
            # as a successful brake test. Other ambient speech never enters logs.
            if not moving and short_stop(raw):
                event = ("stationary_stop", raw)
            else:
                if self.preview and raw.strip():
                    self.ignored = raw.strip()[:160]
                    self.expires = time.monotonic()+6
                return
        kind, cmd = event
        if self.pending and not self.pending.done():
            self.pending.cancel()
            self.emit("info", "新指令已到，略过上一条语义结果")
        self.turn += 1
        self.ignored = ""
        self.started = time.monotonic()
        self.last = dict(heard=raw, pending=True, turn=self.turn)
        self.emit("heard", raw)
        self.window.disarm()
        if kind == "stationary_stop":
            result = Meaning("preview", "停车短句 · 静止模拟，仅运动中可免唤醒")
        elif kind == "stop_only":
            result = Meaning("stop", "运动中停车短句 · 仅模拟")
        elif kind == "end_queries":
            result = Meaning("end", "退出追问" if self.window.enabled else "连续追问已关闭")
        elif not cmd:
            result = Meaning("wake", "已唤醒，可追问" if self.window.enabled else
                             "只听到名字，请把阿波罗和需求连在一起说")
        else:
            query = read_query(cmd, self.executor, self.body)
            if kind == "local_query" and not query:
                result = Meaning("clarify", "追问只接受本地查询，请连说阿波罗和需求")
            else:
                result = local_meaning(cmd, query)
            if result is None:
                if self.client:
                    self.pending = asyncio.create_task(self.resolve(self.turn, cmd))
                    return
                result = Meaning("clarify", "未匹配本地规则，未启用云端语义")
        self.finish(self.turn, result)


async def listen(args, engine):
    video = client = None
    if args.semantic:
        if not config.DASHSCOPE_API_KEY:
            raise SystemExit("语义试验需要配置 DASHSCOPE_API_KEY")
        client = OpenAI(api_key=config.DASHSCOPE_API_KEY, base_url=config.DASHSCOPE_BASE_URL,
                        max_retries=0, timeout=5.)
    if args.dashboard and args.relay:
        from brain.video import VideoSource
        video = VideoSource("relay", "127.0.0.1").start()
    dash = ListenOnly(video)
    mic = Recorder(config.MIC_DEVICE, silence_s=1.4, max_s=20)
    test = Rehearsal(dash, mic, client, moving=args.moving, queries=args.local_queries,
                     preview=args.preview_unwoken and args.dashboard)
    runner = None
    try:
        if args.dashboard:
            runner = await dash.start("127.0.0.1", args.dash_port)
        test.emit("info", ("模拟运动" if args.moving else "原地只听") + " · 不执行、不播报、不连接控制端")
        test.emit("info", "请连说「阿波罗」和需求 · " + ("可用云端语义" if client else "只用本地规则"))
        while True:
            try:
                data = await asyncio.to_thread(mic.record, False, False)
                if data is None or mic.onset is None:
                    continue
                mic.stage = "transcribing"
                raw = await asyncio.to_thread(engine.transcribe, data)
                mic.stage = "listening"
                test.accept(raw, mic.onset)
            except Exception as exc:
                mic.stage = "error"
                test.emit("error", "收音或识别异常 · " + type(exc).__name__)
                await asyncio.sleep(2)
    finally:
        if test.pending:
            test.pending.cancel()
            await asyncio.gather(test.pending, return_exceptions=True)
        if runner:
            await runner.cleanup()
        if video:
            video.stop()
        if client:
            client.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mic-check", action="store_true", help="独占麦克风，需先结束原监听")
    ap.add_argument("--moving", action="store_true", help="模拟运动断句和停车词")
    ap.add_argument("--local-queries", action="store_true", help="开启十秒只读追问")
    ap.add_argument("--dashboard", action="store_true", help="只听大屏，限本机访问")
    ap.add_argument("--dash-port", type=int, default=8080)
    ap.add_argument("--relay", action="store_true", help="显示现有视频中继")
    ap.add_argument("--semantic", action="store_true", help="仅向已配置的语义模型提交已唤醒的待判断文本")
    ap.add_argument("--preview-unwoken", action="store_true", help="仅在测试页临时显示未唤醒转写六秒")
    args = ap.parse_args()
    engine = LocalASR()
    if not args.mic_check:
        print("本地模型就绪，未打开麦克风")
    else:
        os.environ["A2_NEWMINE_VAD"] = "1"
        try:
            asyncio.run(listen(args, engine))
        except KeyboardInterrupt:
            pass
