"""Offline route retry and safety checks."""
import asyncio
import math
import tempfile
from pathlib import Path
from types import SimpleNamespace

from brain.behaviors import Behaviors
from brain.executor import Executor
from brain.route_memory import RouteMemory
from brain.survey import InvalidObservation, SurveyEvidence
from tools.sim_route_vision import Body, steps


def person(offset):
    x = .5 + offset / 110
    return SimpleNamespace(box=(x-.01, .1, x+.01, .9))


async def run(mode, path, point="4号点"):
    body = Body()
    pose = body.state["nav"]["pose"] = dict(yaw=0)
    b = Behaviors(body, None, None, quiet=True)
    b.cfg.hfov_deg = 110
    calls = []
    original = body.call

    async def call(name, args):
        if name == "turn":
            if mode == "turn" and body.view == 8:
                return False, "转向失败"
            sign = 1 if args["direction"] == "left" else -1
            pose["yaw"] += math.radians(sign * args["angle_deg"])
        else:
            calls.append(args["place"])
        return await original(name, args)

    async def detect(desc):
        i = body.view
        if body.point != point:
            return [person(45*i)] if i < 2 else []
        if i >= 8:
            if mode == "loss":
                body.state["nav"]["localized"] = False
            if mode == "transient":
                body.route_faults = 1
            return [person(0)] if mode == "confirm" else []
        if mode == "format" and i == 2:
            raise InvalidObservation("格式异常")
        return [person(0)] if i == 2 and mode not in ("empty", "format") else []

    body.call = call
    b._look_for = detect
    ex = Executor(body, behaviors=b, memory_path=path)
    await ex.start(steps, route=True)
    await ex.task
    summary = RouteMemory(path).last
    assert summary == ex.memory.last
    if mode in ("turn", "loss", "transient"):
        assert calls == ["4号点"] and "中止" in summary
        assert ex.memory.rows[-1]["ok"] is False
        return
    assert calls == ["4号点", "8号点"]
    row = ex.memory.rows[1 if point == "4号点" else 3]
    assert len(row["views"]) == (8 if mode == "empty" else 9)
    if mode == "unknown":
        assert row["count"] is row["ok"] is None
        assert point+"人数未确认" in summary and "约1人" in summary and "无法比较" in summary
    else:
        assert row["count"] == int(mode == "confirm"), summary


async def test(path):
    evidence = SurveyEvidence([])
    for angle in (179, -179):
        evidence.add(angle, [person(0), person(4)], 110)
    assert [len(g) for g in evidence.groups] == [2, 2]
    for mode in ("confirm", "unknown", "empty", "format", "loss", "transient", "turn"):
        await run(mode, path)
    await run("unknown", path, "8号点")
    print("PASS retry, partial results, empty, invalid view, yaw, loss and turn failure")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(test(Path(tmp) / "results.jsonl"))
