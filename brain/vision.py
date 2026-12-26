"""视觉理解接口（阶段二 A 线）。

★ 接口约定（B 线 find / 大屏只依赖这两个函数，改实现不要改签名）：

    look(image, question) -> LookResult
        回答关于画面的问题。例："前面有几个人？""门开着吗？"
    locate(image, description) -> list[Target]
        找出画面里所有符合描述的目标，按置信度从高到低。没找到返回 []。
        例：locate(img, "穿红衣服的人")

    image：BGR ndarray（OpenCV 格式，来自 brain.video.VideoSource）
    Target.box：归一化坐标 [x1, y1, x2, y2]，范围 0~1，左上角为原点

当前是 B 线写的**最简基线**（qwen3.5-flash + 简单提示词 + 宽松 JSON 解析），只为让 find 能先联调。
A 线（学弟）的任务是在这个接口下把它做好：建测试集、对比模型、优化提示词、评测准确率/延迟/费用。
任务说明见 docs/phase2_vision_task.md。
"""
import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional

import cv2
import numpy as np
from openai import OpenAI

from . import config

DEFAULT_MODEL = "qwen3.5-omni-flash"
SEND_WIDTH = 1280  # 上传前缩放到的宽度（960 下颜色/细节不够，误判多；1280 实测更好）

# ---- A 线实测（2026-11-25）----
# 20 张合成基准（真实背景贴色块，GT 精确）+ 9 张真实人像人工标框，均在 SEND_WIDTH=960 下：
#   qwen3.5-flash       平均 IoU 0.948，P50 2.24s，923 token   ← 精度最好，最慢
#   qwen3.5-omni-flash  平均 IoU 0.914，P50 0.62s，754 token   ← 快 3.6 倍，精度够用
#   qwen3-vl-plus       平均 IoU 0.974（@1920），P50 1.79s，2284 token
# find() 转一圈最多调用 8 次视觉，延迟会累积（2.24s→约 18s，0.62s→约 5s）。
# 对比可用：bash tools/start_brain_screen.sh --vision-model qwen3.5-omni-flash


@dataclass
class Target:
    box: List[float]          # [x1, y1, x2, y2]，0~1
    label: str = ""
    score: float = 1.0


@dataclass
class LookResult:
    answer: str
    targets: List[Target] = field(default_factory=list)
    latency: float = 0.0
    raw: str = ""


_client: Optional[OpenAI] = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=config.DASHSCOPE_API_KEY, base_url=config.DASHSCOPE_BASE_URL, timeout=30)
    return _client


def _to_data_url(image: np.ndarray) -> str:
    h, w = image.shape[:2]
    if w > SEND_WIDTH:
        image = cv2.resize(image, (SEND_WIDTH, int(h * SEND_WIDTH / w)))
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return "data:image/jpeg;base64," + base64.b64encode(buf).decode()


def _ask(image: np.ndarray, prompt: str, model: str):
    t = time.monotonic()
    r = _get_client().chat.completions.create(
        model=model, temperature=0, extra_body={"enable_thinking": False},
        messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": _to_data_url(image)}},
            {"type": "text", "text": prompt}]}])
    return (r.choices[0].message.content or "").strip(), time.monotonic() - t


def _parse_json(text: str):
    """宽松解析：去掉 ```json 包裹，取第一个 {...} 或 [...]。"""
    text = re.sub(r"```(?:json)?", "", text)
    m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _boxes_from(obj) -> List[Target]:
    """兼容 {"targets":[...]} / {"people":[...]} / [...]；字段 bbox / bbox_2d；坐标 0~1000。"""
    items = obj if isinstance(obj, list) else next(
        (v for v in (obj or {}).values() if isinstance(v, list)), [])
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        b = it.get("bbox") or it.get("bbox_2d") or it.get("box")
        if not (isinstance(b, list) and len(b) == 4):
            continue
        try:
            vals = [float(v) for v in b]
        except (TypeError, ValueError):
            continue
        # A 线实测：Qwen 系给 0~1000 相对坐标；个别模型/版本会直接给 0~1，这里自适应
        scale = 1.0 if max(vals) <= 1.5 else 1000.0
        x1, y1, x2, y2 = (min(max(v / scale, 0.0), 1.0) for v in vals)
        if x2 > x1 and y2 > y1:
            out.append(Target([x1, y1, x2, y2], str(it.get("label") or it.get("desc") or ""),
                              float(it.get("score", 1.0))))
    return out


def look(image: np.ndarray, question: str, model: str = DEFAULT_MODEL) -> LookResult:
    prompt = (
        f"你是机器狗的眼睛，这是它前方相机的画面（广角、机位很低，室内可能偏暗）。请回答：{question}\n"
        "回答要求：\n"
        "1) 用一两句中文，按这几方面**逐项**说清楚（画面里没有的也要写「无」）："
        "桌椅家具 / 门和窗 / 地面上的东西（地垫、纸箱、线缆）/ 人（几个人、在做什么）/ 其他显眼物体。\n"
        "2) 同类物体必须**全部**列出，不要只挑一两个（例如有两扇门就都要提到）。\n"
        "3) 回答后另起一行输出 JSON，把画面中能定位的物体都放进去（最多 8 个，按显著程度排序）：\n"
        '{"targets": [{"label": "名称", "bbox": [x1,y1,x2,y2]}]}\n'
        "bbox 为 0~1000 的相对坐标；没有可定位物体就输出 {\"targets\": []}。"
    )
    raw, dt = _ask(image, prompt, model)
    answer = re.split(r"```|\{", raw, maxsplit=1)[0].strip() or raw
    return LookResult(answer=answer, targets=_boxes_from(_parse_json(raw)), latency=dt, raw=raw)


def locate(image: np.ndarray, description: str, model: str = DEFAULT_MODEL) -> List[Target]:
    prompt = (
        f"这是机器狗前方相机的画面（广角、机位很低）。找出画面中**明显符合**描述的目标：「{description}」。\n"
        "严格性要求（非常重要）：\n"
        "1) 颜色/材质描述指目标的**大块主体**；小块点缀、logo、袖口、领口、肩部拼色、阴影**都不算**。\n"
        "   例：描述「黑色上衣的人」→ 只有上衣主体是黑色才算；浅色羽绒服带黑色肩部拼色**不算**。\n"
        "2) 宁可漏报，不要误报。画面里没有明显符合的目标时，必须输出 {\"targets\": []}，"
        "不要挑一个最接近的凑数。\n"
        "3) 只输出 JSON，不要其他文字：\n"
        '{"targets": [{"label": "简短描述", "bbox": [x1,y1,x2,y2], "score": 0~1 的置信度}]}\n'
        "   bbox 为 0~1000 的相对坐标，按置信度从高到低；没有目标就输出 {\"targets\": []}。"
    )
    targets = []
    for attempt in range(2):            # 失败兜底：解析不出 JSON 就重试一次
        raw, _ = _ask(image, prompt, model)
        obj = _parse_json(raw)
        items = obj if isinstance(obj, list) else (
            obj.get("targets", obj.get("people")) if isinstance(obj, dict) else None)
        if isinstance(items, list):
            targets = _boxes_from(items)
            if len(targets) == len(items):
                break
    else:
        from brain.survey import InvalidObservation
        raise InvalidObservation("视觉返回格式异常，无法确认数量")
    return sorted(targets, key=lambda t: -t.score)


if __name__ == "__main__":  # 用法：python -m brain.vision 图片.jpg "穿红衣服的人"
    import sys
    img = cv2.imread(sys.argv[1])
    t = time.monotonic()
    print("locate:", locate(img, sys.argv[2]), f"{time.monotonic() - t:.2f}s")
    print("look:", look(img, f"画面里有没有{sys.argv[2]}？"))
