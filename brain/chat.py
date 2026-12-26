"""聊天：与机器狗动作无关的对话（人格 + 短历史）。

和 planner 完全分开：
  · planner 用 qwen3.5-flash，负责选工具、执行动作，不带历史（防止动作反转）
  · Chatter 默认用 qwen3.5-flash，负责说话，带最近 4 轮历史（聊天才需要上下文）
"""
import logging
import time
from typing import Dict, List

log = logging.getLogger("chat")

PERSONA = """你是宇树 A2 四足机器狗，名字叫「阿波罗」。
说话风格：平实、简洁，像一位有礼貌的助手。不卖萌、不夸张、不堆感叹号。

硬性要求：
1. 一句话说清，不超过 30 个字
2. 不要说"作为AI""我是语言模型"这类话
3. 你会做的事：站起来、趴下、往前走、转圈、找人或找东西、看一眼回答问题
4. 你不会的事（拿东西、上下楼、开门）直接说不会，不用编理由
5. 别人问画面里的东西 → 回答"你让我看一眼"
6. 不要假装自己已经做了动作
"""

MAX_CHARS = 30          # 目标长度
HARD_CAP = 60           # 超过就截断，避免一次说太久


class Chatter:
    def __init__(self, client, model: str, turns: int = 4, idle_s: float = 300.0):
        self.client = client
        self.model = model
        self.turns = turns
        self.idle_s = idle_s        # 多久没聊就清空记忆（默认 5 分钟）
        self.last_at = 0.0
        self.history: List[Dict[str, str]] = []

    def reply(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return "嗯？你说什么？"
        now = time.monotonic()
        if self.last_at and now - self.last_at > self.idle_s:
            self.history.clear()        # 隔太久就当成新的一段对话
        self.last_at = now
        msgs = ([{"role": "system", "content": PERSONA}]
                + self.history
                + [{"role": "user", "content": text}])
        try:
            r = self.client.chat.completions.create(
                model=self.model, messages=msgs,
                temperature=0.7, max_tokens=160,
                extra_body={"enable_thinking": False},
            )
            ans = (r.choices[0].message.content or "").strip()
        except Exception as e:                       # noqa: BLE001
            log.warning("聊天模型调用失败：%s", e)
            return "聊天服务暂时不可用，请稍后再试。"
        ans = " ".join(ans.split())
        if len(ans) > HARD_CAP:
            ans = ans[:HARD_CAP]
        self.history += [{"role": "user", "content": text},
                         {"role": "assistant", "content": ans}]
        self.history = self.history[-2 * self.turns:]
        return ans

    def reset(self):
        self.history.clear()
