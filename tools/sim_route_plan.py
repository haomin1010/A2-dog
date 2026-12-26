"""Offline parser and ordered executor regression."""
import asyncio
from common.route_plan import route_plan
from brain.executor import Executor

places = [f"{i}号点" for i in range(1,15)]
for text, tools in [
        ("先去四号点，再去八号点", "go_to go_to"),
        ("先去4号点停5秒然后再去8号点", "go_to wait go_to"),
        ("去四号点，原地转一圈，再去八号点", "go_to turn go_to"),
        ("去四号点，播报已到达，然后等两秒，最后返回一号点", "go_to speak wait go_to")]:
    assert [n for n,a in route_plan(text,places)] == tools.split()
for text in ("去四号点别去八号点","不要去四号点","去四号点，停下来","去四号点再去十五号点",
             "去四号点等三十一秒","去四号点然后","去三号点转一圈再去零号点",
             "去四号点再去八号点吗","去四号点等几秒","去四号点" + "再去三号点"*8):
    try:
        route_plan(text, places)
    except ValueError:
        pass
    else:
        raise AssertionError(text)


class Fake:
    state = dict(posture="standing", nav=dict(localized=True))
    async def call(self, name, args):
        self.calls.append(name)
        return name != self.fail, name


async def run():
    body = Fake()
    ex = Executor(body)
    for failure in ("turn",None):
        body.calls, body.fail = [], failure
        await ex.start(route_plan("去四号点，转一圈，再去八号点", places), route=True)
        await ex.task
        assert body.calls == (["go_to","turn"] if failure else ["go_to","turn","go_to"])
    assert ex.navigation_run == 2  # Both plans started, multiple waypoints share one trace.
    for name, expected in [("patrol",3),("stand_up",3),("patrol",4)]:
        await ex.start([(name,{})])
        await ex.task
        assert ex.navigation_run == expected
        assert ex.navigation_started == (name == "patrol")
    await ex.start([("go_to",{"place":"4号点"}), ("patrol",{})])
    await ex.task
    assert ex.navigation_run == 5 and body.calls[-2:] == ["go_to", "patrol"]
    print("PASS route parser, executor order, failure and per-patrol trace IDs")


if __name__ == "__main__":
    asyncio.run(run())
