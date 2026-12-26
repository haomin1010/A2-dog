"""Replay the PC2 pause decision offline. No DDS client or hardware access."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from body.nav import API_IS_LOCALIZED, API_PAUSE, API_TERMINATE, PcdSlamNav, SlamNav
from body.skills import Skills


class Replay(PcdSlamNav):
    def __init__(self, frames):
        SlamNav.__init__(self)
        self.frames = iter(frames)
        self.now = 10.0
        self.calls = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        end = self.now + seconds
        while self.pending is not None and self.pending[0] <= end:
            self.now, msg = self.pending
            self._on_info(msg)
            self.pending = next(self.frames, None)
        self.now = end

    def call(self, api_id, data=None, timeout=None):
        self.calls.append(api_id)
        if api_id == API_PAUSE:
            self.pending = next(self.frames, None)
            self.sleep(0.102)
        elif api_id == API_TERMINATE:
            self._on_info(ctrl("FINISHED"))
        elif api_id == API_IS_LOCALIZED:
            return {"data": {"isRelocation": False}}
        else:
            raise AssertionError(api_id)
        return {"succeed": True}


def ctrl(state="FOLLOWING", paused=False):
    return {"type": "ctrl_info", "data": {"stateMachine": {"state": state, "isPause": paused}}}


def check(label, frames, fallback):
    nav = Replay(frames)
    skills = Skills(None, nav=nav)
    with patch("body.nav.time", nav):
        asyncio.run(skills.nav_halt())
    expected = [API_PAUSE]
    if fallback:
        expected.extend([API_TERMINATE, API_IS_LOCALIZED])
    assert nav.calls == expected and not skills.nav_stop_unconfirmed, (label, nav.calls)
    print(label, nav.calls)


def replay(path):
    rows = sorted(map(json.loads, path.read_text().splitlines()), key=lambda row: row["t_ns"])
    requests = [row for row in rows if row["kind"] == "request"]
    pause = next(row for row in requests if row["data"]["api"] == API_PAUSE)
    stop = next(row for row in requests if row["data"]["api"] == API_TERMINATE
                and row["t_ns"] > pause["t_ns"])
    frames = [(10 + (row["t_ns"] - pause["t_ns"]) / 1e9, row["data"]) for row in rows
              if row["kind"] == "ctrl_info" and pause["t_ns"] <= row["t_ns"] < stop["t_ns"]]
    assert frames
    check("recorded 1201 to 1901 window", frames, True)


if __name__ == "__main__":
    check("confirmed", [(10.2, ctrl(paused=True))], False)
    check("no frames", [], True)
    check("late", [(11.6, ctrl(paused=True))], True)
    check("still moving", [(10.2, ctrl())], True)
    check("finished during pause", [(10.1, ctrl("FINISHED"))], False)
    check("brief pause overwritten", [(10.01, ctrl(paused=True)), (10.09, ctrl())], True)
    if len(sys.argv) > 1:
        replay(Path(sys.argv[1]))
