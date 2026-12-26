"""工具定义：唯一的真相来源。

- brain 用它生成大模型的 function calling schema，并在下发前校验参数；
- body 收到调用后再校验一次（双保险），然后执行。

加新工具：在 TOOL_SPECS 里加一项，再在 body/skills.py 里实现同名方法。
"""
from typing import Any, Dict, List

MAX_TEXT_LEN = 30  # speak 文本截断长度

TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "stand_up",
        "description": "让机器狗站起来。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "lie_down",
        "description": "让机器狗趴下（先停止运动再卧倒）。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "stop",
        "description": "立即停止当前运动，原地站着。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "move",
        "description": "直线移动一段距离，不改变朝向。forward/backward 是前进/后退，"
                       "left/right 是向左/向右横移。gait=walk 正常走，gait=run 快跑。",
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["forward", "backward", "left", "right"]},
                "distance_m": {"type": "number", "minimum": 0.1, "maximum": 5.0,
                               "description": "距离（米），0.1~5"},
                "gait": {"type": "string", "enum": ["walk", "run"]},
            },
            "required": ["direction", "distance_m", "gait"],
        },
    },
    {
        "name": "turn",
        "description": "原地转向。left 逆时针，right 顺时针。",
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["left", "right"]},
                "angle_deg": {"type": "number", "minimum": 5, "maximum": 720,
                              "description": "角度（度），5~720"},
            },
            "required": ["direction", "angle_deg"],
        },
    },
    {
        "name": "speak",
        "description": "用机器狗身上的喇叭说一句简短的中文（不超过30字）。",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "要说的话，必填，不超过30字"}},
            "required": ["text"],
        },
    },
    {
        "name": "find",
        "description": "原地转圈寻找符合描述的目标（人或物体），找到后转身对准它并说一声。"
                       "只原地转，不会走过去。description 用简短中文描述目标，例如\"穿红衣服的人\"\"椅子\"。",
        "parameters": {
            "type": "object",
            "properties": {"description": {"type": "string", "description": "要找的目标，简短中文"}},
            "required": ["description"],
        },
    },
    {
        "name": "look",
        "description": "看一眼当前画面并回答问题，例如「前面有什么」「有几个人」「门开着吗」"
                       "「这是什么颜色」。只回答并框出画面里的物体，不移动、不转向。"
                       "如果要找某个具体目标并转过去对准它，用 find 而不是 look。",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "要问画面的问题，简短中文"}
            },
            "required": ["question"],
        },
    },
    {
        "name": "survey",
        "description": "原地**转满一整圈**，边转边看，统计周围有多少个符合描述的目标，最后报总数。"
                       "适合「转一圈看看周围有几个人」「周围一共有几个椅子」这类要求**统计数量**的指令。"
                       "只原地转，不会走过去。和 find 的区别：find 看到第一个就停下并对准，survey 会转完一圈再报总数。",
        "parameters": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "要找的目标，简短中文，不填默认「人」"},
                "face": {"type": "boolean",
                         "description": "转完一圈后是否再转回去对准目标。只统计填 false，要找人并对准填 true"}
            },
            "required": [],
        },
    },
    {
        "name": "chat",
        "description": "闲聊、评价、知识问答、情绪表达 —— 回答与机器狗动作无关的问题。"
                       "例如「你叫什么名字」「你觉得这里怎么样」「今天几号」「你累不累」。"
                       "注意：问画面里的事实（前面有什么、我手里拿的什么）要用 look，不要用 chat；"
                       "需要固定播报一句特定的话用 speak。",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "用户的原话，照抄即可"}
            },
            "required": ["question"],
        },
    },
    {
        "name": "go_to",
        "description": "用激光导航（会自动避障）走到一个事先标记好的地点，例如「门口」「起点」。"
                       "place 必须是「可去的地点」列表里的名字；列表里没有的地方不能去。",
        "parameters": {
            "type": "object",
            "properties": {
                "place": {"type": "string", "description": "地点名，必须是可去的地点之一"}
            },
            "required": ["place"],
        },
    },
    {
        "name": "patrol",
        "description": "沿已配置的固定路线从1号点巡航一圈并返回1号点。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "wait",
        "description": "原地等待若干秒。",
        "parameters": {
            "type": "object",
            "properties": {"seconds": {"type": "number", "minimum": 0.5, "maximum": 30}},
            "required": ["seconds"],
        },
    },
]

_SPEC_BY_NAME = {s["name"]: s for s in TOOL_SPECS}
TOOL_NAMES = list(_SPEC_BY_NAME)


def openai_tools() -> List[Dict[str, Any]]:
    """OpenAI 兼容的 tools 参数（通义 DashScope compatible-mode 可直接用）。"""
    return [{"type": "function", "function": s} for s in TOOL_SPECS if s["name"] != "patrol"]


def sanitize(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """校验并规整参数：未知工具/缺参数/枚举不对 -> ValueError；数值超范围 -> 夹到边界。"""
    spec = _SPEC_BY_NAME.get(name)
    if spec is None:
        raise ValueError(f"未知工具: {name}")
    props = spec["parameters"]["properties"]
    args = dict(args or {})
    out: Dict[str, Any] = {}
    for key in spec["parameters"]["required"]:
        if key not in args:
            raise ValueError(f"{name} 缺少参数 {key}")
    for key, p in props.items():
        if key not in args:
            continue
        v = args[key]
        if p["type"] == "number":
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{name}.{key} 不是数字: {v!r}")
            v = min(max(v, p.get("minimum", v)), p.get("maximum", v))
        elif p["type"] == "boolean":
            if isinstance(v, str):
                v = v.strip().lower() in ("1", "true", "yes", "y", "是")
            else:
                v = bool(v)
        elif p["type"] == "string":
            v = str(v).strip()
            if "enum" in p and v not in p["enum"]:
                raise ValueError(f"{name}.{key} 取值 {v!r} 不在 {p['enum']}")
            if not v:
                raise ValueError(f"{name}.{key} 不能为空")
            v = v[:MAX_TEXT_LEN]
        out[key] = v
    return out


def describe(name: str, args: Dict[str, Any]) -> str:
    """给人看的一行描述。"""
    if name == "move":
        d = {"forward": "前进", "backward": "后退", "left": "左移", "right": "右移"}[args["direction"]]
        g = "跑" if args.get("gait") == "run" else "走"
        return f"{d} {args['distance_m']:.2f} 米（{g}）"
    if name == "turn":
        return f"{'左' if args['direction'] == 'left' else '右'}转 {args['angle_deg']:.0f}°"
    if name == "speak":
        return f"说「{args['text']}」"
    if name == "find":
        return f"寻找「{args['description']}」"
    if name == "wait":
        return f"等待 {args['seconds']:.1f} 秒"
    if name == "look":
        return f"看一眼「{args.get('question', '')}」"
    if name == "survey":
        return f"转一圈统计「{args.get('description', '人')}」"
    if name == "chat":
        return f"聊天「{str(args.get('question', ''))[:12]}」"
    if name == "go_to":
        return f"去「{args.get('place', '')}」"
    if name == "release_location":
        return "原地解除定位"
    if name == "verify_node":
        return "核实当前位置 " + args.get("place", "")
    if name == "initialize_node":
        return "原地定位 " + args["place"]
    if name == "reverse_patrol" or (name == "patrol" and args.get("reverse")):
        return "逆向巡航一圈"
    return {"stand_up": "站起来", "lie_down": "趴下", "stop": "停止", "patrol": "巡航一圈"}.get(name, name)
