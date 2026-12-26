"""Bounded, optional telemetry for the dashboard. Never part of motion decisions."""
from collections import deque
import hashlib
import json
import math
import time

from .topology import TopologyPlaces


def finite(value):
    return type(value) in (int, float) and abs(value) < 1e7 and math.isfinite(value)


def layout(places):
    if not isinstance(places, TopologyPlaces):
        return None
    from .nav import quat_yaw
    nodes = []
    for name in places.names():
        _, p = places.find(name)
        nodes.append(dict(name=name, x=p['x'], y=p['y'], yaw=quat_yaw(p),
                          radius=places.node_radii[name]))
    data = dict(topology=places.path.parent.name, map=places.map, version=places.version,
                nodes=nodes, edges=sorted(places.edges), cloud=getattr(places, 'cloud_id', None))
    wire = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    data['id'] = hashlib.sha256(wire).hexdigest()[:24]
    return data


class DisplaySignals:
    """Runs on the asyncio WS/heartbeat loop, without I/O or SDK calls."""

    def __init__(self):
        self.battery = self.path = None
        self.alerts = deque(maxlen=8)
        self.seq = 0

    def ingest(self, msg, now):
        kind = msg.get('type')
        data = msg.get('data')
        if kind == 'collision' and msg.get('errorCode') == 423:
            self.seq += 1
            self.alerts.append((self.seq, now))
        if not isinstance(data, dict) or msg.get('errorCode') or msg.get('succeed') is False:
            return
        if kind == 'robot_data':
            def power(key):
                v = data.get(key)
                return round(v, 1) if finite(v) and 0 <= v <= 100 else None
            self.battery = now, [power('batteryPower'), power('batteryPowerSecondary')]
        if kind == 'realtime_trajectory':
            self.path = None
            points = data.get('trajectory')
            if not isinstance(points, list) or not 2 <= len(points) <= 10000:
                return
            samples = []
            size = min(96, len(points))
            for i in range(size):
                p = points[round(i * (len(points) - 1) / (size - 1))]
                if not isinstance(p, dict) or not all(finite(p.get(k)) for k in ('x', 'y')):
                    return
                samples.append([round(p['x'], 3), round(p['y'], 3)])
            self.path = now, samples

    def snapshot(self, skills, state):
        now = time.monotonic()
        result = {}
        if self.battery and now - self.battery[0] < 6:
            result['battery'] = self.battery[1]
        if state['nav'].get('localized'):
            leg = skills.leg
            if leg and leg.phase == 'running' and self.path and now - self.path[0] < 2.5:
                x, y = self.path[1][-1]
                if math.hypot(x - leg.target['x'], y - leg.target['y']) <= .5:
                    result['plan'] = self.path[1]
        result['alerts'] = [[i, round(now - t, 3)] for i,t in self.alerts if now - t < 2]
        return result
