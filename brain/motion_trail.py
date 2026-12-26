"""Only the latest measured navigation trail. Lives in the dashboard process."""
import math


class MotionTrail:
    def __init__(self):
        self.layout = self.run = self.pending = None
        self.points, self.risks, self.buffer = [], [], []
        self.seed = self.last = None
        self.rev = 0

    def gap(self):
        self.seed = self.last = None

    def sample(self, layout, run, moving, pose, now):
        if self.layout != layout:
            self.__init__()
            self.layout = layout
        if self.pending != run:
            self.pending, self.buffer = run, []
            self.gap()
        if not moving or not pose or not run:
            self.gap()
            return
        xy = (round(pose["x"], 3), round(pose["y"], 3))
        if self.last and (now - self.last[1] > 1.5 or math.dist(xy, self.last[0]) > 1):
            self.gap()
        self.last = xy, now
        if self.seed is None:
            self.seed = xy
            return
        # A command, standing drift or a single jumped pose cannot replace a trail.
        if self.run != run:
            if math.dist(xy, self.seed) < .08:
                return
            self.run, self.points, self.risks = run, [self.seed], self.buffer
            self.buffer = []
        elif math.dist(xy, self.seed) < .025:
            return
        elif self.seed != self.points[-1]:
            # Do not bridge missing localization or a discontinuity with a straight line.
            if math.dist(self.seed, self.points[-1]) > .08:
                self.points.extend([None, self.seed])
        self.points.append(xy)
        self.seed = xy
        if len(self.points) > 1800:
            # Thin old samples, retaining both endpoints of every visible segment.
            self.points = [p for i, p in enumerate(self.points)
                           if i % 2 == 0 or i == len(self.points)-1 or p is None
                           or self.points[i-1] is None or self.points[i+1] is None]
            if len(self.points) > 1800:
                self.points = self.points[:2] + [None] + self.points[-1796:]
        self.rev += 1

    def risk(self, where):
        if not where or where["layout_id"] != self.layout or where["run"] != self.pending:
            return
        dest = self.risks if self.run == self.pending else self.buffer
        dest.append((where["x"], where["y"]))
        del dest[:-150]
        if dest is self.risks:
            self.rev += 1

    def snapshot(self, layout, active, known=None):
        if not layout or layout != self.layout:
            return None
        # Scope revisions to one map and run. Refreshes request a full snapshot.
        key = f"{layout}.{self.run}.{self.rev}"
        value = dict(key=key, run=self.run, active=bool(active and self.run and self.run == self.pending))
        if known != key:
            value.update(points=self.points, risks=self.risks)
        return value
