"""Threshold, drift, and microphone fault injection. No live devices or cloud."""
import asyncio
import contextlib
import io
import math
import os
import time
import wave
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from body.leg_control import LegControl
from body import leg_control
from brain import asr, main
from brain.local_voice import QueryWindow
from tools.sim_voice_revision import PLACES


def hold():
    ref = dict(x=0., y=0., yaw=math.pi-.001, age=0.)
    origin = ref.copy(), ref.copy(), time.monotonic()
    sm = dict(state="FOLLOWING", vx=0., vy=0., vyaw=0.)
    p, o = ref.copy(), ref.copy()
    leg = LegControl(NS(nav=NS()), "10号点", {}, 0)
    leg.anchor, leg.held_state, leg.real = origin, "FOLLOWING", True
    leg.sample = lambda: (p, o, dict(stateMachine=sm, age=0.))
    with patch.dict(p, yaw=-math.pi+.001):
        leg.check_hold()
    with patch.object(leg_control.log, "error") as err:
        for stream, key, value, name in (
            (sm, "vx", .05, "控制线速度"), (sm, "vyaw", -.08, "控制角速度"),
            (p, "x", .025, "SLAM位移"), (o, "y", -.025, "里程计位移"),
            (p, "yaw", ref["yaw"]-.051, "SLAM航向"),
            (o, "yaw", ref["yaw"]+.051, "里程计航向")):
            with patch.dict(stream, {key:value}):
                try:
                    leg.check_hold()
                except RuntimeError as exc:
                    assert name in str(exc), exc
                    row = err.call_args.args
                    assert name in (row[0] % row[1:]) and "velocity" in row[-1]
                else:
                    raise AssertionError(name)
        for i in range(1, 26):
            p["x"] = .001*i
            try:
                leg.check_hold()
            except RuntimeError:
                assert i == 25
                break
        else:
            raise AssertionError("creeping body did not trip hold")
        assert leg.anchor is origin
    print("PASS velocity, yaw rate, SLAM and body position/yaw, wrap, 1 mm steps to 25 mm")


class End(BaseException):
    pass


def audio(moving):
    data = np.repeat([100]*12+[1499]*30+[2800]*18+[100]*60, 480).astype("<i2")
    ticks = iter(np.arange(0., 10., .03))
    rec = asr.Recorder("fake", silence_s=1.4, max_s=20)
    rec.local = True
    rec.in_motion = lambda: moving
    rec.playback_start = lambda: 1.26 if rec.meter[0] >= 1.26 else 0.
    with patch.dict(os.environ, A2_NEWMINE_VAD="1"), patch.object(asr.subprocess, "Popen") as proc, \
            patch.object(asr.time, "monotonic", side_effect=lambda: next(ticks)):
        proc.return_value.stdout = io.BytesIO(data.tobytes())
        wav = rec.record(False, False)
    with wave.open(io.BytesIO(wav)) as stream:
        peak = np.frombuffer(stream.readframes(stream.getnframes()), "<i2").max()
    assert rec.cut_for_playback == (not moving) and peak == (2800 if moving else 1499)
    print("PASS local pre-playback boundary, moving =", moving)


def listen():
    g = main.MicGuard()
    g.said("去十号点没成功")
    g.block(4)
    rec = NS(local=True, in_motion=lambda:rec.moving)
    segments = iter([
        (-1., False, True, "阿波罗去一号点"),
        (-1., False, True, "旁人的声音"),
        (.1, False, False, "阿波罗去二号点"),
        (.1, True, False, "别动"),
        (-.5, True, False, "停下来"),
        (-.4, False, False, "阿波罗继续"),
    ])
    def record(**kwargs):
        try:
            onset, rec.moving, rec.cut_for_playback, text = next(segments)
        except StopIteration:
            raise End()
        rec.onset = g.started + onset
        return text
    rec.record = record
    q, log = [], io.StringIO()
    transcribe = Mock(side_effect=lambda s:s)
    with contextlib.redirect_stdout(log):
        try:
            main.wake_thread(NS(call_soon_threadsafe=lambda f,x:f(x)), NS(put_nowait=q.append),
                             rec, NS(transcribe=transcribe), ["阿波罗"], QueryWindow(), g)
        except End:
            pass
    assert q == [("mic_retry","去一号点"),("mic_retry",None),("stop_only","别动"),
                 ("stop_only","停下来"),("mic_retry","继续")], q
    assert transcribe.call_count == 5 and "旁人的声音" not in log.getvalue()
    assert "ignored=playback_or_tail" in log.getvalue()
    print("PASS pre-TTS capture, ASR race, echo suppression, privacy, two stop events")


async def retry_is_not_a_command():
    robot = NS(state=dict(nav=dict(control="idle", places=PLACES, topology="lab_empty0",
               configured_map="lab_empty", localized=True, localization_map="lab_empty"),
               posture="standing"), connected=True, connect=AsyncMock(), close=AsyncMock(),
               call=AsyncMock(), cancel=AsyncMock(), say=AsyncMock(), display={}, pong_at=time.monotonic())
    args = NS(wake=True, local_wake=True, followup=False, wake_words="", no_mic=False,
              model="mock", chat_model="mock", mic="mock", max_record=20, silence=1.4,
              host="mock", port=0, dashboard=False, video="off", quiet=True, hfov=110)
    jobs = []
    async def inject(q):
        for event in (("local_wake","去三号点不对改去一号点"), ("mic_retry","确认执行"),
                      ("mic_retry","去一号点"), ("local_wake","确认执行"), ("eof","")):
            q.put_nowait(event)
            await asyncio.sleep(.04)
    def thread(target, args, daemon):
        return NS(start=lambda: jobs.append(asyncio.create_task(inject(args[1]))))
    log = io.StringIO()
    with patch.object(main,"OpenAI"), patch.object(main,"LocalASR"), \
            patch.object(main.config,"DASHSCOPE_API_KEY","test"), patch.object(main,"BodyClient",return_value=robot), \
            patch.object(main,"Planner") as pl, patch.object(main,"understand",new=AsyncMock()) as model, \
            patch.object(main,"threading",NS(Thread=thread)), contextlib.redirect_stdout(log):
        await asyncio.wait_for(main.amain(args), 4)
        await asyncio.gather(*jobs)
        assert "没有有效的待确认计划" in log.getvalue()
        pl.return_value.plan.assert_not_called()
        model.assert_not_called()
        robot.call.assert_not_called()
        robot.cancel.assert_not_called()
    print("PASS retry events cannot execute or confirm stale plans")


if __name__ == "__main__":
    hold()
    audio(False)
    audio(True)
    listen()
    asyncio.run(retry_is_not_a_command())
