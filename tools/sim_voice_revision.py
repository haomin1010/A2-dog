"""Offline rehearsal of a correction within one utterance and a split at a long pause."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import time

from brain import main
from brain.voice_intent import draft_for_request, revision

PLACES = [f"{i}号点" for i in range(1,15)]
CASES = [
    ("麻烦你帮我去一号去一趟六号点", "6号点"),
    ("先去四号点呃不对请你直接去六号点", "6号点"),
    ("先去三号点再去七号时间呃不对你重新重新给你认务直接去四号点", "4号点"),
    ("先去3号点，再去7号点，呃不对，你重新给任务是直接去4号点。", "4号点"),
    ("先去3号点再去7号点，不对，直接去4号点", "4号点"),
    ("去三号点我说错了去八号点", "8号点"),
    ("去三号点改去八号点", "8号点"),
    ("撤销当前的一个命令，改去八号点", "8号点"),
]


def unit():
    for text, target in CASES:
        d = main.local_meaning(text,None)
        assert d and d.kind=="draft" and d.target==target, (text,d)
        assert draft_for_request(text, PLACES) == [("go_to", {"place":target})]
        assert not draft_for_request(text, [])
    for text in ("先去四号点等两秒再去八号点", "先去3号点再去7号点", "去四号点和八号点分别统计人数"):
        assert not revision(text)
        assert main.local_meaning(text,None).kind=="direct", text
    for bad in ("不要去三号点，不对，去六号点","去三号点不对别去六号点", "去三号点不对去六号点再去八号点",
                "如果去三号点不对就去六号点","去三号点不对去六号点吗","去三号点不对去六号点？",
                "去三号点不对去六号点不对去八号点", "刚才他说去三号点不对去四号点", "区一号点",
                "去三号点改去", "去三号点不对", "去一号点去六号点", "去三号点改去九十九号点"):
        assert not draft_for_request(bad, PLACES), bad
    for cancel in ("撤销当前的一个命令", "请撤销计划", "撤回上一条指令", "放弃待确认计划"):
        assert revision(cancel).kind == "withdraw", cancel
    assert main.local_meaning("别动",None).kind == "direct"
    assert main.local_meaning("取消任务",None).label == "取消任务"
    print("PASS corrections, intact multiple destinations, questions, negatives, withdrawal, stop")


async def loop(review):
    nav = dict(control="idle", places=PLACES, topology="lab_empty0", configured_map="lab_empty",
               localized=True, localization_map="lab_empty", busy=False)
    robot = NS(state={"nav":nav, "posture":"standing"}, connected=True, connect=AsyncMock(),
               close=AsyncMock(), call=AsyncMock(return_value=(True,"模拟到达")), cancel=AsyncMock(),
               say=AsyncMock(), display={"layout_id":"sample"}, pong_at=time.monotonic())
    args = NS(wake=True, local_wake=True, followup=False, wake_words="", no_mic=False,
              model="mock", chat_model="mock", mic="mock", max_record=20, silence=1.4,
              host="mock", port=0, dashboard=False, video="off", quiet=True, hfov=110,
              review_voice_routes=review)
    log = StringIO()
    tasks = []
    offset = 0
    now = time.monotonic

    async def inject(queue, window, guard):
        async def say(cmd):
            event = main.route_local("阿波罗"+cmd, now(), False, guard, window,
                                     main.match_wake, main.short_stop)
            assert event and event[0] == "local_wake"
            queue.put_nowait(event)
            await asyncio.sleep(.03)
        nonlocal offset
        try:
            if review:
                for first in ("去三号点","先去三号点再去七号点", "请开始巡航"):
                    await say(first)
                    assert "待确认" in log.getvalue().splitlines()[-1], first
                    robot.call.assert_not_called()
                    await say("撤销计划")
            await say(CASES[0][0])
            assert "待确认" in log.getvalue().splitlines()[-1]
            await say("撤销当前的一个命令")
            assert "已撤销" in log.getvalue()
            await say("确认执行")
            robot.call.assert_not_called()
            await say(CASES[1][0])
            await say("去四号点不对别去六号点")
            await say("确认执行")
            robot.call.assert_not_called()
            await say(CASES[2][0])
            offset += 31
            await say("确认执行")
            robot.call.assert_not_called()
            await say(CASES[2][0])
            robot.display["layout_id"] = "changed"
            await say("确认执行")
            robot.call.assert_not_called()
            await say(CASES[2][0])
            nav["localized"] = False
            await say("确认执行")
            robot.call.assert_not_called()
            nav["localized"] = True
            await say(CASES[2][0])
            assert "4号点" in log.getvalue().splitlines()[-1]
            robot.call.assert_not_called()
            await say("确认执行")
            robot.call.assert_awaited_once_with("go_to",{"place":"4号点"})
            await say("确认执行")
            robot.call.assert_awaited_once()
        finally:
            queue.put_nowait(("eof",""))

    def thread(target,args,daemon):
        return NS(start=lambda:tasks.append(asyncio.create_task(inject(args[1],args[5],args[6]))))
    clock = NS(monotonic=lambda:now()+offset, strftime=time.strftime)
    with patch.object(main,"OpenAI"),patch.object(main,"LocalASR"), \
         patch.object(main.config,"DASHSCOPE_API_KEY","test"),patch.object(main,"time",clock), \
         patch.object(main,"BodyClient",return_value=robot),patch.object(main,"Planner") as planner, \
         patch.object(main,"understand",new=AsyncMock()) as model, \
         patch.object(main,"threading",NS(Thread=thread)),redirect_stdout(log):
        await asyncio.wait_for(main.amain(args),4)
        await asyncio.gather(*tasks)
        planner.return_value.plan.assert_not_called()
        model.assert_not_called()
        robot.cancel.assert_not_called()
    print("PASS dispatch review=", review, "no calls before confirmation, 4 only once, no 3/7, stale plans denied")


if __name__ == "__main__":
    unit()
    asyncio.run(loop(False))
    asyncio.run(loop(True))
