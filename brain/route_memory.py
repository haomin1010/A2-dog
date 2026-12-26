"""One record per route step, no images or audio."""
import json
import logging
import time
import uuid
import re
from datetime import date
from common.waypoints import numbered_place
from pathlib import Path


class RouteMemory:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.last = ""
        self.rows = []
        self.history = []
        self.last_failure = ""
        self.interrupted = False
        if self.path and self.path.exists():
            with self.path.open(encoding="utf8") as stream:
                sessions = {}
                for line in stream:
                    try:
                        record = json.loads(line)
                        key = record.get("id")
                        if not key:
                            continue
                        if record.get("plan"):
                            sessions[key] = []
                        if record.get("step") and record.get("skill") and key in sessions:
                            sessions[key].append(record)
                        if record.get("summary"):
                            self._remember(sessions.pop(key, []), record.get("time", 0), record["summary"])
                            self.last = record["summary"]
                    except ValueError:
                        continue
                self.interrupted = bool(sessions)

    def _remember(self, rows, stamp, summary):
        if summary.startswith("任务中止"):
            failed = next((r for r in reversed(rows) if r.get("ok") is False), None)
            self.last_failure = (f"最近中止在第{failed['step']}步，" + failed.get("message", "原因未记录")
                                 if failed else summary)
        counts = [(r.get("place"), r.get("count")) for r in rows
                  if r["skill"] == "survey" and r.get("args", {}).get("description", "人") == "人"]
        self.history.append((stamp, counts))

    def query(self, cmd):
        if cmd in ("上次失败原因", "上次失败的原因", "上次任务失败的原因", "上次任务为什么失败", "最近一次失败原因", "最近一次中止原因"):
            return self.last_failure or "没有记录到中止的组合任务"
        # ASR can repeat the measure word or insert a partial verb.
        if re.fullmatch(r"(?:请问|查一下|查询一下|帮我查一下)?今天(?:你|我们)?(?:一共|总共)?"
                        r"(?:(?:执行|进行|做|跑|完成)了?)?(?:几组)?(?:几|多少)(?:次|组|个)"
                        r"(?:执|的)?组合任务(?:了|呢|啊|吗)?", cmd):
            n = sum(date.fromtimestamp(t) == date.today() for t, _ in self.history)
            return f"今天已结束{n}次组合任务，含中止和取消"
        m = re.fullmatch(r"(上次|最近两次|上一次)(.+?号点)(?:有|看到|检测到|统计到)?(?:多少人|几个人|几人|的人数|人数)", cmd)
        if not m:
            return None
        place = numbered_place(m[2])
        if not place:
            return "请指定一个点位查询"
        limit = 2 if m[1] == "最近两次" else 1
        values = [k for _, counts in reversed(self.history)
                  for p, k in reversed(counts) if p == place][:limit]
        if not values:
            return place+"没有已结束的统计记录"
        def label(k):
            return "人数未确认" if k is None else (f"约{k}人" if k else "未检测到人")
        return place+"最近一次"+label(values[0])+(
            "，前一次"+label(values[1]) if len(values)>1 else "，仅有一次记录" if limit==2 else "")

    def write(self, **fields):
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf8") as stream:
                    print(json.dumps(dict(id=self.id, time=time.time(), **fields),
                                     ensure_ascii=False), file=stream)
            except OSError:
                logging.exception("任务结果写入失败")

    def begin(self, steps):
        self.id = uuid.uuid4().hex
        self.place = None
        self.rows = []
        self.write(plan=steps)

    def add(self, index, name, args, ok, message, count=None, trace=None):
        if ok and name == "go_to":
            self.place = args["place"]
        if ok and name in ("patrol", "reverse_patrol"):
            self.place = "1号点"
        row = dict(step=index, place=self.place, skill=name, args=args, ok=ok,
                   message=message, count=count if ok else None)
        if name == "survey":
            row["views"] = trace or []
            row["uncertain"] = bool(ok and count is None and args.get("description", "人") == "人")
            if row["uncertain"]:
                row["ok"] = None
        self.rows.append(row)
        self.write(**row)

    def finish(self, status):
        parts, people = [], []
        missing = False
        for row in self.rows:
            place = row["place"] or "当前位置"
            k = row["count"]
            if row["skill"] == "survey" and row["args"].get("description","人") == "人":
                if k is None:
                    missing = True
                    parts.append(place+"人数未确认")
                    if row["ok"] is False:
                        parts.append(row["message"])
                else:
                    people.append((place,k))
                    parts.append(f"{place}约{k}人" if k else place+"未检测到人")
            elif row["skill"] in ("look","find","survey"):
                parts.append(place+"，"+row["message"])
            elif not row["ok"] or row["skill"] != "go_to" or not any(
                    x["skill"] in ("survey","look","find") for x in self.rows):
                parts.append(row["message"])
        if missing and status == "任务完成":
            status = "执行结束"
            if people:
                parts.append("人数不全，无法比较")
        elif status == "任务完成" and len(people) > 1 and len({p for p,k in people}) == len(people):
            highest = max(k for p,k in people)
            leaders = [p for p,k in people if k == highest]
            parts.append("各点检测人数相同" if len(leaders)==len(people)
                         else "、".join(leaders)+"检测人数最多")
        self.last = "，".join([status]+parts)
        self._remember(self.rows, time.time(), self.last)
        self.write(summary=self.last)
        return self.last
