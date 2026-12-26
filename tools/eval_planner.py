"""规划器回归测试：一批口语指令 -> 打印规划结果和耗时。不连 body，不动狗。

    python tools/eval_planner.py [--model qwen3.5-plus]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI  # noqa: E402

from brain import config  # noqa: E402
from brain.planner import Planner  # noqa: E402
from common.tools import describe  # noqa: E402

S = "站着；可去的地点：门口、起点"       # 已标记地点
L = "趴着；可去的地点：门口、起点"
N = "站着；可去的地点：无（还没有标记任何地点）"

CASES = [
    (L, "起来"),
    (L, "站起来往前快跑三米然后向左转半圈再趴下"),
    (S, "过来"),
    (S, "往后退两步"),
    (S, "转个身"),
    (S, "向右转一圈然后说你好"),
    (S, "赶紧冲过去"),
    (S, "往左边挪一点点"),
    (S, "原地等三秒再趴下"),
    (S, "今天天气怎么样"),
    (S, "从楼梯上跳下去"),
    (L, "往钱走两米"),  # 语音识别错字
    # ---- 导航 go_to ----
    (S, "去门口"),                         # 期望 go_to(门口)
    (L, "去大门那边"),                     # 期望 go_to(门口)（趴着也可以直接 go_to，body 会自动站起）
    (S, "去门口看看有没有人"),             # 期望 go_to(门口) + look
    (S, "去门口找一下穿红衣服的人"),       # 期望 go_to(门口) + find
    (S, "回来吧"),                         # 期望 go_to(起点)
    (S, "去门口然后回到起点趴下"),         # 期望 go_to(门口) + go_to(起点) + lie_down
    (S, "去厨房"),                         # 期望 speak 说明没去过
    (N, "去门口看看有没有人"),             # 没有地点：期望 speak，不能编造 go_to
    (S, "走到那个穿红衣服的人跟前"),       # 期望 find + speak（不是 go_to）
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=config.LLM_MODEL)
    args = ap.parse_args()
    client = OpenAI(api_key=config.DASHSCOPE_API_KEY, base_url=config.DASHSCOPE_BASE_URL, timeout=20)
    total = 0.0
    for state, text in CASES:
        planner = Planner(client, args.model)  # 每条独立，不带历史
        steps, reply, dt = planner.plan(text, state)
        total += dt
        plan = " → ".join(describe(n, a) for n, a in steps) or f"（无动作）{reply}"
        print(f"{dt:5.2f}s [{state.split('；')[0]}{'' if '门口' in state else '·无地点'}] {text}\n        {plan}")
    print(f"平均 {total / len(CASES):.2f}s（{args.model}）")


if __name__ == "__main__":
    main()
