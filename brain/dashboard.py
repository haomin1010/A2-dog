"""演示大屏：狗眼实时画面（叠加目标框）+ 识别原话 / 规划步骤 / 执行结果 / 看图结果 + 狗的状态。

单独运行（只看画面）：
    python -m brain.dashboard                    # 有线直连 123 网段，直接收组播
    python -m brain.dashboard --video relay      # 走 WiFi，需要 PC2 上先运行 tools/video_relay.sh
挂在 brain 里（显示完整过程）：
    python -m brain.main --dashboard

在自己电脑上看（经跳板机端口转发）：
    ssh -NT -L 127.0.0.1:8080:127.0.0.1:8080 demo-host
    浏览器打开 http://localhost:8080

默认只监听 127.0.0.1（画面里有人，避免实验室网内其他人直接访问）；需要时 --bind 0.0.0.0。
"""
import argparse
import secrets
from pathlib import Path
import asyncio
import collections
import json
import logging
import threading
import time

from aiohttp import web

from .video import VideoSource
from .panel import FILES, UI, cloud_layer, matching_map

log = logging.getLogger("dashboard")

def _jd(obj):
    """带中文的 JSON 响应。"""
    return json.dumps(obj, ensure_ascii=False)


KIND_LABEL = {"summary": "汇总", "heard": "听到", "plan": "规划", "step": "执行", "result": "结果", "say": "狗说",
              "vision": "看图", "info": "信息", "error": "错误", "stop": "急停",
              "wake": "唤醒", "tool": "工具", "meaning": "理解"}


class Dashboard:
    def __init__(self, video: VideoSource = None, stream_width: int = 800, stream_fps: float = 12.0):
        self.video = video
        self.stream_width = stream_width
        self.stream_fps = stream_fps
        self._lock = threading.Lock()
        self._events = collections.deque(maxlen=200)
        self._seq = 0
        self._boxes = []          # [{"box": [x1,y1,x2,y2] 归一化 0~1, "label": str}]
        self._boxes_until = 0.0
        self.body_state = {}
        self.panel = None
        self.replay = None
        self.session = secrets.token_hex(16)
        self.current = ""         # 当前在做什么（大字显示）
        self.on_command = None    # callable(text: str)，由 main.py 注入
        self.on_look = None       # callable(q: str) -> (answer, targets)
        self.wake_words = []
        self.listening = False    # 是否在常驻监听（--wake）
        self.speaking = False     # 是否正在播报（此时麦克风被屏蔽）

    # ---------------- 给 brain 调用的接口（线程安全） ----------------
    def emit(self, kind: str, text: str, *, where=None):
        with self._lock:
            self._seq += 1
            self._events.append({"seq": self._seq, "t": time.strftime("%H:%M:%S"), "kind": kind,
                                 "label": KIND_LABEL.get(kind, kind), "text": text, "where": where})

    def set_current(self, text: str):
        self.current = text

    def show_boxes(self, boxes, ttl: float = 4.0):
        """boxes: [{"box": [x1,y1,x2,y2]（0~1 归一化）, "label": "穿红衣服的人"}]，显示 ttl 秒。"""
        with self._lock:
            self._boxes = list(boxes or [])
            self._boxes_until = time.monotonic() + ttl

    # ---------------- 画面 ----------------
    def _frame_jpeg(self):
        import cv2
        f, _ = self.video.latest() if self.video else (None, 0)
        if f is None:
            return None
        h, w = f.shape[:2]
        if self.stream_width and w > self.stream_width:
            f = cv2.resize(f, (self.stream_width, int(h * self.stream_width / w)))
            h, w = f.shape[:2]
        with self._lock:
            boxes = self._boxes if time.monotonic() < self._boxes_until else []
        for b in boxes:
            x1, y1, x2, y2 = b["box"]
            p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
            cv2.rectangle(f, p1, p2, (40, 40, 230), 3)
            label = b.get("label", "")
            if label:  # OpenCV 不支持中文，标签在网页上显示，这里只画序号
                cv2.putText(f, str(boxes.index(b) + 1), (p1[0] + 4, p1[1] + 26),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, (40, 40, 230), 2)
        ok, buf = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 75])
        return buf.tobytes() if ok else None

    # ---------------- HTTP ----------------
    async def _index(self, request):
        return web.FileResponse(UI / "index.html", headers={"Cache-Control":"no-store",
                                "X-Frame-Options":"DENY","Referrer-Policy":"no-referrer"})

    async def _file(self, request):
        path = FILES.get(request.match_info['name'])
        if not path or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control":"no-cache"})

    async def _map(self, request):
        meta = matching_map(self.panel.body) if self.panel else None
        if self.replay:
            meta = self.replay["layout"]
        if not meta or request.query.get('id') != meta['id']:
            raise web.HTTPConflict(text="地图未同步")
        points = await asyncio.to_thread(cloud_layer, meta)
        return web.json_response(dict(meta, points=points), dumps=_jd, headers={"Cache-Control":"no-store"})

    async def _replay(self, request):
        if self.replay is None:
            raise web.HTTPNotFound()
        return web.json_response(self.replay, dumps=_jd, headers={"Cache-Control":"no-store"})

    async def _stream(self, request):
        resp = web.StreamResponse(headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=frame", "Cache-Control": "no-cache"})
        await resp.prepare(request)
        period = 1.0 / self.stream_fps
        try:
            while True:
                t = time.monotonic()
                jpg = await asyncio.to_thread(self._frame_jpeg)
                if jpg:
                    await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                await asyncio.sleep(max(0.0, period - (time.monotonic() - t)) if jpg else 0.5)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        return resp

    async def _snap(self, request):
        jpg = await asyncio.to_thread(self.video.jpeg) if self.video else None
        if not jpg:
            return web.Response(status=503, text="暂无画面")
        return web.Response(body=jpg, content_type="image/jpeg")

    async def _state(self, request):
        try:
            since = int(request.query.get("since", 0))
        except ValueError:
            raise web.HTTPBadRequest()
        if request.query.get("session", self.session) != self.session:
            since = 0
        with self._lock:
            events = [e for e in self._events if e["seq"] > since]
            boxes = self._boxes if time.monotonic() < self._boxes_until else []
        known = request.query.get("trail") if request.query.get("session") == self.session else None
        snapshot = self.panel.read(known) if self.panel else {}
        if self.replay:
            snapshot["layout_id"] = self.replay["layout"]["id"]
        return web.json_response({
            "events": events, "current": self.current, "boxes": boxes,
            "video": self.video.status() if self.video else None, "body": self.body_state,
            "wake_words": self.wake_words,
            "listening": self.listening, "speaking": self.speaking,
            "session": self.session, "replay": self.replay is not None,
            "standby": self.replay is None and self.panel is None and not self.video and not self.on_command,
            "can_command": self.on_command is not None and self.replay is None,
            "can_look": self.on_look is not None and self.replay is None,
            "robot_image": FILES["robot.png"].is_file(), **snapshot,
        }, dumps=_jd, headers={"Cache-Control":"no-store"})

    def _guard(self, request):
        if self.replay is not None:
            raise web.HTTPForbidden(text="历史回放只读")
        if request.content_type != 'application/json':
            raise web.HTTPUnsupportedMediaType()
        if request.headers.get("Origin") not in (None, f"{request.scheme}://{request.host}"):
            raise web.HTTPForbidden(text="来源不一致")
        if request.headers.get("X-A2-Session", self.session) != self.session:
            raise web.HTTPConflict(text="页面已过期，请刷新")

    async def _cmd(self, request):
        self._guard(request)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "msg": "JSON 解析失败"}, status=400)
        text = data.get("text") if isinstance(data, dict) else None
        text = text.strip() if isinstance(text, str) else ""
        if len(text) > 180 or text in ("/q", "/quit"):
            return web.json_response({"ok":False, "msg":"不支持此网页指令"}, status=400)
        if self.panel and text not in ("/stop","/damp"):
            status = self.panel.read()
            if not status["online"]:
                raise web.HTTPConflict(text="机载心跳超时，指令未发送")
            if "layout_id" in data and data["layout_id"] != status["layout_id"]:
                raise web.HTTPConflict(text="地图已改变，未提交指令")
        if not text:
            return web.json_response({"ok": False, "msg": "命令为空"}, status=400)
        if self.on_command is None:
            return web.json_response({"ok": False, "msg": "未接入指令通道"}, status=503)
        self.on_command(text)
        return web.json_response({"ok": True, "queued":True})

    async def _look(self, request):
        self._guard(request)
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        q = str(data.get("q") or "前面有什么？").strip()[:240]
        if self.on_look is None:
            return web.json_response({"ok": False, "msg": "视觉未接入"},
                                     status=503, dumps=_jd)
        try:
            answer, targets = await asyncio.to_thread(self.on_look, q)
        except Exception as e:
            return web.json_response({"ok": False, "msg": str(e)}, status=500, dumps=_jd)
        self.emit("vision", answer)
        if targets:
            self.show_boxes([{"box": t.box, "label": t.label} for t in targets])
        return web.json_response({"ok": True, "answer": answer}, dumps=_jd)

    def app(self):
        a = web.Application()
        a.router.add_get("/", self._index)
        a.router.add_get("/ui/{name}", self._file)
        a.router.add_get("/api/map", self._map)
        a.router.add_get("/api/replay", self._replay)
        a.router.add_get("/stream", self._stream)
        a.router.add_get("/snap.jpg", self._snap)
        a.router.add_get("/api/state", self._state)
        a.router.add_post("/api/cmd", self._cmd)
        a.router.add_post("/api/look", self._look)
        return a

    async def start(self, host: str = "127.0.0.1", port: int = 8080):
        runner = web.AppRunner(self.app(), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        log.info("演示大屏 http://%s:%s", host, port)
        return runner


async def _amain(args):
    video = None if args.replay or args.video == "off" else VideoSource(args.video, args.iface_addr).start()
    dash = Dashboard(video)
    if args.replay:
        if args.bind != "127.0.0.1":
            raise ValueError("回放服务仅在本机运行")
        dash.replay = json.loads(Path(args.replay).read_text(encoding="utf-8"))
    else:
        dash.emit("info", "大屏已启动（仅画面模式）" if video else "主机待机，视频、监听和控制均未启用")
    await dash.start(args.bind, args.port)
    while True:
        await asyncio.sleep(3600)


def main():
    ap = argparse.ArgumentParser(description="A2 演示大屏（仅画面）")
    ap.add_argument("--video", default="multicast", choices=["multicast", "relay", "off"])
    ap.add_argument("--iface-addr", default="192.168.123.222")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--replay", help="只读历史回放 JSON，禁用视频、指令与问答")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
