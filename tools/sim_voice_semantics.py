"""Offline voice tests. No microphone, robot, cloud calls or personal audio."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer
from brain import main
from brain.asr import Recorder
from brain.voice_intent import destination_draft, interpret, understand
from tools.observe_local_voice import ListenOnly, Rehearsal


def classify():
    assert main.local_meaning("你现在暂停了吗", None).kind == "query"
    assert main.local_meaning("暂停", None).kind == "direct"
    for name in ("battery", "status", "progress", "today", "last", "failure", "count"):
        result = interpret("上次四号点有多少个人", json.dumps(dict(intent=name)))
        assert result.kind == "query"
        reader = main.Executor(NS())
        assert main.read_query(result.query, reader, NS(connected=False)), result
    for name in ("resume", "release", "cancel", "seed", "pause", "patrol", "unknown"):
        assert interpret("示例", json.dumps(dict(intent=name))).kind == "clarify"
    for raw in ('{"intent":"go_to"}', '{"intent":"battery","text":"继续"}', '[]', 'null', 'not json'):
        try:
            interpret("示例", raw)
        except ValueError:
            continue
        raise AssertionError(raw)
    for text in ("不要去六号点", "去六号点再去七号点", "去八号点", "你去六号点了吗", "先去六号点"):
        assert not destination_draft(text, ["6号点"]), text
    assert destination_draft("帮我去一趟六号点", ["6号点"]) == [("go_to", {"place":"6号点"})]
    print("PASS closed response schema, local data readers, ambiguous controls, destination validation")


def cloud_reply(intent):
    client = Mock()
    message = NS(content=json.dumps(dict(intent=intent)), tool_calls=[])
    client.with_options.return_value.chat.completions.create.return_value = NS(
        choices=[NS(finish_reason="stop", message=message)])
    return client


async def view():
    client = cloud_reply("battery")
    api = client.with_options.return_value.chat.completions.create
    dash = ListenOnly(None)
    mic = Recorder("unused")
    session = Rehearsal(dash, mic, client, preview=True)
    async with TestClient(TestServer(dash.app(), host="127.0.0.1")) as http:
        async def state():
            return await (await http.get("/api/state")).json()
        for path in ("/api/look", "/api/cmd"):
            assert (await http.post(path, json={"text":"前进"})).status == 403
        s = await state()
        assert s["mic_test"] and not (s["can_command"] or s["can_look"] or s["online"])
        log = StringIO()
        with redirect_stdout(log):
            session.accept("阿波罗你现在什么状态", time.monotonic())
            session.accept("你现在还有多少电量", time.monotonic())
            session.accept("背景谈话", time.monotonic())
        s = await state()
        assert s["preview_text"] == "背景谈话" and "背景谈话" not in (str(s["events"]) + log.getvalue())
        assert not s["voice"]["awake"] and not s["voice"]["query_seconds"]
        assert s["recognition"]["meaning"] == "查询设备、任务和定位状态"
        session.expires = 0
        assert not (await state())["preview_text"]
        api.assert_not_called()
        session.accept("阿波罗，麻烦你看看还剩多少电量", time.monotonic())
        await session.pending
        s = await state()
        assert [e["kind"] for e in s["events"]] == ["heard","meaning"] * 2
        assert s["recognition"]["source"] == "大模型" and "电量" in s["recognition"]["meaning"]
        assert api.call_count == 1
        user = api.call_args.kwargs["messages"][1]
        assert user == {"role":"user", "content":"麻烦你看看还剩多少电量"}
        assert "tools" not in api.call_args.kwargs
        session.accept("阿波罗，先去四号点等两秒再去八号点", time.monotonic())
        assert "4号点" in session.last["meaning"] and "8号点" in session.last["meaning"]
        session.accept("继续", time.monotonic())
        assert "4号点" in session.last["meaning"]
        session.accept("别动", time.monotonic())
        assert session.last["kind"] == "preview"
        mic.in_motion = lambda: True
        session.accept("停下来", time.monotonic())
        assert session.last["kind"] == "stop"
        session.accept("不要停", time.monotonic())
        assert session.last["heard"] == "停下来" and api.call_count == 1
        old = session.turn
        session.finish(old-1, main.Meaning("query","过时回复"))
        assert session.last["kind"] == "stop"
    api.side_effect = TimeoutError
    assert (await understand(client, "test", "电量如何")).kind == "clarify"
    print("PASS test-only HTTP 403, wake boundary, original text, preview expiry, fast stop, stale result, timeout")


async def live_loop():
    # Exercise production dispatch with a slow classification and simulated navigation.
    nav = dict(control="idle", places=["2号点"], topology="lab_empty0", localized=True)
    body = NS(state={"nav":nav, "posture":"standing"}, connected=True, connect=AsyncMock(),
              close=AsyncMock(), call=AsyncMock(), cancel=AsyncMock(), say=AsyncMock(),
              display={"battery":[45,46]}, pong_at=time.monotonic())
    args = NS(wake=True, local_wake=True, followup=False, wake_words="", no_mic=False,
              model="mock", chat_model="mock", mic="mock", max_record=20, silence=1.4,
              host="mock", port=0, dashboard=False, video="off", quiet=True, hfov=110)
    started, paused, slow = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    async def control(tool, params):
        calls.append(params.get("action", tool))
        if tool == "go_to":
            nav.update(control="running", destination="2号点", busy=True)
            started.set()
            await asyncio.Event().wait()
        assert tool == "leg_control" and params["action"] == "pause"
        nav["control"] = "paused"
        paused.set()
        return True, "模拟停稳"

    async def model(client, model, cmd):
        if "电量" in cmd:
            return interpret(cmd, '{"intent":"battery"}')
        slow.set()
        try:
            await asyncio.sleep(20)
        except asyncio.CancelledError:
            return interpret("请去二号点", '{"intent":"goto"}')

    async def inject(queue, window, guard):
        def say(raw):
            event = main.route_local(raw, time.monotonic(), nav["control"]=="running",
                                     guard, window, main.match_wake, main.short_stop)
            if event:
                queue.put_nowait(event)
            return event
        say("阿波罗你现在还有多少电量")
        await asyncio.sleep(.05)
        assert not window.seconds_left() and not say("任务进度")
        say("阿波罗去二号点")
        await started.wait()
        say("阿波罗你做到哪一步啦")
        await slow.wait()
        say("别动")
        await asyncio.wait_for(paused.wait(), .5)
        await asyncio.sleep(.03)
        assert not window.seconds_left() and not say("继续")
        queue.put_nowait(("eof",""))

    def thread(target, args, daemon):
        return NS(start=lambda:asyncio.create_task(inject(args[1],args[5],args[6])))
    body.call.side_effect = control
    result = []
    def summary(*args):
        if args:
            result.append(args)
    with patch.object(main, "OpenAI"), patch.object(main, "Planner") as planner, \
         patch.object(main, "LocalASR"), patch.object(main, "BodyClient", return_value=body), \
         patch.object(main.config, "DASHSCOPE_API_KEY", "test"), patch.object(main, "understand", model), \
         patch.object(main, "threading", NS(Thread=thread)), \
         patch("brain.behaviors.Behaviors.announce", new=AsyncMock(side_effect=summary)):
        await asyncio.wait_for(main.amain(args), 3)
        assert calls == ["go_to","pause"], calls
        assert "45" in str(result) and "46" in str(result), result
        planner.return_value.plan.assert_not_called()
    print("PASS production loop reads both battery values; slow model cannot block pause or launch stale request")


async def test():
    classify()
    await view()
    await live_loop()


if __name__ == "__main__":
    asyncio.run(test())
