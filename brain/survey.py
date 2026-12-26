"""Circular bearing matching for a stationary sweep. No image retention."""


class InvalidObservation(RuntimeError):
    pass


def wrap(angle):
    return (angle + 180) % 360 - 180


class SurveyEvidence:
    def __init__(self, trace):
        self.trace = trace
        self.groups = []
        self.invalid = []

    def add(self, heading, targets, hfov, retry=False):
        view = dict(heading=heading, retry=retry, valid=targets is not None, detections=[])
        self.trace.append(view)
        if targets is None:
            self.invalid.append(heading)
            return
        if retry and self.invalid and abs(wrap(heading - self.invalid[0])) <= 18:
            self.invalid.pop(0)
        hits = view["detections"]
        for t in targets:
            angle = wrap(heading + ((t.box[0] + t.box[2]) / 2 - .5) * hfov)
            hits.append(dict(box=list(t.box), angle=angle))

        # Closest matches first. Never collapse two detections from the same view.
        pairs = []
        for j, group in enumerate(self.groups):
            center = sum(group) / len(group)
            for i, hit in enumerate(hits):
                offset = wrap(hit["angle"] - center)
                if abs(offset) <= 18:
                    pairs.append((abs(offset), i, j, center + offset))
        used = set()
        for _, i, j, angle in sorted(pairs):
            if j not in used and "group" not in hits[i]:
                self.groups[j].append(angle)
                hits[i]["group"] = j
                used.add(j)
        for hit in hits:
            if "group" not in hit:
                hit["group"] = len(self.groups)
                self.groups.append([hit["angle"]])

    def unresolved(self):
        return bool(self.invalid) or any(len(g) == 1 for g in self.groups)

    def retry_angle(self):
        if self.invalid:
            return self.invalid[0]
        return next(g[0] for g in self.groups if len(g) == 1)
