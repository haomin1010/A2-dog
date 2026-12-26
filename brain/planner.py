"""意图规划：一句话 -> 按顺序的工具调用列表。每句话只调一次大模型。"""
import json
import logging
import time
from typing import Any, Dict, List, Tuple

from common.tools import describe, openai_tools, sanitize

log = logging.getLogger("planner")

SYSTEM_PROMPT = """你是宇树 A2 四足机器狗的动作规划器。用户用中文口语下达指令，文字来自语音识别，可能有错别字或口误，请按最合理的意思理解。

你的任务：把指令转换成按执行顺序排列的工具调用，一次给出全部步骤。
规则：
0. **每一轮都必须至少调用一个工具**。只回复文字、不调用工具是错误行为。
1. 只能使用提供的工具，可以一次调用多个，调用顺序就是执行顺序。
2. 机器狗趴着时如果要移动，第一步先 stand_up。
3. 用户说了具体距离就严格按数字来："半米"=0.5 米，"一米半"=1.5 米，"两步"=0.6 米。
   没说距离时默认 1 米；只说"一点/一小段"约 0.3 米；"一会儿"按 2 米。
4. 用户说 跑/快/冲/赶紧/飞奔 等表示快的词时 gait=run，否则 walk。
5. 掉头/转身/向后转/半圈 = 180°；一圈 = 360°；只说左转/右转 = 90°。
6. "过来"理解为前进；"回去"理解为掉头后前进。
7. 听不懂、或者有安全风险时，不要做任何动作，只调用 speak 工具简短回复（15 字以内），
   比如让它说"没听清，请再说一遍"。**跟动作无关的闲聊和提问用 chat，不要用 speak 敷衍。**
8. 去某个**地点**用 go_to(place)（激光导航，会自动避障）。place 必须是下面「可去的地点」里的名字：
   · 口语按最接近的理解："大门/门那边/门外面"→「门口」；"回来/回去/回原位/回到出发的地方"→「起点」（如果列表里有）。
   · 列表里没有的地点，或者列表为空：不要编造地点，调用 speak 说明，例如"我还没去过厨房"。
   · 去了再做事按顺序排：「去门口看看有没有人」→ go_to(place="门口") + look(question="有没有人")；
     「去门口找穿红衣服的人」→ go_to(place="门口") + find(description="穿红衣服的人")。
   · find 只原地转圈找目标并对准，**不会走到目标跟前**；用户要求走到某个人或物体跟前时，先 find，
     再用 speak 说明暂时还不会走过去。调用 speak 时 text 参数必须填写要说的话。
9. find 会自己播报"我找一下…""我看到…了"，不要再额外 speak 同样的话。
10. 不要输出解释性文字，只调用工具。
11. 如果用户说目标在"后面/身后/背后/左后/右后/背对"等当前视野之外的位置，要先 turn 再 find：
    后面/背对=180°，右后=右转135°，左后=左转135°，右边=右转90°，左边=左转90°。
    例："你右后方有个椅子" → turn(direction="right", angle_deg=135) + find(description="椅子")。

12. 区分 look 和 find（很重要）：
    · 用户问「看到什么/有什么/几个人/门开着吗/这是什么颜色」这类**关于画面内容**的问题 → look(question)
    · 用户要你**找某个具体目标**并转过去对准 → find(description)
    · find 的 description 支持具体特征，如“穿红衣服的人”“黑色的椅子”“戴眼镜的人”“坐着的人”
    · 只调 look 就能回答的，不要再跟着调 find（除非用户明确说“找”或“去对准”）

13. 「转一圈」和「转一圈统计」是两回事，别搞混：
    · 只是让狗转身（**没有**“看/几个/多少/统计/周围有”这类词）→ turn，不要 survey
      例：「转一圈」→ turn(direction="right", angle_deg=360)
          「转360度」→ turn(direction="right", angle_deg=360)
          「向左转90度」→ turn(direction="left", angle_deg=90)
    · 明确要求看/统计周围有多少人或东西 → survey(description)
      例：「转一圈看看周围有几位同学」→ survey(description="人")
          「周围一共有几个椅子」→ survey(description="椅子")
    · 「转一圈**找**某个目标」→ survey(description=目标, face=true)：
      先转满一圈记下方位，转完再转回去对准。例：
          「转一圈找一下穿黑色上衣的人」→ survey(description="穿黑色上衣的人", face=true)
    · 要马上找到一个并对准（不用转完一圈）→ find(description)

14. 聊天 / 看图 / 播报 三者的分工：
    · 闲聊、提问、评价、让你表达感受 → chat(question="用户原话")
      例：「你叫什么名字」「你觉得这个实验室怎么样」「你累不累」
    · 问画面里的**事实** → look(question)，不要用 chat
      例：「前面有什么」「我手里拿的是什么」「有几个人」
    · 需要固定播报一句特定的话 → speak(text)
    · 闲聊时不要把回答写进 speak，而要用 chat

机器狗当前状态：{state}"""


def describe_state(state: dict) -> str:
    """把 body 的 pong 状态转成给规划器看的一句话：姿态 + 可去的地点。"""
    posture = {"standing": "站着", "lying": "趴着"}.get((state or {}).get("posture"), "未知")
    nav = (state or {}).get("nav") or {}
    if not nav.get("enabled"):
        places = "无（导航未启用）"
    else:
        places = "、".join(nav.get("places") or []) or "无（还没有标记任何地点）"
    return f"{posture}；可去的地点：{places}"


class Planner:
    def __init__(self, client, model: str, history_turns: int = 3):
        self.client = client
        self.model = model
        self.history: List[Dict[str, str]] = []
        self.history_turns = history_turns

    def plan(self, text: str, state: str) -> Tuple[List[Tuple[str, Dict[str, Any]]], str, float]:
        messages = [{"role": "system", "content": SYSTEM_PROMPT.format(state=state)}]
        # 不用历史（单轮规划）。两种历史写法都踩过坑：
        #   a) assistant 里塞「已执行：X」→ 教模型用文字回复，几轮后不再调用工具
        #   b) 只塞 user 消息 → 连续的 user 被模型当成"接龙"，动作会反
        #      （实测：说「站起来」执行 lie_down，说「趴下」执行 stand_up）
        # 代价：省略式指令（"再走远点""刚才那样"）需要说完整。
        messages.append({"role": "user", "content": text})
        t0 = time.monotonic()
        r = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=openai_tools(),
            parallel_tool_calls=True,
            temperature=0.1,
            extra_body={"enable_thinking": False},
        )
        dt = time.monotonic() - t0
        msg = r.choices[0].message
        reply = (msg.content or "").strip()
        steps = []
        for tc in msg.tool_calls or []:
            name = tc.function.name
            try:
                raw = json.loads(tc.function.arguments or "{}")
                if name == "speak" and not raw.get("text"):
                    # qwen3.5-flash 偶尔不填 text：优先用正文里的话，否则用兜底回复，保证狗有反应
                    raw["text"] = reply or "这个我暂时还做不到"
                args = sanitize(name, raw)
            except (ValueError, json.JSONDecodeError) as e:
                log.warning("丢弃无效调用 %s(%s): %s", name, tc.function.arguments, e)
                continue
            steps.append((name, args))

        # 不再累积历史（原因见 plan() 里那段注释）。self.history 保留但恒为空，
        # 免得删属性导致别处引用报错。
        return steps, reply, dt

    def propose_route(self, text, state, places):
        from common.route_plan import ROUTE_TOOLS, validate_proposal
        from common.tools import TOOL_SPECS

        prompt = ("将这句话拆成有序的工具调用。严格保留点号和顺序，不添加任何动作。"
                  "去某点用go_to，分别在多点统计需逐点交替go_to、survey。"
                  "环视数人只用survey(description=人,face=false)，不用再turn。"
                  "只看前方用look，主动寻找用find。巡回一圈用patrol。结果比较由系统完成。"
                  "等待用wait，明确原话才用speak。含糊、否定、条件或不支持时不要调用。")
        response = self.client.chat.completions.create(
            model=self.model, temperature=0.0, parallel_tool_calls=True,
            tools=[{"type":"function","function":s} for s in TOOL_SPECS if s["name"] in ROUTE_TOOLS],
            messages=[{"role":"system","content":prompt+state},{"role":"user","content":text}],
            extra_body={"enable_thinking":False})
        choice = response.choices[0]
        if choice.finish_reason != "tool_calls":
            raise ValueError("未得到完整计划")
        calls = [(tc.function.name,json.loads(tc.function.arguments))
                 for tc in choice.message.tool_calls or []]
        return validate_proposal(text, places, calls)
