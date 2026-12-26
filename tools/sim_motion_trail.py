"""Run with PYTHONPATH=. python tools/sim_motion_trail.py. No robot or network."""
from types import SimpleNamespace as NS
import time

from brain.panel import Panel
from brain.motion_trail import MotionTrail


def main():
    nav = dict(configured_map='m', localization_map='m', topology='t', busy=True, control='running')
    body = NS(layout=dict(id='a', map='m', topology='t'), display=dict(layout_id='a'),
              connected=True, state=dict(nav=nav), is_mock=True)
    ex = NS(running=True, navigation_started=True, navigation_run=1, steps=[], discard_tail=False, index=1,
            active_tool='patrol', control_pending=None, route=False, tail_backup=None)
    panel = Panel(body, ex, None, NS(blocked=lambda:False))
    events = []
    dash = NS(emit=lambda *a, **kw:events.append(kw))

    def tick(x, age=.03, alert=0):
        body.pong_at = time.monotonic()
        nav.update(pose=dict(x=x,y=0,yaw=0,age=age) if x is not None else None, localized=x is not None)
        body.display['alerts'] = [(alert,.03)] if alert else []
        panel.sync(dash)

    tick(0)
    tick(.035, alert=1)
    assert not panel.read()['trail']['points']
    tick(.095)
    tick(.25)
    first = panel.read()['trail']
    assert len(first['points']) == 3 and len(first['risks']) == 1
    assert 'points' not in panel.read(first['key'])['trail']
    nav['control'] = 'paused'
    tick(.26)
    assert panel.read()['trail'] == first
    nav['control'] = 'running'
    tick(.25)
    tick(.36)
    tick(None)
    tick(.42,age=2)
    tick(.78)
    tick(.89)
    second = panel.read()['trail']
    assert second['points'][-3:] == [None,(.78,0),(.89,0)]
    nav.update(control='idle',busy=False)
    ex.running = False
    tick(None)
    keep = panel.read()['trail']
    assert not keep['active'] and keep['key'] == second['key']
    body.connected = False
    tick(None)
    assert panel.read()['trail'] is None
    body.connected = True
    tick(9)  # Manual reposition and re-seed never join the track.
    assert panel.read()['trail'] == keep
    ex.running, ex.navigation_started = True, False
    assert panel.read()['trail'] == keep
    ex.navigation_started, ex.navigation_run = True, 2
    tick(9)
    assert panel.read()['trail'] == keep
    nav.update(control='running',busy=True)
    tick(9)
    tick(9.01,alert=2)
    assert panel.read()['trail'] == keep
    ex.navigation_run = 3  # Failed launch, keep both old line and old risks.
    tick(5)
    tick(7)  # jump alone is not a trail
    assert panel.read()['trail'] == keep
    tick(7.12,alert=3)
    new = panel.read()['trail']
    assert new['points'] == [(7,0),(7.12,0)] and new['risks'] == [(7.12,0)]
    assert len(events) == 3
    tick(7.01)
    ex.running = False
    tick(None)
    assert len(panel.read()['trail']['points']) == 3
    body.layout['id'] = body.display['layout_id'] = 'b'
    tick(8)
    assert not panel.read()['trail']['points'] and not panel.read()['trail']['risks']
    print('PASS motion handover, no browser, reload, pause, idle, re-seed, stale, map switch, 423 scope')
    track = MotionTrail()
    for i in range(6000):
        track.sample("z",1,True,dict(x=i/10,y=0),i/5)
    assert track.points[0] == (0,0) and track.points[-1] == (599.9,0) and len(track.points)<=1800
    print('PASS bounded trace preserves first and last measurements')


if __name__ == "__main__":
    main()
