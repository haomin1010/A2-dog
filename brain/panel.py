"""Read-only presentation of the brain's current state. No connections to the robot."""
from pathlib import Path
import json
import math
import time

from common.tools import describe
from .motion_trail import MotionTrail

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "brain" / "console"
DATA = ROOT / "data" / "console"
FILES = {name: UI / name for name in ('console.css', 'console.js', 'map.js', 'replay.js', 'bootstrap.js')}
FILES.update({name: ROOT / 'brain' / 'preview' / name for name in ('icons.js','panels.css','style.css')})
FILES['robot.png'] = DATA / 'a2.png'


def matching_map(body):
    meta = body.layout
    nav = body.state.get("nav") or {}
    if (meta and meta["id"] == body.display.get("layout_id")
            and meta["map"] == nav.get("configured_map")
            and meta["topology"] == nav.get("topology")):
        return meta
    return None


def cloud_layer(meta):
    key = meta.get("cloud")
    if not key or len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
        return None
    source = DATA / (key + ".json")
    try:
        if source.stat().st_size < 3000000:
            value = json.loads(source.read_text(encoding="utf-8"))
            if value["cloud"] == key:
                return value["points"]
    except (ValueError, TypeError, KeyError, OSError):
        pass
    return None


def plan(executor, nav):
    if not executor.running:
        return None
    steps = [describe(n,a) for n,a in executor.steps]
    if executor.discard_tail:
        steps = steps[:executor.index]
        if steps and executor.replacement:
            steps[-1] = "前往" + executor.replacement
    return dict(steps=steps, index=executor.index, tool=executor.active_tool,
                pending=bool(executor.control_pending), route=executor.route,
                editable=bool(executor.route and executor.active_tool == 'go_to'
                              and nav.get('control') == executor.phase == 'paused'
                              and nav.get('topology') == 'lab_empty0'
                              and not executor.discard_tail and not executor.control_pending),
                undo=bool(executor.tail_backup))


class Panel:
    def __init__(self, body, executor, recorder, guard):
        self.body, self.executor = body, executor
        self.recorder, self.guard = recorder, guard
        self.last_alert = 0
        self.window = None
        self.trail = MotionTrail()

    def voice(self, now):
        # Read the window without consuming it. Playback includes a timed echo guard.
        stage = getattr(self.recorder, "stage", "off")
        if stage in ("listening", "capturing") and now - self.recorder.meter[0] > 1:
            stage = "waiting"
        protected = self.guard.blocked()
        tail = protected and self.guard.remaining() <= self.guard.tail_s
        local = bool(getattr(self.recorder, "local", False))
        remaining = self.window.seconds_left() if local and self.window else 0
        return dict(stage=stage,
                    local=local, query_seconds=remaining,
                    guard=("tail" if tail else "speaking") if protected else None,
                    awake=bool(remaining) if local else bool(self.window and now < self.window.until),
                    quick=bool(getattr(self.recorder, "in_motion", lambda: False)()))

    def read(self, known_trail=None):
        body = self.body
        now = time.monotonic()
        age = now - body.pong_at if body.pong_at else None
        online = body.connected and age is not None and age < 1.
        state = dict(body.state) if online else {}
        nav = dict(state.get("nav") or {})
        pose = nav.get("pose")
        matching = not nav.get("configured_map") or nav.get("localization_map") == nav["configured_map"]
        if not (matching and nav.get("localized") and pose and pose.get("age", 99) + age < 1.5
                and all(isinstance(pose.get(k),(int,float)) and math.isfinite(pose[k]) for k in ("x","y","yaw"))):
            nav.update(localized=False, pose=None)
        state["nav"] = nav
        view = dict(body.display) if online else {}
        meta = matching_map(body) if online else None
        if not meta or not nav.get('localized'):
            view.pop("plan", None)
        level_at, rms = getattr(self.recorder, "meter", (0,0))
        level = round(min(1., rms / 3000), 3) if now - level_at < .5 else None
        return dict(body=state, online=online, mock=body.is_mock,
                    heartbeat=round(age,2) if age is not None else None,
                    layout_id=meta["id"] if meta else None, signals=view,
                    task=plan(self.executor, nav) if online else None,
                    navigation_run=getattr(self.executor, "navigation_run", 0),
                    trail=self.trail.snapshot(meta["id"] if meta else None,
                                              self.executor.running and self.executor.navigation_started
                                              and self.trail.run == self.executor.navigation_run, known_trail),
                    voice=self.voice(now), speaking=self.guard.blocked(), level=level)

    def sync(self, dashboard):
        # Keep collision notices even when no browser is polling. No guessed positions.
        now = time.monotonic()
        if not self.body.connected or not self.body.pong_at or now - self.body.pong_at >= 1.:
            self.trail.gap()
            return
        nav = self.body.state.get("nav") or {}
        meta = matching_map(self.body)
        run = getattr(self.executor, "navigation_run", 0)
        pose = nav.get("pose")
        if not (meta and pose and nav.get("localized") and nav.get("localization_map") == meta["map"]
                and 0 <= pose.get("age", 99) + now - self.body.pong_at < 1.5
                and all(isinstance(pose.get(k), (int,float)) and math.isfinite(pose[k])
                        for k in ("x","y","yaw"))):
            pose = None
        if meta:
            moving = (self.executor.running and self.executor.navigation_started and nav.get("busy")
                      and nav.get("control") in ("running", "replacing", "resuming", "stopping"))
            self.trail.sample(meta["id"], run, moving, pose, now)
        else:
            self.trail.gap()
        for seq, age in self.body.display.get("alerts", ()):
            if seq <= self.last_alert:
                continue
            self.last_alert = seq
            where = None
            if pose and age < .6 and pose["age"] < .6:
                where = dict(x=pose["x"], y=pose["y"], layout_id=meta["id"], run=run)
                if self.executor.running and nav.get("busy"):
                    self.trail.risk(where)
            dashboard.emit("collision", "423 · 机载规划报告碰撞风险", where=where)
