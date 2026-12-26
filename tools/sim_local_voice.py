"""No network, hardware, stored recordings or external ASR. Run with PYTHONPATH=."""
import asyncio
import contextlib
import io
import os
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock, patch
import wave

import numpy as np
from brain import main, asr
from brain.local_voice import QueryWindow, route_local
from brain.route_memory import RouteMemory


def unit():
    now = [12.]
    default = QueryWindow(lambda:now[0])
    default.replied(default.disarm(), SimpleNamespace(remaining=lambda:0))
    assert not default.accepts(12.) and default.seconds_left() == 0
    window = QueryWindow(lambda:now[0], enabled=True)
    guard = main.MicGuard()
    route = lambda text,t=12.,m=False: route_local(
        text, t, m, guard, window, main.match_wake, main.short_stop)
    assert route("阿波罗") == ("local_wake", "")
    assert route("你好，阿波罗，请去五号点。") == ("local_wake","请去五号点")
    for text in ("三号去二号点", "菠萝继续", "别人说阿波罗去五号点", "啊", "停", "别动", "继续",
                 "你在一号点请定位", "阿波罗/damp", "阿波罗不要停", "阿波罗别停下来"):
        assert not route(text), text
    for text in ("停","别动","不要动","暂停","阿波罗，停下来","停，停下来"):
        assert route(text,m=True)[0] == "stop_only"
    assert route("不要停",m=True) is None and route("继续",m=True) is None
    guard.until = 13.
    assert not route("阿波罗去五号点")
    assert route("别动",m=True)[0] == "stop_only"
    guard.until = 0
    guard.said("请说阿波罗去五号点")
    assert not route("阿波罗去五号点")
    guard = main.MicGuard()
    ticket=window.disarm()
    window.replied(ticket,SimpleNamespace(remaining=lambda:2.))
    assert not window.accepts(13.9) and window.seconds_left() == 0
    now[0]=14.
    assert window.seconds_left()==10
    now[0]=35.  # a sentence that started before expiry is allowed to finish
    assert route("任务进度",23.99)[0]=="local_query" and window.seconds_left()==0
    assert not route("任务进度",24.) and not route("还剩多少电",35.)
    window.disarm()
    window.replied(ticket,guard)
    assert not window.accepts(35.)
    task=SimpleNamespace(memory=RouteMemory(), progress=lambda:"正在暂停")
    body=SimpleNamespace(display={"battery":[63,64]}, connected=True,pong_at=time.monotonic())
    for q in ("定位还在吗","你现在什么状态","任务进度","上次统计结果","上次四号点几个人","还剩多少电"):
        assert main.read_query(q,task,body), q
    for text in ("前进","去六号点","继续","解除定位","确认执行","任务进度，继续","今天天气",
                 "阿波罗","不要停","修改后续","请开启定位","一号点","任务进步"):
        assert not main.read_query(text,task,body), text
    body.pong_at=0
    assert "未确认" in main.read_query("还剩多少电",task,body)[1]
    print("PASS wake, echo, stop-only, reply time, onset, expiry, stale tickets, read-only queries")


def microphone():
    for moving in (True,False):
        ticks = iter(np.arange(0, 40, .03))
        with patch.dict(os.environ,A2_NEWMINE_VAD="1"), patch.object(asr.subprocess,"Popen") as proc, \
                patch.object(asr.time,"monotonic",side_effect=lambda: next(ticks)):
            proc.return_value.stdout=io.BytesIO(bytes(4*32000)+np.full(22*16000,1500,dtype="<i2").tobytes())
            rec=asr.Recorder("fake",silence_s=1.4,max_s=20)
            rec.local=True
            rec.in_motion=lambda:moving
            wav=rec.record(False,False)
            with wave.open(io.BytesIO(wav)) as f:
                duration=f.getnframes()/16000
            assert 3.94<rec.onset<4.1
            assert (2.4<duration<3.) if moving else (20<=duration<20.5)
    print("PASS quiet prefix discarded, stationary and moving limits independent of session")


class End(BaseException):
    pass


def listener():
    transcript=["闲聊内容不应入日志", "阿波罗，任务进度", "不要停", "别动", "继续", "阿波罗继续"]
    rec=Mock(local=True, onset=time.monotonic())
    rec.record.side_effect=[b"sim"]*len(transcript)+[End()]
    rec.in_motion.return_value=True
    transcriber=Mock()
    transcriber.transcribe.side_effect=transcript
    received=[]
    loop=SimpleNamespace(call_soon_threadsafe=lambda fn,e:fn(e))
    log=io.StringIO()
    with contextlib.redirect_stdout(log),patch.object(main.Transcriber,"transcribe") as cloud:
        try:
            main.wake_thread(loop,SimpleNamespace(put_nowait=received.append),rec,transcriber,
                             ["阿波罗"],QueryWindow(),main.MicGuard())
        except End:
            pass
        cloud.assert_not_called()
    assert received==[("local_wake","任务进度"),("stop_only","别动"),("local_wake","继续")],received
    assert transcript[0] not in log.getvalue()
    print("PASS real listener, idle transcript hidden, no cloud ASR")


async def integration():
    body=SimpleNamespace(state={"nav":{"control":"idle","localized":False},"posture":"standing"},
                         connected=True,connect=AsyncMock(),close=AsyncMock(),call=AsyncMock(),
                         say=AsyncMock(),display={"battery":[52,53]},pong_at=time.monotonic())
    args=SimpleNamespace(wake=True,local_wake=True,local_queries=True,followup=False,wake_words="",no_mic=False,
                         model="mock", chat_model="mock", mic="mock", max_record=20,silence=1.4,
                         host="mock",port=0,dashboard=False,video="off",quiet=True,hfov=110)
    # Deliver the same messages as the microphone, through the actual event loop.
    async def inject(queue,window,guard):
        for text in ("阿波罗", "嗯", "继续","解除定位","确认执行","去四号点","任务进度",
                     "还剩多少电","你现在什么状态","上次任务结果","退出对话","任务进度"):
            event=route_local(text,time.monotonic(),False,guard,window,main.match_wake,main.short_stop)
            if event:
                queue.put_nowait(event)
            await asyncio.sleep(.05 if text!="你现在什么状态" else .65)
        queue.put_nowait(("eof",""))
    def thread(target,args,daemon):
        assert target is main.wake_thread
        return SimpleNamespace(start=lambda: asyncio.create_task(inject(args[1],args[5],args[6])))
    with patch.object(main,"OpenAI") as client, patch.object(main,"Planner") as planner, \
         patch.object(main,"Transcriber") as cloud, patch.object(main,"LocalASR"), \
         patch.object(main,"BodyClient",return_value=body) as body_cls, \
         patch.object(main.config,"DASHSCOPE_API_KEY","test"), \
         patch.object(main,"threading",SimpleNamespace(Thread=thread)), \
         patch.object(QueryWindow,"replied",autospec=True,side_effect=QueryWindow.replied) as replied:
        await asyncio.wait_for(main.amain(args),5.)
        assert replied.call_count==5,replied.call_count
        body.call.assert_not_called()
        body.say.assert_not_called()
        nav = body.state["nav"]
        nav.update(places=["2号点"], topology="lab_empty0", localized=True, replace=True)
        resumed = asyncio.Event()
        actions = []

        async def call(name, params):
            actions.append(params.get("action",name))
            if name == "go_to":
                nav.update(control="running", destination="2号点", busy=True)
                await resumed.wait()
                nav.update(control="idle", busy=False)
                return True, "模拟到达"
            assert name == "leg_control"
            if params["action"] == "pause":
                nav.update(control="paused")
                return True, "模拟停稳"
            assert params["action"] == "resume"
            resumed.set()
            return True, "模拟继续"

        async def inject(queue,window,guard):
            for line in ("阿波罗去二号点","别动","任务进度","继续","去二号点","解除定位","阿波罗继续"):
                if line in ("继续","去二号点","解除定位","阿波罗继续"):
                    assert actions == ["go_to","pause"] and nav["control"]=="paused"
                event=route_local(line,time.monotonic(),nav["control"]=="running",
                                  guard,window,main.match_wake,main.short_stop)
                assert event
                if line=="任务进度":
                    assert event[0]=="local_query"
                queue.put_nowait(event)
                await asyncio.sleep(.08)
            queue.put_nowait(("eof",""))
        body.call.side_effect = call
        await asyncio.wait_for(main.amain(args),4.)
        assert actions == ["go_to","pause","resume"],actions
        print("PASS local wake -> stop without wake -> query -> ignore unaddressed actions -> explicit resume")
        planner.return_value.plan.assert_not_called()
        client.return_value.chat.completions.create.assert_not_called()
        cloud.assert_not_called()
        body_cls.reset_mock()
        with patch.object(main,"LocalASR",side_effect=FileNotFoundError("missing")):
            try:
                await main.amain(args)
            except FileNotFoundError:
                pass
            else:
                raise AssertionError("must not fall back to cloud")
            body_cls.assert_not_called()
            cloud.assert_not_called()
    print("PASS brain loop, read-only continuation, no planning or movement, missing model fails closed")


if __name__=="__main__":
    unit()
    microphone()
    listener()
    asyncio.run(integration())
