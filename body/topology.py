"""读取单层拓扑的目标位姿和固定巡航连边。"""
import hashlib
import json
import math
from pathlib import Path

from .nav import NavError, Places, pose_from_xyyaw


class TopologyPlaces(Places):
    def __init__(self, path):
        super().__init__(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._read_topology(data)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise NavError(f"无法加载拓扑 {self.path}：{exc}") from exc

    def _read_topology(self, data):
        maps = data["pcds"]
        if len(maps) != 1 or not maps[0] or Path(maps[0]).name != maps[0]:
            raise ValueError("拓扑必须对应一张定位地图")
        self.version = int(data["version"])
        vertices = data["vertices"]
        poses = {}
        self.node_radii = {}
        for key in sorted(vertices, key=int):
            point = vertices[key]
            if point["pcd"] != maps[0] or str(int(key)) != key or int(key) <= 0:
                raise ValueError(f"节点 {key} 的编号或地图有误")
            x, y, z = map(float, point["pos"])
            yaw = float(point["rpy"][2])
            radius = float(point.get("acc", 0.5))
            if not all(math.isfinite(v) for v in (x, y, z, yaw, radius)) or radius <= 0:
                raise ValueError(f"节点 {key} 的位姿或精度有误")
            name = f"{key}号点"
            poses[name] = pose_from_xyyaw(x, y, yaw, z)
            self.node_radii[name] = min(radius, 0.5)
        if not poses:
            raise ValueError("拓扑没有节点")

        self.edges = set()
        for edge in data["edges"].values():
            a, b = (f"{key}号点" for key in edge["v"])
            if a == b or a not in poses or b not in poses:
                raise ValueError(f"无效的连边 {a} → {b}")
            self.edges.add((a, b))
        self._data = {"map": maps[0], "places": poses}

    def load(self):
        return self._data

    def save(self, data):
        raise NavError("请在拓扑编辑器更新点位，随后重新启动 body")

    def verify_pcd(self, pcd):
        """拓扑节点和实测 SDK 点云必须属于同一坐标系。"""
        preview = self.path.resolve().parents[2] / "pcds" / self.map / "web.bin"
        try:
            content = Path(pcd).read_bytes()
            if not content or content != preview.read_bytes():
                raise NavError(f"原始 PCD 与拓扑关联的点云 {preview} 不一致")
            self.cloud_id = hashlib.sha256(content).hexdigest()
        except OSError as exc:
            raise NavError(f"无法核对原始 PCD 和拓扑点云：{exc}") from exc

    def patrol_route(self, reverse=False):
        """每一段须与拓扑里的端点顺序一致。"""
        last, close_loop = {
            ("lab2", "from_lab2"): (22, False),
            ("lab2", "test0"): (11, True),
            ("lab_empty", "lab_empty0"): (14, True),
        }.get((self.map, self.path.parent.name), (15, True))
        nodes = tuple(f"{i}号点" for i in range(1, last + 1))
        for name in nodes:
            if name not in self._data["places"]:
                raise NavError(f"巡航拓扑缺少{name}")
        route = (*nodes, nodes[0]) if close_loop else nodes
        if reverse:
            if not close_loop:
                raise NavError("当前路线不是闭环，不能逆向巡航")
            route = tuple(reversed(route))
        for a, b in zip(route, route[1:]):
            if (a, b) not in self.edges:
                raise NavError(f"巡航缺少连边 {a} → {b}，请检查单层拓扑")
        return route


def distance_to_edge(pose, start, target):
    dx, dy = target["x"] - start["x"], target["y"] - start["y"]
    x, y = pose["x"] - start["x"], pose["y"] - start["y"]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return math.hypot(x, y)
    t = max(0.0, min(1.0, (x * dx + y * dy) / length2))
    return math.hypot(x - t * dx, y - t * dy)
