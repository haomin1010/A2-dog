"""Offline multi-location regression. No real camera, model requests or movement."""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from brain.behaviors import Behaviors
from brain.executor import Executor
from brain.route_memory import RouteMemory
from brain import vision
from common.route_plan import route_plan, validate_proposal

places = [f"{i}号点" for i in range(1, 15)]
steps = route_plan("去四号点和八号点分别统计人数", places)
assert [n for n,a in steps] == ["go_to","survey"]*2
assert route_plan("去4号点转一圈看看周围有几个人，再去8号点，再转一圈再看看有几个人",places) == steps
assert route_plan("分别去四号点和八号点统计人数，告诉我哪个位置的人更多",places) == steps
assert [n for n,a in route_plan("去四号点看看前方有什么，再去八号点找一下椅子，最后巡回一圈",places)] == [
    "go_to","look","go_to","find","patrol"]
assert validate_proposal("去4号点和8号点统计人数",places,steps)==steps
for bad in [steps[::-1], steps+[("move",{})], steps+[("patrol",{})], steps+[("turn",{})]]:
    try:
        validate_proposal("去4号点和8号点统计人数",places,bad)
    except ValueError:
        pass
    else:
        raise AssertionError(bad)

with patch.object(vision,"_ask",return_value=("unknown",.1)):
    try:
        vision.locate(None,"人")
    except RuntimeError:
        pass
    else:
        raise AssertionError("bad frame interpreted as zero")


class Body:
    def __init__(self):
        self.state = dict(posture="standing", nav=dict(localized=True))
        self.calls = []
        self.point = ""
        self.view = 0

    async def call(self,name,args):
        self.calls.append(name)
        if name=="go_to":
            self.point = args["place"]
            self.view = 0
        elif name=="turn":
            self.view += 1
        return True,name

    async def cancel(self):
        self.calls.append("cancel")


async def test(path):
    body = Body()
    b = Behaviors(body, None, None, quiet=True)
    b.cfg.hfov_deg = 110
    async def detect(desc):
        # One target crosses the 0/360 boundary; one extra target only at 8.
        observations = {0:-1,7:-44}
        if body.point == "8号点":
            observations.update({3:0,4:45})
        if body.view not in observations:
            return []
        cx = .5 + observations[body.view]/110
        return [SimpleNamespace(box=(cx-.01,.1,cx+.01,.9))]
    b._look_for = detect
    ex = Executor(body, behaviors=b, memory_path=path)
    await ex.start(steps,route=True)
    await ex.task
    assert body.calls == (["go_to"]+["turn"]*8)*2
    assert [row["count"] for row in ex.memory.rows]==[None,1,None,2],ex.memory.rows
    assert "8号点检测人数最多" in RouteMemory(path).last
    async def fail(desc):
        raise RuntimeError("没有视频画面")
    b._look_for = fail
    body.calls.clear()
    await ex.start(steps,route=True)
    await ex.task
    assert body.calls == ["go_to"] and "人数未确认" in ex.memory.last
    async def block(desc):
        await asyncio.sleep(10)
    b._look_for = block
    await ex.start(steps,route=True)
    await asyncio.sleep(.02)
    await ex.stop()
    assert body.calls[-1]=="cancel" and "已取消" in ex.memory.last
    print("PASS multi-point count, comparison, memory, missing frame and cancel")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(test(Path(tmp)/"routes.jsonl"))
