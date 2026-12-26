"""Offline task management regression, no hardware or cloud."""
import asyncio
import tempfile
from pathlib import Path
from brain.executor import Executor
from brain.route_memory import RouteMemory


class Body:
    def __init__(self):
        self.state = dict(posture="standing", nav=dict(localized=True))
        self.arrive = asyncio.Event()
        self.calls = []

    async def call(self, skill, args):
        self.calls.append(skill)
        await self.arrive.wait()
        return True, "已到达"

    async def cancel(self):
        pass


async def test(path):
    body = Body()
    ex = Executor(body, memory_path=path)
    steps = [("go_to", {"place":"4号点"}), ("wait", {"seconds":3})]
    await ex.start(steps, route=True)
    await asyncio.sleep(0)
    assert "4号点" in ex.progress() and "下一步" in ex.progress()
    pause = ex.begin_control()
    ex.end_control(pause, {"action":"pause"}, True)
    assert "已暂停" in ex.progress()
    ex.end_control(ex.begin_control(), {"action":"replace","place":"99号点"}, False)
    assert "已暂停" in ex.progress()
    switch = ex.begin_control()
    body.arrive.set()
    await asyncio.sleep(0)
    assert ex.running and not ex.memory.rows
    ex.end_control(switch, {"action":"replace","place":"6号点"}, True)
    assert "6号点" in ex.progress() and "下一步" not in ex.progress()
    await ex.task
    assert body.calls == ["go_to"] and ex.memory.rows[0]["place"] == "6号点"
    body.arrive.clear()
    await ex.start(steps, route=True)
    await asyncio.sleep(0)
    assert not ex.end_control(switch, {"action":"replace","place":"8号点"}, True)
    assert not ex.discard_tail
    for action in ("pause","resume"):
        ex.end_control(ex.begin_control(), {"action":action}, True)
    body.arrive.set()
    await ex.task
    assert body.calls == ["go_to","go_to","wait"]
    for k in (None, 0, 1):
        m = ex.memory
        m.begin(steps)
        m.add(1, "go_to", {"place":"8号点"}, True, "已到达")
        m.add(2, "survey", {}, True, "统计", k)
        m.finish("任务完成")
    ex.memory.begin(steps)
    recovered = RouteMemory(path)
    assert recovered.interrupted and recovered.last == ex.memory.last
    assert recovered.query("最近两次八号点有几个人") == "8号点最近一次约1人，前一次未检测到人"
    assert recovered.query("上次八号点有几个人") == "8号点最近一次约1人"
    assert recovered.query("去八号点") is None
    assert "5次" in recovered.query("今天执行了几次组合任务")
    for cmd in ("今天执行了几组几次组合任务","今天执行了几次执组合任务","今天进行了几次组合任务"):
        assert "5次" in recovered.query(cmd)
    assert recovered.query("今天执行了几次组合任务再去四号点") is None
    m.begin(steps)
    m.add(1,"go_to",steps[0][1],False,"定位异常")
    m.finish("任务中止")
    assert "定位异常" in RouteMemory(path).query("上次失败原因")
    body.arrive.clear()
    await ex.start(steps, route=True)
    await asyncio.sleep(0)
    nav = body.state["nav"]
    nav.update(control="paused", topology="lab_empty0", destination="4号点",
               places=["4号点","8号点"])
    ex.end_control(ex.begin_control(), {"action":"pause"}, True)
    before = list(body.calls)
    def reject(cmd):
        try:
            ex.edit_tail(cmd)
        except ValueError:
            return
        raise AssertionError(cmd)
    reject("修改后续去九十九号点")
    ex.edit_tail("修改后续到站结束")
    assert len(ex.steps) == 1
    ex.edit_tail("放弃修改")
    assert ex.steps == steps
    ex.edit_tail("修改后续去八号点")
    nav["destination"] = "8号点"
    assert not ex.edit_can_resume()
    reject("修改后续等两秒")
    nav["destination"] = "4号点"
    ex.edit_tail("修改后续任务等两秒再去八号点")
    reject("确认修改继续")
    assert ex.edit_can_resume()
    assert "定位异常" in RouteMemory(path).query("上次失败的原因")
    assert ex.steps[-1][1]["place"] == "8号点" and ex.steps[1][1]["seconds"] == 2
    assert body.calls == before
    ex.end_control(ex.begin_control(), {"action":"resume"}, True)
    body.arrive.set()
    await ex.task
    assert body.calls == before+["wait","go_to"]
    print("PASS ASR variants, failure lookup, edit, undo, stale edit and separate resume")
    print("PASS progress, pause, resume, stale ACK, reordered replacement, restart, history")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(test(Path(tmp)/"history.jsonl"))
