"""自带 SLAM 导航（宇树行业级导航 slam_nav）封装，运行在 PC2 上。

接口摘要（细节见 docs/private/slam_nav.md，不进 git）：
    HTTP  POST http://<host>:18081/operate   {"api_id", "id", "data"} -> {"succeed", "errorCode", "info", "data"}
    WS    <host>:18082  rt/slam_info      pos_info（定位后约 5Hz）/ ctrl_info（约 5Hz）/ robot_data / collision …
    WS    <host>:18083  rt/slam_key_info  task_result（单次导航结果）/ control_request

我们只用：1004/1006 初始化定位、1106 位姿导航、1201 暂停、1901 终止（同时关闭定位）、1936 查询定位。

SlamNav：真机。HTTP 方法是同步阻塞的（skills 里用 asyncio.to_thread 调），状态由 start() 起的两个 WebSocket 协程更新。
PcdSlamNav：A2 的原始 PCD 定位和 1102 位姿导航用 DDS，状态走相同的 WebSocket。
MockNav：假导航，接口相同，按目标点匀速移动，用于 --mock 联调和 tools/sim_nav.py。

依赖：标准库 + websockets（PC2 系统 python 自带 12.0；只有 SlamNav.start() 才需要）。
"""
import asyncio
import itertools
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

from common.waypoints import match_place

log = logging.getLogger("nav")

MAP_ROOT = "/home/unitree/dist/files/pcds/"

API_LOCALIZE_AT = 1004
API_LOCALIZE_AUTO = 1006
API_GOTO_POSE = 1106
API_PAUSE = 1201
API_RESUME = 1202
API_TERMINATE = 1901
API_IS_LOCALIZED = 1936

# 指南里的错误码（只列我们会遇到的），用于给人看的失败原因
ERROR_TEXT = {
    1: "雷达断联", 3: "运控指令执行失败", 4: "获取当前位姿异常", 13: "控制器执行异常",
    14: "遥控器接管，导航被中断", 15: "被新任务或停止指令中断", 16: "数据不符合要求",
    103: "加载地图超时", 104: "定位初始化超时", 211: "路径规划失败", 302: "导航数据错误（起点或终点缺失）",
    420: "离障碍物太近", 421: "附近有障碍物", 422: "当前速度下有碰撞风险",
    501: "缺少 IMU 或雷达数据", 503: "定位漂移", 505: "点云太少", 507: "加载地图失败",
    508: "等待 IMU 或雷达数据超时", 509: "当前位置和地图匹配度低",
}


def err_text(code) -> str:
    try:
        code = int(code)
    except (TypeError, ValueError):
        return str(code)
    return f"{ERROR_TEXT.get(code, '错误')}（{code}）"


class NavError(RuntimeError):
    pass


class NavRejected(NavError):
    """导航服务收到了请求并明确返回失败（succeed=false）。区别于超时/断线这种"不知道送没送到"的情况。"""


# ---------------- 位姿工具 ----------------
def map_address(name: str) -> str:
    """地图名 -> 1004/1006 要的绝对路径（末尾必须带 /，最后一级目录名 = 地图名）。"""
    name = name.strip().strip("/")
    if not name or "/" in name:
        raise ValueError(f"地图名不合法: {name!r}")
    return MAP_ROOT + name + "/"


def quat_yaw(p: dict) -> float:
    w, x, y, z = (float(p.get(k, 0.0)) for k in ("q_w", "q_x", "q_y", "q_z"))
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def pose_from_xyyaw(x: float, y: float, yaw: float, z: float = 0.0) -> dict:
    return {"x": float(x), "y": float(y), "z": float(z),
            "q_x": 0.0, "q_y": 0.0, "q_z": math.sin(yaw / 2.0), "q_w": math.cos(yaw / 2.0)}


def target_pose(p: dict) -> dict:
    """只保留 1106 targetPose 需要的 7 个字段，并把四元数归一化。"""
    q = [float(p.get(k, 0.0)) for k in ("q_x", "q_y", "q_z", "q_w")]
    n = math.sqrt(sum(v * v for v in q)) or 1.0
    out = {k: float(p.get(k, 0.0)) for k in ("x", "y", "z")}
    out.update({k: v / n for k, v in zip(("q_x", "q_y", "q_z", "q_w"), q)})
    return out


def planar_dist(a: dict, b: dict) -> float:
    return math.hypot(float(a["x"]) - float(b["x"]), float(a["y"]) - float(b["y"]))


# ---------------- 地点表 ----------------
class Places:
    """地点表 data/places.json（PC2 本地，不进 git）。按文件修改时间缓存，标记新地点后不用重启 body。

        {"map": "lab_v1", "places": {"门口": {"x":…, "y":…, "z":…, "q_x":…, "q_y":…, "q_z":…, "q_w":…}}}
    """

    def __init__(self, path):
        self.path = Path(path)
        self._mtime = None
        self._data = {"map": "", "places": {}}

    def load(self) -> dict:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._mtime, self._data = None, {"map": "", "places": {}}
            return self._data
        if mtime != self._mtime:
            self._mtime = mtime   # 先记下：文件坏了也只报一次错，改好（mtime 变了）再重读
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                data.setdefault("map", "")
                data.setdefault("places", {})
                self._data = data
            except (OSError, ValueError) as e:
                log.error("地点表 %s 读取失败（沿用上次的内容）: %s", self.path, e)
        return self._data

    @property
    def map(self) -> str:
        return self.load().get("map", "")

    def names(self):
        return list(self.load()["places"])

    def find(self, name: str):
        """返回可用的地点名和位姿。"""
        places = self.load()["places"]
        name = match_place(name, places)
        return name, places.get(name)

    def save(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self._mtime = None


# ---------------- 真机 ----------------
class SlamNav:
    def __init__(self, host: str = "127.0.0.1", http_port: int = 18081, info_port: int = 18082,
                 key_port: int = 18083, http_timeout: float = 3.0):
        self.host = host
        self.url = f"http://{host}:{http_port}/operate"
        self.info_port, self.key_port = info_port, key_port
        self.http_timeout = http_timeout
        self._ids = itertools.count(int(time.time() * 1000))
        from .display import DisplaySignals
        self.display = DisplaySignals()
        self._lock = threading.Lock()
        self._pos = None        # pos_info.data（含 currentPose / pcdName / address）
        self._pos_t = 0.0
        self._pos_err = 0
        self._ctrl = None       # ctrl_info.data
        self._ctrl_t = 0.0
        self._collision = None  # (errorCode, info)
        self._collision_t = 0.0
        self.result_seq = 0     # 每收到一条 task_result 加 1
        self._result = None
        self.ws_ok = {info_port: False, key_port: False}
        self._tasks = []

    # ---- HTTP（同步）----
    def call(self, api_id: int, data: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        body = json.dumps({"api_id": api_id, "id": next(self._ids), "data": data or {}}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.http_timeout) as r:
                resp = json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise NavError(f"导航接口 {api_id} 调用失败: {e}") from e
        if not resp.get("succeed"):
            raise NavRejected(f"导航接口 {api_id} 返回失败: {err_text(resp.get('errorCode'))} {resp.get('info', '')}")
        return resp

    def is_localized(self) -> bool:
        data = self.call(API_IS_LOCALIZED).get("data")
        flag = data.get("isRelocation") if isinstance(data, dict) else None
        if not isinstance(flag, bool):
            raise NavError("1936 定位状态未确认")
        return flag

    def localize_auto(self, map_name: str):
        """1006：只给地图，系统自己找位置。狗必须站着且静止，直到定位成功。"""
        self.call(API_LOCALIZE_AUTO, {"address": map_address(map_name)}, timeout=60)

    def localize_at(self, map_name: str, pose: dict):
        """1004：给定初始位姿（指南推荐，比 1006 稳）。"""
        self.call(API_LOCALIZE_AT, dict(target_pose(pose), address=map_address(map_name)), timeout=60)

    def goto(self, pose: dict, mode: int = 1, speed: float = 0.3, gait: int = 0):
        """1106：位姿导航。mode 0 绕障 / 1 停障。指南建议目标离当前位置 ≤10m。"""
        self.call(API_GOTO_POSE, {"targetPose": target_pose(pose), "mode": int(mode),
                                  "speed": float(speed), "gait": int(gait)}, timeout=10)

    def pause(self):
        self.call(API_PAUSE, timeout=1.5)

    def resume(self):
        self.call(API_RESUME)

    def terminate(self):
        """1901：终止导航 + 关闭定位。之后要重新定位才能导航。"""
        self.call(API_TERMINATE, timeout=1.5)

    # ---- 状态 ----
    def pose(self) -> Optional[dict]:
        """仅使用有效的定位位姿 pos_info。"""
        with self._lock:
            if self._pos is not None and not self._pos_err:
                cp = dict(self._pos.get("currentPose") or {})
                if not all(isinstance(cp.get(k), (int, float)) and math.isfinite(cp[k]) for k in ("x", "y")):
                    return None
                try:
                    yaw = quat_yaw(cp)
                except (TypeError, ValueError):
                    return None
                if not math.isfinite(yaw):
                    return None
                cp.update(yaw=yaw, map=self._pos.get("pcdName", ""),
                          address=self._pos.get("address"),
                          age=time.monotonic() - self._pos_t, err=self._pos_err, src="pos_info")
                return cp
            return None

    def ctrl(self) -> Optional[dict]:
        with self._lock:
            if self._ctrl is None:
                return None
            return dict(self._ctrl, age=time.monotonic() - self._ctrl_t)

    def collision(self) -> Optional[dict]:
        with self._lock:
            if self._collision is None:
                return None
            code, info = self._collision
            return {"code": code, "info": info, "age": time.monotonic() - self._collision_t}

    def result_since(self, seq: int) -> Optional[dict]:
        with self._lock:
            return dict(self._result) if self.result_seq > seq and self._result else None

    # ---- WebSocket ----
    async def start(self):
        self._tasks = [asyncio.create_task(self._listen(self.info_port, self._on_info)),
                       asyncio.create_task(self._listen(self.key_port, self._on_key))]

    async def close(self):
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _listen(self, port, handler):
        import websockets
        url = f"ws://{self.host}:{port}"
        warned = False
        while True:
            try:
                # 服务端未必回 ping，关掉客户端心跳，免得 20s 后被误判断线
                async with websockets.connect(url, open_timeout=3, ping_interval=None, max_size=None) as ws:
                    self.ws_ok[port] = True
                    warned = False
                    log.info("已连接导航状态 %s", url)
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        handler(msg)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  断了就重连
                if not warned:
                    log.warning("导航状态 %s 断开/连不上：%s（每秒重试）", url, e)
                    warned = True
            finally:
                self.ws_ok[port] = False
            await asyncio.sleep(1.0)

    def _on_info(self, msg):
        t, now = msg.get("type"), time.monotonic()
        if t in ("robot_data", "realtime_trajectory", "collision"):
            self.display.ingest(msg, now)
        with self._lock:
            if t == "pos_info":
                self._pos, self._pos_t = msg.get("data") or {}, now
                self._pos_err = msg.get("errorCode", 0) or msg.get("succeed") is False
            elif t == "ctrl_info":
                self._ctrl, self._ctrl_t = dict(msg.get("data") or {}), now
                if msg.get("errorCode") or msg.get("succeed") is False:
                    self._ctrl["feedback_error"] = True
                if (self._ctrl.get("stateMachine") or {}).get("state") == "FINISHED" and not msg.get("errorCode"):
                    self._last_finished = (now, self._ctrl.get("targetPose"))
            elif t == "collision":
                self._collision, self._collision_t = (msg.get("errorCode", 0), msg.get("info", "")), now

    def finished_since(self, sent, target):
        # A newer ROTATION frame can replace FINISHED before goto returns.
        with self._lock:
            stamp, pose = getattr(self, "_last_finished", (0., None))
            return bool(stamp >= sent and pose and planar_dist(pose, target) < .03)

    def _on_key(self, msg):
        if msg.get("type") != "task_result":
            return
        data = dict(msg.get("data") or {})
        data["errorCode"] = msg.get("errorCode", 0)
        data["info"] = msg.get("info", "")
        with self._lock:
            self._result = data
            self.result_seq += 1
        log.info("导航结果: %s", data)


def idle_controller(ctrl):
    """A ready controller can remain ready across 1901 when no leg ever started."""
    if not ctrl or not 0 <= ctrl.get("age", 99) < .65 or ctrl.get("feedback_error"):
        return False
    sm = ctrl.get("stateMachine") or {}
    return (sm.get("isPause") is False and str(sm.get("state")).upper() in ("READY", "FINISHED")
            and all(isinstance(sm.get(k), (int, float)) for k in ("vx", "vy", "vyaw"))
            and math.hypot(sm["vx"], sm["vy"]) < .05 and abs(sm["vyaw"]) < .08)


class PcdSlamNav(SlamNav):
    """在 A2 上使用已验证的 PCD 定位和 DDS 位姿导航。"""

    def __init__(self, host, pcd, map_name):
        super().__init__(host)
        from unitree_sdk2py.rpc.client import Client

        self.pcd = Path(pcd).resolve(strict=True)
        self.map_name = map_name
        self._drive = Client("slam_operate")
        self._drive.SetTimeout(5.0)
        self._stop = Client("slam_operate")
        self._stop.SetTimeout(1.5)
        for api in (1804, 1102, API_RESUME):
            self._drive._RegistApi(api, 0)
        for api in (API_PAUSE, API_TERMINATE, API_IS_LOCALIZED):
            self._stop._RegistApi(api, 0)

    def call(self, api_id: int, data: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        client = self._stop if api_id in (API_PAUSE, API_TERMINATE, API_IS_LOCALIZED) else self._drive
        code, response = client._Call(api_id, json.dumps({"data": data or {}}))
        if code == 3203:
            raise NavRejected(f"DDS 接口 {api_id} 未实现（{code}）")
        try:
            result = json.loads(response)
        except (ValueError, TypeError) as exc:
            raise NavError(f"DDS 接口 {api_id} 回执异常（{code}）") from exc
        if isinstance(result, dict) and result.get("succeed") is False:
            raise NavRejected(f"DDS 接口 {api_id} 拒绝：{err_text(result.get('errorCode'))} {result.get('info', '')}")
        if code or not isinstance(result, dict) or result.get("succeed") is not True:
            raise NavError(f"DDS 接口 {api_id} 回执异常（{code}）")
        return result

    def pose(self):
        p = super().pose()
        if p is not None:
            addr = p.get("address")
            p["map"] = self.map_name if addr and Path(addr).resolve() == self.pcd else (addr or "未知地图")
        return p

    def localize_auto(self, map_name):
        raise NavError("请在已知节点停稳后，通过 SDK 1804 初始化 lab1 定位")

    def localize_at(self, map_name, pose):
        if map_name != self.map_name:
            raise NavError(f"当前配置的定位地图是「{self.map_name}」")
        with self._lock:
            self._pos = None
        self.call(1804, dict(target_pose(pose), address=str(self.pcd)))

    def goto(self, pose, mode=1, speed=0.3, gait=0):
        self.call(1102, {"targetPose": target_pose(pose), "mode": int(mode), "speed": float(speed)})

    def _confirm_stopped(self, sent_at, allow_pause):
        deadline = time.monotonic() + 1.25
        while time.monotonic() < deadline:
            with self._lock:
                fresh = (self._ctrl or {}) if self._ctrl_t >= sent_at else {}
                state = fresh.get("stateMachine") or {}
                if state.get("state") == "FINISHED" or (allow_pause and state.get("isPause") is True):
                    return
            time.sleep(0.05)
        raise NavError("PC2 未在新状态中确认导航已停止")

    def pause(self):
        sent_at = time.monotonic()
        self.call(API_PAUSE)
        self._confirm_stopped(sent_at, allow_pause=True)

    def terminate(self):
        self._terminate(idle_only=False)

    def terminate_idle(self):
        if not idle_controller(self.ctrl()):
            raise NavError("未确认导航空闲，未请求解除")
        self._terminate(idle_only=True)

    def _terminate(self, *, idle_only):
        sent_at = time.monotonic()
        self.call(API_TERMINATE, {"action": "stop_all"})
        if idle_only:
            # Require a new stationary ACK plus 1936. Never relax motion stop verification.
            deadline = time.monotonic() + 1.25
            while time.monotonic() < deadline:
                with self._lock:
                    sample = dict(self._ctrl, age=time.monotonic() - self._ctrl_t) if (
                        self._ctrl and self._ctrl_t > sent_at) else None
                if idle_controller(sample):
                    break
                time.sleep(.05)
            else:
                raise NavError("未确认解除后控制器空闲")
        else:
            self._confirm_stopped(sent_at, allow_pause=False)
        if self.is_localized():
            raise NavError("终止后 PC2 仍报告定位开启")
        with self._lock:
            self._pos = None


# ---------------- 假导航 ----------------
class MockNav:
    """接口与 SlamNav 相同。定位后按 speed 直线走向目标，再原地转到目标朝向，到达后发 task_result。

    测试钩子：block(True) 模拟被障碍挡住（停障）；calls 记录调用过的接口，供 tools/sim_nav.py 断言。
    """

    def __init__(self, speedup: float = 1.0, localize_delay: float = 0.5, goto_delay: float = 0.0):
        self.speedup = speedup
        self.localize_delay = localize_delay
        self.goto_delay = goto_delay      # 模拟 1106 请求在路上的时间（测"请求未返回时被取消"）
        self.reject_next = False          # 测试钩子：下一个 1106 被服务端明确拒绝
        self.drop_results = False         # 测试钩子：不发到点的 task_result（测 ctrl_info 兜底）
        self.calls = []
        self.ws_ok = {"mock": True, "key": True}
        self.result_seq = 0
        self._result = None
        self._lock = threading.Lock()
        self._x = self._y = self._yaw = 0.0
        self._localized_at = None
        self._map = ""
        self._target = None
        self._speed = 0.3
        self._paused = False
        self._blocked = False
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _log(self, name):
        self.calls.append(name)
        log.info("[mock nav] %s", name)

    def _localized(self):
        return self._localized_at is not None and time.monotonic() >= self._localized_at

    # ---- HTTP 同名方法 ----
    def is_localized(self):
        return self._localized()

    def localize_auto(self, map_name):
        map_address(map_name)
        self._log("localize_auto")
        with self._lock:
            self._map, self._localized_at = map_name, time.monotonic() + self.localize_delay

    def localize_at(self, map_name, pose):
        self.localize_auto(map_name)
        with self._lock:
            self._x, self._y, self._yaw = float(pose["x"]), float(pose["y"]), quat_yaw(pose)

    def goto(self, pose, mode=1, speed=0.3, gait=0):
        if not self._localized():
            raise NavRejected("导航接口 1106 返回失败: 未定位")
        self._log("goto")
        if self.reject_next:
            self.reject_next = False
            raise NavRejected("导航接口 1106 返回失败: 路径规划失败（211）")
        if self.goto_delay:
            time.sleep(self.goto_delay)   # 请求"在路上"：这期间到的 pause 会先于 goto 生效
        with self._lock:
            if self._target is not None:       # 和真机一致：新任务顶替旧任务，旧任务报 15
                self._push_result(False, 15)
            self._target = target_pose(pose)
            self._speed, self._paused = float(speed), False

    def pause(self):
        self._log("pause")
        with self._lock:
            self._paused = True

    def resume(self):
        self._log("resume")
        with self._lock:
            self._paused = False

    def terminate_idle(self):
        self.terminate()

    def terminate(self):
        self._log("terminate")
        with self._lock:
            if self._target is not None:
                self._push_result(False, 15)
            self._target, self._paused, self._localized_at = None, False, None

    def block(self, on: bool = True):
        self._blocked = on

    def fail(self, code: int = 14):
        """模拟导航被中断（默认 14 = 遥控器接管）。"""
        with self._lock:
            if self._target is not None:
                self._target = None
                self._push_result(False, code)

    # ---- 状态 ----
    def pose(self):
        if not self._localized():
            return None
        with self._lock:
            p = pose_from_xyyaw(self._x, self._y, self._yaw)
            p.update(yaw=self._yaw, map=self._map, age=0.0, err=0, src="mock")
            return p

    def ctrl(self):
        with self._lock:
            return {"is_arrived": self._target is None, "age": 0.0,
                    "obsInfo": {"state": self._blocked and self._target is not None, "time": 0.0},
                    "stateMachine": {"isPause": self._paused, "state": "follow" if self._target else "ready",
                                     "vx": 0., "vy": 0., "vyaw": 0.}}

    def collision(self):
        return {"code": 420, "info": "mock obstacle", "age": 0.0} if self._blocked else None

    def result_since(self, seq):
        with self._lock:
            return dict(self._result) if self.result_seq > seq and self._result else None

    async def start(self):
        pass

    async def close(self):
        self._running = False

    # ---- 仿真 ----
    def _push_result(self, arrived: bool, code: int = 0):
        if arrived and self.drop_results:
            return
        self._result = {"is_arrived": arrived, "errorCode": code, "info": ""}
        self.result_seq += 1

    def _loop(self):
        dt = 0.05
        while self._running:
            time.sleep(dt)
            with self._lock:
                tg = self._target
                if tg is None or self._paused or self._blocked or not self._localized():
                    continue
                dx, dy = tg["x"] - self._x, tg["y"] - self._y
                d = math.hypot(dx, dy)
                step = self._speed * self.speedup * dt
                if d > 0.02:
                    k = min(1.0, step / d)
                    self._x += dx * k
                    self._y += dy * k
                    self._yaw = math.atan2(dy, dx)
                    continue
                dyaw = math.atan2(math.sin(quat_yaw(tg) - self._yaw), math.cos(quat_yaw(tg) - self._yaw))
                turn = 0.6 * self.speedup * dt
                if abs(dyaw) > turn:
                    self._yaw += math.copysign(turn, dyaw)
                    continue
                self._yaw = quat_yaw(tg)
                self._target = None
                self._push_result(True, 0)


def describe_nav(nav) -> Dict[str, object]:
    """给 pong 状态用的导航摘要。"""
    if nav is None:
        return {"enabled": False}
    p = nav.pose()
    return {"enabled": True, "localized": bool(p and p["age"] < 2.0),
            "localization_map": p.get("map") if p else None,
            "pose": None if p is None else {"x": round(p["x"], 2), "y": round(p["y"], 2),
                                            "yaw": round(p["yaw"], 2), "age": round(p["age"], 1)}}
