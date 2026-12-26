"""brain 主程序：运行在服务器上。

    python -m brain.main                 # 回车说话 / 直接打字下指令
    python -m brain.main --no-mic        # 只用文字
    python -m brain.main --net local     # 连本机的 mock body
    python -m brain.main --host 10.0.0.8 # 直接指定 PC2 地址（换网络时）

交互：
    回车          开始录音（说完自动结束）
    直接输入文字   当作指令
    /stop        立即停止          /damp   急停（电机阻尼，狗会软倒）
    /state       查看狗的状态      /q      退出
"""
import argparse
import re
import asyncio
import logging
import sys
import threading
import time

from openai import OpenAI

from . import config
from .asr import Recorder, Transcriber
from .local_voice import LocalASR, QueryWindow, named_command, route_local
from .voice_intent import Meaning, POINT, QUESTIONS, draft_for_request, revision, understand
from .body_client import BodyClient
from .executor import Executor
from .device_status import status_answer, status_question
from .planner import Planner, describe_state
from common.route_plan import route_plan, eligible_proposal
from common.protocol import HEARTBEAT_INTERVAL
from common.tools import describe
from common.waypoints import leg_intent, numbered_place
from common.waypoints import (match_place, mentions_numbered_place, numbered_destination,
                              patrol_requested, patrol_stop_requested)

POSTURE_CN = {"standing": "站着", "lying": "趴着", "unknown": "未知"}


CHAT_FOLLOWUP_S = 10.0    # 聊完一句后，留给"接着说下一句"的窗口（原来 30 秒太松）
CHAT_MAX_ROUNDS = 3       # 连续对话最多续 3 次，之后必须重新说唤醒词
CHAT_MAX_TOTAL = 90.0     # 一次会话总时长上限，防止无限续期


class WakeWindow:
    """唤醒后的指令窗口。

    各种情况下的行为：
      · 只喊唤醒词         → 开 12 秒，等下一句当指令
      · 唤醒词后直接带指令  → 立即执行，窗口关闭
      · 任何动作执行时      → take() 已经清零，执行完不再续
      · 只有聊天会"续期"    → 让用户能接着聊，但有轮数和总时长上限

    为什么聊天要限次：续期没有上限时，只要有人每 30 秒内说一句话，
    窗口就永远不关，等于不用唤醒词也能一直使唤（实测踩过）。
    """

    def __init__(self, seconds: float = 12.0):
        self.seconds = seconds
        self.until = 0.0
        self.chain = 0            # 已续期次数
        self.chain_start = 0.0    # 本次连续对话的起点

    def arm(self, now=None, seconds=None):
        s = self.seconds if seconds is None else seconds
        self.until = (now if now is not None else time.monotonic()) + s
        self.chain = 0
        self.chain_start = 0.0

    def renew(self, seconds: float, now=None,
              max_rounds: int = 3, max_total: float = 90.0) -> bool:
        """聊天续期。返回 False 表示已达上限，窗口已关闭。"""
        n = now if now is not None else time.monotonic()
        if self.chain == 0 or (n - self.chain_start) > max_total:
            self.chain_start = n
            self.chain = 0
        if self.chain >= max_rounds:
            self.disarm()
            return False
        self.chain += 1
        self.until = n + seconds
        return True

    def disarm(self):
        self.until = 0.0
        self.chain = 0
        self.chain_start = 0.0

    def take(self, now=None) -> bool:
        n = now if now is not None else time.monotonic()
        if self.until and n < self.until:
            self.until = 0.0
            return True
        return False


class MicGuard:
    """播报期间屏蔽麦克风，避免狗把自己的声音当成新指令（自激）。

    · block(n)：从现在起 n 秒内的录音直接丢弃（连 ASR 都不调用）
    · said(t) ：记下刚说过的话
    · echo(t) ：识别结果和刚说过的话高度重合时判为回声
    """

    def __init__(self, tail_s: float = 1.5):
        self.tail_s = tail_s
        self.started = 0.
        self.until = 0.0
        self.last_said = ""
        self.said_at = 0.0

    def block(self, seconds: float):
        now = time.monotonic()
        if now >= self.until:
            self.started = now
        self.until = max(self.until, now + max(0.0, seconds))

    def blocked(self) -> bool:
        return time.monotonic() < self.until

    def remaining(self) -> float:
        """还要屏蔽多少秒（0 表示已经可以听）。"""
        return max(0.0, self.until - time.monotonic())

    def said(self, text: str):
        self.last_said = (text or "").strip()
        self.said_at = time.monotonic()

    def echo(self, text: str, within: float = 6.0, min_run: int = 4) -> bool:
        """识别结果和刚说过的话有 ≥4 个字的连续重合 → 判为回声。

        用「最长公共子串」而不是字符重合率：
        实测狗说的话被收回去时，ASR 往往还会混进几个无关字
        （"我是阿波罗，语数从二得一"），按比例算会漏判，按连续片段算不会。
        """
        if not text or not self.last_said:
            return False
        if time.monotonic() - self.said_at > within:
            return False
        a = "".join(ch for ch in text if not ch.isspace())
        b = "".join(ch for ch in self.last_said if not ch.isspace())
        if not a or not b:
            return False
        prev = [0] * (len(b) + 1)
        best = 0
        for ch in a:
            cur = [0] * (len(b) + 1)
            for j, ch2 in enumerate(b, 1):
                if ch == ch2:
                    cur[j] = prev[j - 1] + 1
                    if cur[j] > best:
                        best = cur[j]
            if best >= min_run:
                return True
            prev = cur
        return best >= min_run


def normalize_steps(steps, text):
    """对 planner 的输出做确定性兜底修正 —— 不依赖大模型是否听话。"""
    # ② 「turn(≥300°) + find(x)」等价于「转一圈再找人」→ 改写成 survey(x, face=True)
    if (len(steps) == 2 and steps[0][0] == "turn" and steps[1][0] == "find"
            and float(steps[0][1].get("angle_deg", 0)) >= 300.0):
        desc = str(steps[1][1].get("description") or "人")
        print(f"  ↻ 兜底：转圈 + 找人 → survey(face=true)「{desc}」", flush=True)
        return [("survey", {"description": desc, "face": True})]
    # ① 模型一个工具都没给：按关键词兜底到最基础的动作
    if not steps:
        t = (text or "").strip()
        for kw, tool in (("趴下", "lie_down"), ("躺", "lie_down"),
                         ("站起", "stand_up"), ("起来", "stand_up"),
                         ("停止", "stop"), ("别动", "stop"), ("停", "stop")):
            if kw in t:
                print(f"  ↻ 兜底：没返回工具，按「{kw}」执行 {tool}", flush=True)
                return [(tool, {})]
    return steps

# 唤醒词（ASR 容易听错，多列几个变体）
WAKE_WORDS_DEFAULT = ["阿波罗"]

try:                                   # 同音字匹配（可选依赖，没装就退化为字面匹配）
    from pypinyin import lazy_pinyin as _lazy_pinyin
except Exception:                      # noqa: BLE001
    _lazy_pinyin = None


def _py_parts(text: str):
    """返回 (拼音串, [(起, 止, 字符下标), ...])；没有 pypinyin 时返回 ("", [])。"""
    if _lazy_pinyin is None:
        return "", []
    items = _lazy_pinyin(text)
    spans, pos = [], 0
    for i, py in enumerate(items):
        spans.append((pos, pos + len(py), i))
        pos += len(py)
    return "".join(items), spans


def match_wake(text: str, wake_words):
    """返回 (命中的唤醒词, 唤醒词之后的指令)；没命中返回 (None, "")。

    先按字面匹配，再按拼音匹配同音转写。
    """
    t = (text or "").strip()
    if not t:
        return None, ""
    def wake_at(word, start, end):
        prefix = t[:start].strip(" ，,。.！!、：:")
        cmd = t[end:].strip(" ，,。.！!、：:")
        # Don't strip a quoted example down to an executable instruction.
        if (prefix not in ("", "你好", "嗨", "嘿", "喂", "哈喽")
                and (not cmd or location_intent(cmd)) and not short_stop(cmd)):
            return None, ""
        return word, cmd

    for w in wake_words:
        start = t.find(w)
        if start >= 0:
            return wake_at(w, start, start + len(w))
    tp, spans = _py_parts(t)                   # ② 退而求其次：拼音比对
    if not tp:
        return None, ""
    for w in wake_words:
        wp, _ = _py_parts(w)
        if not wp:
            continue
        j = tp.find(wp)
        if j < 0:
            continue
        end = j + len(wp)
        ci = len(t)
        for (_s0, s1, idx) in spans:
            if s1 >= end:
                ci = idx + 1
                break
        start = next(idx for _, s1, idx in spans if s1 > j)
        return wake_at(w, start, ci)
    return None, ""


def input_thread(loop, queue, recorder, transcriber):
    """阻塞读终端；回车触发录音+识别。结果投递到 asyncio 队列。"""
    try:
        sys.stdin.reconfigure(errors="replace")   # 终端送来非 UTF-8 字节时不再崩线程
    except Exception:
        pass
    def put(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    while True:
        line = sys.stdin.readline()
        if not line:
            put(("eof", ""))
            return
        line = line.strip()
        if line:
            put(("text", line))
            continue
        if recorder is None:
            continue
        try:
            wav = recorder.record()
            if wav is None:
                continue
            t0 = time.monotonic()
            text = transcriber.transcribe(wav)
            print(f"🗣  「{text}」（识别 {time.monotonic() - t0:.2f}s）", flush=True)
            if text:
                put(("voice", text))
        except Exception as e:
            print(f"✗ 语音识别失败: {e}", flush=True)


def wake_thread(loop, queue, recorder, transcriber, wake_words, window, guard):
    """常驻监听：一直录音 → ASR → 命中唤醒词后，把随后的话当指令执行。

    · 未唤醒时识别到的内容只记一条「未唤醒」日志（方便调唤醒词），不执行
    · 唤醒词后面直接带指令的（"阿波罗找一下椅子"）立即执行
    · 只说唤醒词（"阿波罗"）则进入 12 秒指令窗口，下一句当指令
    """
    def put(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def retry(text=""):
        # A partial phrase cannot be executed, even if it looks complete.
        cmd = named_command(text, match_wake) if text and not guard.echo(text) else None
        print(time.strftime("%H:%M:%S"), "mic overlap=tts action=retry",
              "named=" + str(cmd is not None), flush=True)
        put(("mic_retry", cmd))

    while True:
        try:
            wav = recorder.record(stdin_stop=False, verbose=False)
            if wav is None:
                continue
            blocked = guard.blocked()
            if recorder.local and recorder.onset is None:
                continue
            if recorder.local:
                cut = getattr(recorder, "cut_for_playback", False) is True
                if (not cut and guard.started <= recorder.onset < guard.until
                        and not recorder.in_motion()):
                    print(time.strftime("%H:%M:%S"), "mic ignored=playback_or_tail", flush=True)
                    continue
                if cut and guard.started - recorder.onset < .15:
                    retry()
                    continue
            elif blocked and not recorder.in_motion():
                continue
            asr_start = time.monotonic()
            recorder.stage = "transcribing"
            try:
                text = transcriber.transcribe(wav).strip()
            except Exception:
                if recorder.local and (cut or recorder.onset < guard.started):
                    retry()
                raise
            finally:
                recorder.stage = "listening"
            print(f"ASR {'local' if recorder.local else 'cloud'} elapsed={time.monotonic()-asr_start:.2f}s", flush=True)
            if recorder.local:
                if cut:
                    retry(text)
                    continue
                event = route_local(text, recorder.onset, recorder.in_motion(), guard,
                                    window, match_wake, short_stop)
                if recorder.onset < guard.started and not (event and event[0] == "stop_only"):
                    retry(text)
                    continue
                if event:
                    if event[0] in ("local_wake", "stop_only"):
                        print(time.strftime("%H:%M:%S"), "heard", text, flush=True)
                    put(event)
                continue
        except Exception as e:
            recorder.stage = "error"
            print(f"✗ 监听出错: {e}", flush=True)
            time.sleep(1)
            continue
        if not text:
            continue
        if blocked:
            # During motion only a full stop phrase may cross the playback guard.
            if recorder.in_motion() and short_stop(text) and not guard.echo(text):
                window.disarm()
                put(("stop_only", text))
            continue
        if guard.echo(text):
            print(f"🔇 （回声）忽略「{text}」", flush=True)
            continue
        now = time.monotonic()
        hit, cmd = match_wake(text, wake_words)
        if not hit and recorder.in_motion() and short_stop(text):
            window.disarm()
            put(("stop_only", text))
            continue
        if hit:
            print(f"🔔 唤醒「{text}」", flush=True)
            put(("wake", text))
            if cmd:
                window.disarm()
                put(("voice", cmd))
            else:
                window.arm(now)
            continue
        if window.take(now):
            if window.chain and location_intent(text) and not is_stop(text):
                window.disarm()
                put(("ignored", text))
                continue
            print(f"🗣   「{text}」", flush=True)
            put(("voice", text))
        else:
            print(f"·  忽略「{text}」", flush=True)
            put(("ignored", text))


def short_stop(text):
    # Only whole, unambiguous stop commands. Never grant motion without waking.
    clean = re.sub(r"[，,。.!！?？、\s]", "", text)
    return bool(re.fullmatch(
        r"(?:(?:阿波罗|阿布来|阿波萝|菠萝)?(?:请你|请|先)?"
        r"(?:停下来|停止|停下|停一停|暂停|不要再动|别再动|别动|不要动|别走|别往前走|站住|原地等待|原地不动|停住|停)"
        r"(?:了|吧|一下)?)+", clean))


def is_stop(text: str) -> bool:
    t = text.lower()
    return short_stop(t) or any(w in t for w in config.STOP_WORDS)


# Explicit robot position + localization action, in either order.
# "请你在..." requests a location; it does not assert the robot is there.
_ROBOT_AT = (r"(?:现在|目前|当前)?你(?:现在|目前|当前)?(?:已经|已)?"
             r"(?:正处于|处于|位于|站在|在)([0-9一二两三四五六七八九十]+号点)(?:这里|的位置)?")
_SEED_ACTION = (r"(?:请你|请|麻烦你|麻烦)?(?:帮我|给我)?(?:原地)?"
                r"(?:(?:开启|打开|启动|开始|执行|完成|进行)(?:一下)?(?:原地)?"
                r"(?:初始化定位|定位初始化|确认定位|定位)|初始化定位|定位初始化|定位|初始化)"
                r"(?:一下)?(?:吧)?")


def explicit_seed(cmd):
    line = re.sub(r"[，,。.!！?？、：:\s]", "", cmd)
    m = re.fullmatch(_ROBOT_AT + _SEED_ACTION, line) or re.fullmatch(_SEED_ACTION + _ROBOT_AT, line)
    return numbered_place(m[1]) if m else None


def node_request(cmd):
    """Flexible requests, explicit confirmation, never infer a point from a homophone."""
    cmd = re.sub(r"[，,。.!！?？、：:\s]", "", cmd)
    # ASR sometimes joins two identical confirmations into one utterance.
    first, sep, second = cmd.partition("阿波罗")
    if sep and first == second and first.startswith(("确认", "确定")):
        cmd = first
    number = r"[0-9一二两三四五六七八九十]+号点"
    hits = re.findall(number, cmd)
    if len(hits) != 1:
        return False, None
    point = numbered_place(hits[0])
    line = cmd.replace(hits[0], "@")
    if re.fullmatch(r"(?:请|我)?(?:确认|确定)(?:在)?(?:@(?:原地|初始化)?定位|定位在?@|@)", line):
        return True, point
    if re.search(r"确认|确定|别|不要|不|取消|关闭|去|前往|移动|导航|返回|然后|再去|吗", line):
        return False, None
    # Consume only allowed filler words; reject mixed actions, negations and extra nodes.
    line = re.sub(r"请你|请|帮我|麻烦|给我|一下|你|我|当前|现在|目前|已经|正处于|处于|"
                  r"位于|所在|站在|站好|站稳|站|在|这里|这个位置|这个点|位置|原地|"
                  r"开启|打开|进行|完成|启动|开始|执行|做|的|吧|了", "", line)
    if re.fullmatch(r"(?:@(?:初始化定位|定位初始化|定位|初始化)|(?:初始化定位|定位初始化|定位|初始化)@)", line):
        return False, point
    return False, None


_HERE = r"(?:(?:当前|现在|目前)(?:所在)?(?:的)?位置|所在位置|这里|此处|原地)"
_CHECK = r"(?:核实|核对|确认|检查|查看|查询|查|看看)(?:一下)?"
_POLITE = r"(?:麻烦你|麻烦|请你|请)?(?:帮我|给我)?(?:先)?"


def location_question(cmd):
    return bool(re.fullmatch(_POLITE + r"(?:" + _CHECK + r")?(?:你|我|机器狗)?"
                             r"(?:现在|目前|当前)?(?:在哪(?:里|儿|个点|个号点)?|在几号点|"
                             r"的位置|位置|所在位置|朝向)(?:呢|吗)?", cmd)
                or (("定位" in cmd or "初始化" in cmd)
                    and re.search(r"吗|呢|没有|是否|状态|有没有|查询|成功没|好了没|完成没|没$|了么|了吗|几号点|在哪", cmd)))


def location_intent(text):
    """Only 'seed' permits writing. Reply validity is checked by the active dialogue."""
    cmd = re.sub(r"[，,。.!！?？、：:\s]", "", text)
    related = re.search(r"定位|初始化|当前位置|所在位置|现在的位置|核实位置|检查位置", cmd)
    if related and re.search(r"去|前往|走到|导航到|返回|移动|巡航|转身|再走", cmd):
        return "reject", None
    if location_question(cmd) or (re.search(r"[？?]", text) and
                                  (related or numbered_place(cmd) or re.fullmatch(_ROBOT_AT, cmd)
                                   or node_request(cmd)[0])):
        return "query", None
    # Destructive intent is a complete, affirmative utterance only. No LLM fallback.
    if re.fullmatch(_POLITE + r"(?:解除|关闭|退出|取消)(?:当前的?)?定位(?:吧)?", cmd):
        return "release_location", None
    if re.fullmatch(_POLITE + r"(?:" + _CHECK + r"(?:你|我)?(?:的)?" + _HERE +
                    r"(?:并且|并|然后|再|后|后再)?|在" + _HERE + r")?" + _SEED_ACTION, cmd):
        return "request", None
    direct = explicit_seed(cmd)
    if direct:
        return "seed", direct
    confirm, point = node_request(cmd)
    robot = re.fullmatch(_ROBOT_AT, cmd)
    if confirm:
        return "reply", point
    reply = numbered_place(robot[1] if robot else cmd)
    if reply:
        return "reply", reply
    if point:
        return "request", point
    if related:
        return "reject", None
    return None


def reply_matches(previous, key, now):
    return bool(previous and now <= previous["expires"]
                and previous["key"][1:] == key[1:]
                and previous["key"][0] in (None, key[0]))


def read_query(text, executor, body):
    """Only deterministic questions. Nothing here can submit an action."""
    cmd = re.sub(r"[，,。.!！?？、：:\s]", "", text)
    if status_question(text) and not is_stop(text):
        return "status", None
    if re.fullmatch(r"(?:麻烦你?|请你?)?(?:告诉我|汇报一下|说说|查一下|查询一下)?"
                    r"(?:你)?(?:现在|目前|当前)?的?任务进度(?:如何|怎么样|到哪了)?(?:了|呢|吧)?", cmd):
        return "progress", executor.progress()
    if cmd in ("进度", "任务进度", "查询任务进度", "当前任务", "现在到哪了",
               "你现在执行到哪里了", "执行到哪了", "执行到哪里了", "现在执行到哪一步了",
               "你在做什么", "现在在做什么", "还剩几步"):
        return "progress", executor.progress()
    if re.fullmatch(r"(?:你|机器狗)?(?:现在|当前)?(?:电量|电池电量|还有多少电|还剩多少电|电量还剩多少|电量是多少)(?:呢|了)?", cmd):
        from .device_status import online
        battery = (getattr(body, "display", None) or {}).get("battery")
        if (not online(body) or not isinstance(battery, (list, tuple)) or len(battery) != 2
                or not all(isinstance(v, (int,float)) and 0 <= v <= 100 for v in battery)):
            return "battery", "电量数据暂未确认"
        return "battery", f"两块电池分别剩余百分之{battery[0]:g}和百分之{battery[1]:g}"
    if cmd in ("汇报上次任务","上次任务结果","汇总结果","汇报结果","刚才哪个点人更多","上次统计结果"):
        return "memory", executor.memory.last or "还没有已记录的组合任务"
    answer = executor.memory.query(cmd)
    if answer is not None:
        return "memory", answer
    return None


def reverse_command(cmd):
    return bool(re.fullmatch(r"(?:请|开始|请开始)?(?:逆向|反向|逆序|倒序|反过来|反着)"
                             r"(?:巡航|巡检|巡回)(?:一圈|1圈)?(?:吧)?", cmd))


def local_meaning(text, query):
    """Shared by the live local-wake loop and the disconnected rehearsal.

    A direct result keeps the original utterance and all existing validation.
    None means that the named request needs semantic disambiguation.
    """
    cmd = re.sub(r"[，,。.!！?？、：:\s]", "", text)
    if not cmd:
        return Meaning("clarify", "只听到名字，请把阿波罗和指令连在一起说")
    if short_stop(text) or patrol_stop_requested(text):
        return Meaning("direct", "请求停车" if short_stop(text) else "停止巡航")
    if not is_stop(text) and (edit := revision(text)):
        return edit
    if re.fullmatch(r"(?:你|任务|机器狗)?(?:目前|现在)?(?:是不是|是否|已经|还在)?"
                    r"(?:暂停|暂停中|停稳|停下|停下来|停止|停)(?:了|着)?(?:吗|没有|没|了吗)", cmd):
        return Meaning("query", *QUESTIONS["status"])
    if query:
        key = query[0]
        if key == "memory":
            label = ("查询今天已结束的组合任务次数" if "今天" in cmd else
                     "查询上次任务失败原因" if "失败" in cmd or "中止" in cmd else
                     "查询点位人数记录" if "号点" in cmd else QUESTIONS["last"][0])
        else:
            label = QUESTIONS[key][0]
        return Meaning("query", label, text)
    intent = leg_intent(text)
    if intent:
        label = {"resume":"恢复任务", "cancel":"取消任务", "release":"终止导航"}[intent["action"]]
        return Meaning("direct", label + (intent.get("place") or ""))
    loc = location_intent(text)
    if loc and loc[0] != "reject":
        action, point = loc
        label = {"query":"核对当前位置", "seed":"原地初始化定位", "reply":"答复定位点号",
                 "release_location":"解除定位", "request":"请求开启定位"}[action]
        return Meaning("direct", label + (" · "+point if point else ""))
    if cmd.startswith(("修改后续", "更改后续", "确认修改", "放弃修改")) or cmd == "确认执行":
        return Meaning("direct", "任务计划 · "+cmd)
    if reverse_command(cmd):
        return Meaning("direct", "逆向巡航")
    if patrol_requested(text):
        return Meaning("direct", "正向巡航一圈")
    if point := numbered_destination(text):
        return Meaning("direct", "前往"+point)
    if mentions_numbered_place(text) or re.search("巡航|巡回|巡检", cmd):
        places = [numbered_place(hit) for hit in POINT.findall(cmd)]
        try:
            steps = route_plan(text, places)
        except ValueError:
            if eligible_proposal(text, places):
                return Meaning("direct", "组合任务，需生成计划后确认")
        else:
            return Meaning("direct", " → ".join(describe(n, a) for n, a in steps))
    if is_stop(text):
        return Meaning("direct", "请求停车")
    if re.match(r"^(?:请你|请|帮我|麻烦你)?(?:站起|起来|趴下|卧下|坐下|起立|向?[左右]转|"
                r"转[个一]|原地转|前进|后退|向[前后左右]走|往[前后左右]走|找一下|寻找|播报|说一句)", cmd):
        return Meaning("direct", "动作请求，交给技能规划器核对")
    return None


async def amain(args):
    local = getattr(args, "local_wake", False)
    queries = getattr(args, "local_queries", False)
    review_routes = getattr(args, "review_voice_routes", False)
    if review_routes and not local:
        sys.exit("--review-voice-routes 需要 --wake --local-wake")
    if queries and not local:
        sys.exit("--local-queries 需要 --wake --local-wake")
    if local and (args.no_mic or not args.wake or args.wake_words or args.followup):
        sys.exit("--local-wake 仅支持 --wake、默认阿波罗与内置追问规则，不能混用其他监听选项")
    if not config.DASHSCOPE_API_KEY:
        sys.exit("没有找到 DASHSCOPE_API_KEY（放到项目根目录 .env 里）")
    client = OpenAI(api_key=config.DASHSCOPE_API_KEY, base_url=config.DASHSCOPE_BASE_URL, timeout=20)
    planner = Planner(client, args.model)
    from .chat import Chatter
    chatter = Chatter(client, args.chat_model)
    guard = MicGuard()          # 必须在使用前创建（Behaviors 要用）
    recorder = (None if args.no_mic else
                Recorder(args.mic, silence_s=args.silence, max_s=args.max_record))
    if local:
        recorder.local = True
        recorder.playback_start = lambda: guard.started
        transcriber = LocalASR()  # fail before connecting, never switch to cloud ASR
    else:
        transcriber = Transcriber(client, config.ASR_MODEL)

    video = None
    if args.video != "off":
        from .video import VideoSource
        video = VideoSource(args.video, args.iface_addr).start()
    dash = None
    if args.dashboard:
        from .dashboard import Dashboard
        dash = Dashboard(video)
        await dash.start(args.bind, args.dash_port)
        print(f"演示大屏 http://{args.bind}:{args.dash_port}（视频：{args.video}）")
    def report(kind, text, **extra):
        if local and kind in ("meaning", "plan", "summary", "result", "error"):
            print(time.strftime("%H:%M:%S"), kind, text, flush=True)
        if dash:
            dash.emit(kind, text, **extra)

    body = BodyClient(args.host, args.port, token=config.BODY_TOKEN)
    body.want_display = dash is not None
    try:
        await body.connect()
    except PermissionError as e:  # 必须在 OSError 前面（它是 OSError 的子类）
        sys.exit(f"body 拒绝连接：{e}")
    except (OSError, asyncio.TimeoutError) as e:
        sys.exit(f"连不上 body {args.host}:{args.port}（{e}）。PC2 上的 body 服务启动了吗？网络选对了吗（--net/--host）？")
    from . import vision
    from .behaviors import Behaviors, FindConfig
    behaviors = Behaviors(
        body,
        grab=(lambda: video.latest()) if video else (lambda: (None, 0)),
        locate=lambda img, desc: vision.locate(img, desc, model=args.vision_model),
        look=lambda img, q: vision.look(img, q, model=args.vision_model),
        chatter=chatter,
        guard=guard,
        report=report, show_boxes=dash.show_boxes if dash else None,
        quiet=args.quiet, find_cfg=FindConfig(hfov_deg=args.hfov))
    executor = Executor(body, report=report, set_current=dash.set_current if dash else None,
                        behaviors=behaviors, guard=guard,
                        memory_path="logs/route_results.jsonl" if args.dashboard else None)
    if executor.memory.interrupted:
        report("info", "发现未结束的历史任务，仅保留记录，不自动续走")
    if dash and video is not None:
        def _do_look(q):
            frame, _ = video.latest()
            if frame is None:
                return "没看到画面", []
            res = vision.look(frame, q, model=args.vision_model)
            return res.answer, res.targets
        dash.on_look = _do_look
    if dash:
        from .panel import Panel
        dash.panel = Panel(body, executor, recorder, guard)
        async def sync_state():
            while True:
                dash.panel.sync(dash)
                await asyncio.sleep(0.2)
        asyncio.create_task(sync_state())
        report("info", f"已连接 body {args.host}:{args.port}")
        if review_routes:
            report("info", "机载实控 · 语音点位路线先核对，可说「阿波罗，撤销计划」。其他控制仍有效。")
    await asyncio.sleep(0.5)
    print(f"已连接 body {args.host}:{args.port}，狗当前{POSTURE_CN.get(body.state.get('posture'), '状态未知')}")
    print(f"大模型 {args.model} / 语音识别 {'本地 SenseVoice' if local else config.ASR_MODEL}")
    print("回车=说话  直接打字=文字指令  /stop  /damp  /state  /q" if recorder else
          "打字下指令  /stop  /damp  /state  /q")

    queue = asyncio.Queue()
    if dash:
        dash.on_command = lambda t: queue.put_nowait(("text", t))
    loop = asyncio.get_running_loop()
    window = QueryWindow(enabled=queries) if local else WakeWindow()
    if args.wake and recorder is not None:
        words = [w.strip() for w in (args.wake_words or "").split(",") if w.strip()] or WAKE_WORDS_DEFAULT
        if dash:
            dash.wake_words = words
            dash.listening = True
            dash.panel.window = window
        print(f"👂 常驻监听中，唤醒词：{'、'.join(words)}", flush=True)
        recorder.in_motion = lambda: ((body.state.get("nav") or {}).get("control") in ("running", "replacing")
                                      or (executor.running and executor.route and executor.active_tool in ("turn", "wait", "speak", "survey", "find", "look")))
        threading.Thread(target=wake_thread,
                         args=(loop, queue, recorder, transcriber, words, window, guard),
                         daemon=True).start()
    else:
        threading.Thread(target=input_thread, args=(loop, queue, recorder, transcriber),
                         daemon=True).start()

    job = None  # 当前指令的"规划+执行"任务；新指令/急停词会把它整个取消

    control_job = None
    progress_speech = None

    async def control(intent, token, ticket=None):
        action = intent["action"]
        ok = False
        try:
            try:
                ok, msg = await asyncio.wait_for(body.call("leg_control", intent),
                                                 18 if action == "replace" else 7)
            except (asyncio.TimeoutError, ConnectionError, OSError):
                msg = "控制回执超时或连接异常，请立即检查并接管"
                if token is executor.control_pending and action in ("replace","resume"):
                    await cancel_job()
                    if body.connected:
                        await body.call("stop", {})
            if token is not executor.control_pending:
                return
            if not ok and action in ("pause", "cancel"):
                await cancel_job()
                if body.connected:
                    stopped, _ = await body.call("stop", {})
                    if not stopped:
                        msg += "，停车未确认，请立即接管"
                    elif "终止" not in msg:
                        msg += "，已请求保护停车，请核对"
                else:
                    msg += "，机载连接中断，请立即接管"
            report("result" if ok else "error", msg)
            print(msg, flush=True)
            if ok and ticket is not None and action == "pause":
                window.replied(ticket, guard)
        finally:
            executor.end_control(token, intent, ok)

    async def report_status(ticket=None):
        # RPC results can precede the heartbeat with the new controller state.
        # Only this background query waits. A stop cancels it in the input loop.
        stamp = body.pong_at
        deadline = time.monotonic() + 2 * HEARTBEAT_INTERVAL
        while body.connected and body.pong_at == stamp and time.monotonic() < deadline:
            await asyncio.sleep(.02)
        if body.pong_at == stamp:
            answer = "未收到新的机载心跳，任务和定位未确认"
        else:
            idle = not executor.running and not (job and not job.done()) and not body.state.get("busy")
            answer = await status_answer(body, executor, idle=idle)
        report("summary", answer)
        print("设备状态", answer, flush=True)
        if not guard.blocked():
            await behaviors.announce(answer)
        if ticket is not None:
            window.replied(ticket, guard)

    async def speak_query(answer, ticket):
        await behaviors.announce(answer)
        if ticket is not None:
            window.replied(ticket, guard)

    async def cancel_job():
        nonlocal job
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        await executor.stop()

    seed = None
    seeding = None

    async def check_here(action, point, key, ticket=None):
        nonlocal seed
        tool = {"seed": "initialize_node", "release_location": "release_location"}.get(action, "verify_node")
        try:
            ok, msg = await body.call(tool, {"place": point} if point else {})
        except OSError:
            ok, msg = False, "连接中断，定位未确认"
        if ok and msg == {"localized": False}:
            if action == "request":
                if point:
                    facing = "朝2号点" if point == "1号点" else f"按地图朝向{dict(key[3])[point]}度"
                    msg = f"尚未定位。请核对机器狗已在{point}{facing}站稳，再唤醒并报点号"
                else:
                    msg = "尚未定位。请按标定朝向站稳，再唤醒并报机器狗所在点号"
                report("info", msg)
                await behaviors.announce(msg)
                seed = {"key": key, "expires": time.monotonic() + guard.remaining() + 30}
                return
            msg = "尚未初始化定位，无法确定当前点位"
        if not isinstance(msg, str):
            ok, msg = False, "定位回执异常，未确认"
        report("result" if ok else "error", msg)
        await behaviors.announce(msg)
        if ok and ticket is not None:
            window.replied(ticket, guard)

    proposal = None

    def map_key(nav):
        return (nav.get("topology"), nav.get("configured_map"),
                (getattr(body, "display", None) or {}).get("layout_id"))

    def announce_preview(msg):
        nonlocal progress_speech
        if not guard.blocked() and not recorder.in_motion():
            if progress_speech and not progress_speech.done():
                progress_speech.cancel()
            progress_speech = asyncio.create_task(behaviors.announce(msg))

    async def propose(text, generation=None):
        nonlocal proposal
        nav = body.state.get("nav") or {}
        try:
            steps = await asyncio.to_thread(planner.propose_route, text,
                                            describe_state(body.state), nav.get("places") or [])
        except Exception:
            report("error", "未得到可验证的完整计划，请重新描述，未执行")
            return
        if generation is not None and generation != window.version:
            return
        preview = " → ".join(describe(n,a) for n,a in steps)
        report("plan", "待确认 " + preview)
        await behaviors.announce("请核对大屏计划，确认后说唤醒词加确认执行")
        if generation is None or generation == window.version:
            proposal = (steps, time.monotonic(), map_key(nav))

    async def handle(text, route=None, ticket=None, question_tool=None):
        nav = body.state.get("nav") or {}
        places = nav.get("places") or []
        aliases = {"前门": "10号点", "后门": "18号点"} if (
            nav.get("topology") == "from_lab2" and nav.get("configured_map") == "lab2"
        ) else None
        point = numbered_destination(text, aliases)
        if question_tool in ("look", "chat"):
            steps, reply, dt = [(question_tool, {"question": text})], "", 0.0
        elif route is not None:
            steps, reply, dt = route, "", 0.0
        elif point is not None:
            target = match_place(point, places)
            if target is None:
                msg = f"地图上没有{point}" if places else "当前没有可用的导航点"
                print(f"✗ {msg}", flush=True)
                report("error", msg)
                await behaviors.announce(msg)
                return
            steps, reply, dt = [("go_to", {"place": target})], "", 0.0
        elif patrol_requested(text):
            steps, reply, dt = [("patrol", {})], "", 0.0
        elif nav.get("topology") and (mentions_numbered_place(text) or "巡航" in text or "巡回" in text):
            msg = "请说开始巡航" if "巡航" in text or "巡回" in text else "请一次说一个目标，例如去五号点"
            print(f"✗ {msg}", flush=True)
            report("error", msg)
            await behaviors.announce(msg)
            return
        else:
            try:
                steps, reply, dt = await asyncio.to_thread(planner.plan, text, describe_state(body.state))
            except Exception as e:
                print(f"✗ 大模型调用失败: {e}")
                report("error", f"大模型调用失败: {e}")
                return
            steps = normalize_steps(steps, text)
            for tool, params in steps:
                if tool == "go_to":
                    target = match_place(params.get("place"), places)
                    if target is None or nav.get("topology"):
                        msg = "请说去几号点，例如去五号点" if nav.get("topology") else "地图上没有这个地点"
                        print(f"✗ {msg}", flush=True)
                        report("error", msg)
                        await behaviors.announce(msg)
                        return
                    params["place"] = target
        print(f"🧠 规划 {len(steps)} 步（{dt:.2f}s）{('：' + reply) if reply else ''}", flush=True)
        plan_txt = " → ".join(describe(n, a) for n, a in steps) or (reply or "（没有可执行的动作）")
        report("plan", f"{plan_txt}（{dt:.1f}s）")
        report("tool", "、".join(n for n, _ in steps) or "（无工具）")
        if not steps:
            print("  （没有可执行的动作）")
            return
        # 自动播报：多步任务或需要看图的任务，先说一声"收到"（单步简单动作不说，免得啰嗦）
        if len(steps) >= 2 and steps[0][0] not in ("speak",) and not any(n == "find" for n, _ in steps[:1]):
            await behaviors.announce("收到")
        await executor.start(steps, route=route is not None)
        submitted = executor.task
        await executor.wait()
        if (ticket is not None and submitted and submitted.done() and not submitted.cancelled()
                and submitted.exception() is None and submitted.result()):
            window.replied(ticket, guard)
        if any(n == "chat" for n, _ in steps) and args.followup:
            ok = window.renew(CHAT_FOLLOWUP_S,
                              max_rounds=CHAT_MAX_ROUNDS,
                              max_total=CHAT_MAX_TOTAL)
            if not ok:
                report("info", "连续对话已达上限，需要重新说唤醒词")
                print("🔒 连续对话已达上限，窗口关闭", flush=True)

    semantic_job = None

    async def classify_named(original, generation):
        meaning = await understand(client, args.model, original)
        queue.put_nowait(("semantic", (generation, original, meaning)))

    def answer_local(query, ticket):
        nonlocal progress_speech
        if progress_speech and not progress_speech.done():
            progress_speech.cancel()
        if query[0] == "status":
            progress_speech = asyncio.create_task(report_status(ticket))
        else:
            report("summary", query[1])
            if not guard.blocked() and not recorder.in_motion():
                progress_speech = asyncio.create_task(speak_query(query[1], ticket))
            else:
                window.replied(ticket, guard)

    try:
        while True:
            kind, text = await queue.get()
            ticket = None
            heard = False
            if local:
                if kind == "mic_retry":
                    # Display-only. Do not queue, execute or send the fragment to a model.
                    if text is not None:
                        window.disarm()
                        proposal = seed = None
                        report("heard", "阿波罗，" + text + "（可能不完整）")
                    report("info", "收音与播报重叠，本段未执行。等恢复监听后请重新说完整指令")
                    continue
                # A remote classification never owns the command loop. In particular
                # it cannot delay a stop or resurrect a proposal after another input.
                if kind != "semantic" and semantic_job and not semantic_job.done():
                    semantic_job.cancel()
                if kind == "end_queries":
                    window.disarm()
                    report("info", "已退出追问，任务保持原状")
                    continue
                if kind == "local_query":
                    # Never allow an unaddressed follow-up into the action router,
                    # including slash commands, proposals, localization or a planner.
                    query = read_query(text, executor, body)
                    if query is None:
                        continue
                    ticket = window.disarm()
                    report("heard", text)
                    answer_local(query, ticket)
                    continue
                if kind in ("local_wake", "semantic"):
                    if kind == "semantic":
                        ticket, text, meaning = text
                        if ticket != window.version or not body.connected:
                            continue
                    else:
                        ticket = window.disarm()
                        report("heard", "阿波罗" + ("，" + text if text else ""))
                        if not text and queries:
                            window.replied(ticket, guard)
                            report("info", "可追问状态、进度或结果。动作请连说阿波罗和指令")
                            continue
                        meaning = local_meaning(text, read_query(text, executor, body))
                        if meaning is None:
                            proposal = None
                            seed = None
                            report("info", "正在判断这句话的意思")
                            semantic_job = asyncio.create_task(classify_named(text, ticket))
                            continue
                    report("meaning", meaning.label + " · " + meaning.source)
                    if meaning.kind == "withdraw":
                        valid = proposal and time.monotonic() - proposal[1] <= 30
                        proposal = seed = None
                        msg = "已撤销待确认计划" if valid else "没有待确认的计划"
                        if executor.running or (body.state.get("nav") or {}).get("busy"):
                            msg += "，原任务不变，要停车请直接喊停"
                        report("result", msg)
                        announce_preview(msg)
                        continue
                    if meaning.kind == "clarify":
                        proposal = seed = None
                        announce_preview(meaning.label)
                        continue
                    if meaning.kind == "query":
                        # Dispatch only to the same deterministic readers as a literal
                        # question, even for a malicious or delayed model response.
                        answer = read_query(meaning.query, executor, body)
                        if not answer:
                            report("error", "无法核对查询类型，未执行")
                            continue
                        answer_local(answer, ticket)
                        continue
                    # In a supervised correction rehearsal the speaker may pause
                    # long enough for the *first half* to become a separate utterance.
                    # Hold an otherwise valid voice route as a proposal as well.
                    nav = body.state.get("nav") or {}
                    review_steps = None
                    if review_routes and meaning.kind == "direct" and not leg_intent(text):
                        places = nav.get("places") or []
                        explicit = numbered_destination(text)
                        if reverse_command(re.sub(r"[，,。.!！?？、\s]", "", text)):
                            if not nav.get("reverse_ready"):
                                proposal = None
                                report("error", "地图缺少反向闭环，未启动巡航")
                                continue
                            review_steps = [("reverse_patrol", {})]
                        elif explicit and explicit in places:
                            review_steps = [("go_to", {"place": explicit})]
                        elif patrol_requested(text):
                            review_steps = [("patrol", {})]
                        elif mentions_numbered_place(text) or re.search("巡航|巡回|巡检", text):
                            try:
                                review_steps = route_plan(text, places)
                            except ValueError:
                                pass  # original path checks seed, stop, edit or a complex proposal
                    if meaning.kind in ("draft", "look", "chat") or review_steps:
                        proposal = seed = None
                        if (executor.running or (job and not job.done()) or body.state.get("busy")
                                or nav.get("busy") or nav.get("control") not in (None, "idle")
                                or executor.control_pending):
                            report("info", "任务处理中，未切换任务")
                            continue
                        if meaning.kind == "draft" or review_steps:
                            steps = review_steps or draft_for_request(text, nav.get("places") or [])
                            if (not steps or map_key(nav)[:2] != ("lab_empty0", "lab_empty")
                                    or nav.get("stop_unconfirmed") or nav.get("held_unfinished")
                                    or nav.get("control") != "idle" or not executor.ready()):
                                msg = ("定位未就绪，未生成可执行计划" if not nav.get("localized")
                                       else "请先核对站姿、地图和点号，未执行")
                                report("error", msg)
                                announce_preview(msg)
                                continue
                            proposal = (steps, time.monotonic(), map_key(nav))
                            preview = " → ".join(describe(n, a) for n, a in steps)
                            report("plan", "待确认 " + preview + " · 30 秒内说「阿波罗，确认执行」或「阿波罗，撤销计划」")
                            msg = ("目标是"+steps[0][1]["place"] if len(steps)==1 and steps[0][0]=="go_to"
                                   else "请核对大屏计划")
                            announce_preview(msg+"，等待确认")
                        else:
                            job = asyncio.create_task(handle(text, ticket=ticket, question_tool=meaning.kind))
                        continue
                    if meaning.kind != "direct" or kind == "semantic":
                        continue
                    kind, heard = "voice", True
                else:
                    version = window.disarm()
                    if kind == "stop_only":
                        ticket = version
            if kind == "eof" or text in ("/q", "/quit"):
                if (body.state.get("nav") or {}).get("control"):
                    await cancel_job()
                elif job is not None:
                    await asyncio.gather(job, return_exceptions=True)
                break
            if not body.connected:
                print("✗ 与 body 的连接已断开，请重启 brain")
                break
            if kind == "ignored":
                report("info", f"（未唤醒）{text}")
                continue
            if kind == "wake":
                report("wake", text)
                continue
            if text == "/state":
                print(body.state)
                continue
            if text == "/damp":
                await cancel_job()
                await body.damp()
                msg = "已请求阻尼急停，可能失去支撑，请现场核实结果"
                print("■ " + msg)
                report("stop", msg)
                continue
            if kind == "text":
                print(f"⌨  「{text}」")
            if not heard:
                report("heard", text)
            if kind == "stop_only":
                if ((body.state.get("nav") or {}).get("control") not in ("running", "replacing")
                        and not (executor.running and executor.route)):
                    continue
                report("info", "导航中识别到明确停车短句")
                text = "/stop"
            if progress_speech and not progress_speech.done():
                progress_speech.cancel()
            stop_patrol = patrol_stop_requested(text)
            intent = leg_intent(text)
            if intent and intent["action"] == "release" and kind != "text":
                report("error", "终止定位只接受操作端文字命令")
                continue
            route = None
            current_nav = body.state.get("nav") or {}
            cmd = re.sub(r"[，,。.!！?？、\s]", "", text)
            idle = not executor.running and not (job and not job.done()) and not body.state.get("busy")
            if status_question(text) and not is_stop(text):
                # Independent speech task. A new stop must never wait for this response.
                progress_speech = asyncio.create_task(report_status(ticket))
                continue
            previous_seed, seed = seed, None
            if seeding and not seeding.done() and not is_stop(text) and text != "/stop":
                report("info", "正在核对定位，其他命令不排队")
                continue
            loc = location_intent(text)
            if (previous_seed and not loc and
                    re.fullmatch(r"(?:确认|确定)(?:[0-9一二两三四五六七八九十]+号[点艇])?(?:就位|对位)?", cmd)):
                if time.monotonic() <= previous_seed["expires"]:
                    seed = previous_seed
                report("info", "没听清点号，请在原时限内重说点号")
                continue
            if loc and not is_stop(text):
                proposal = None
                action, point = loc
                yaws = current_nav.get("node_yaws") or {}
                key = (point, current_nav.get("topology"), current_nav.get("configured_map"),
                       tuple(sorted(yaws.items())))
                if not idle or current_nav.get("control") != "idle" or current_nav.get("busy"):
                    report("error", "任务执行或暂停中，未解除定位" if action == "release_location"
                           else "请先结束任务并站稳，未执行定位")
                    continue
                if action == "reject":
                    msg = "定位口令不明确，未执行。请单独说明操作"
                elif key[1:3] != ("lab_empty0", "lab_empty") or not yaws:
                    msg = "当前地图或机载版本不支持语音定位"
                elif body.state.get("posture") != "standing":
                    msg = "请先让机器狗站稳，定位未确认"
                elif point is not None and point not in yaws:
                    msg = "地图里没有这个点，请核对点号"
                elif action == "reply" and not reply_matches(previous_seed, key, time.monotonic()):
                    msg = "没有匹配的定位请求，请重新说明机器狗所在点并开启定位"
                else:
                    if action == "reply":
                        action = "seed"
                    report("info", "正在核对停稳状态并解除定位" if action == "release_location"
                           else f"核实{point or '当前位置'}，仅原地操作")
                    seeding = job = asyncio.create_task(check_here(action, point, key, ticket))
                    continue
                report("info", msg)
                job = asyncio.create_task(behaviors.announce(msg))
                continue
            if (re.search("逆向|反向|倒序|逆序|反过来|反着|倒着", cmd)
                    and re.search("巡航|巡检|巡回", cmd) and not is_stop(text) and not stop_patrol):
                proposal = None
                if not idle or current_nav.get("control") != "idle":
                    report("error", "请先结束当前任务")
                    continue
                if not reverse_command(cmd):
                    msg = "请单独说逆向巡航一圈"
                elif not current_nav.get("reverse_ready"):
                    msg = "地图缺少反向闭环，未启动巡航"
                elif not executor.ready():
                    msg = "请先确认站姿和定位"
                else:
                    job = asyncio.create_task(handle(text, [("reverse_patrol", {})]))
                    continue
                report("error", msg)
                job = asyncio.create_task(behaviors.announce(msg))
                continue
            if cmd.startswith(("修改后续", "更改后续", "确认修改", "放弃修改")) and not is_stop(text):
                proposal = None
                try:
                    message = executor.edit_tail(cmd)
                    report("plan", message)
                    if not guard.blocked():
                        progress_speech = asyncio.create_task(behaviors.announce("已更新，仍暂停，请核对大屏"))
                except ValueError as exc:
                    report("error", str(exc))
                    if idle and not current_nav.get("localized"):
                        job = asyncio.create_task(behaviors.announce("定位已关闭，没有可修改的任务"))
                continue
            # Read-only queries never preempt motion, call the planner or consume a proposal.
            query = read_query(text, executor, body)
            if query and query[0] != "status":
                progress, answer = query[0] == "progress", query[1]
                report("summary", answer)
                if idle:
                    job = asyncio.create_task(speak_query(answer, ticket))
                elif (progress and current_nav.get("control") == "paused"
                      and not executor.control_pending and not guard.blocked()):
                    progress_speech = asyncio.create_task(speak_query(answer, ticket))
                elif ticket is not None:
                    window.replied(ticket, guard)
                continue
            candidate, proposal = proposal, None
            if cmd == "确认执行":
                if (not candidate or not idle or time.monotonic()-candidate[1]>30
                        or map_key(current_nav)!=candidate[2] or current_nav.get("control")!="idle"
                        or current_nav.get("stop_unconfirmed") or current_nav.get("held_unfinished")
                        or current_nav.get("busy") or executor.control_pending or not executor.ready()
                        or (any(n=="reverse_patrol" for n,_ in candidate[0]) and not current_nav.get("reverse_ready"))
                        or any(a.get("place") not in (current_nav.get("places") or [])
                               for n,a in candidate[0] if n=="go_to")):
                    report("error","没有有效的待确认计划")
                    continue
                route = candidate[0]
            # "停五秒" is a planned wait only inside a fully validated idle route.
            if (current_nav.get("topology") == "lab_empty0" and route is None
                    and (mentions_numbered_place(text) or
                         (re.search("巡航|巡回|巡检", text) and not patrol_requested(text)))
                    and not executor.running and not (job and not job.done())
                    and current_nav.get("control") == "idle" and not current_nav.get("busy")
                    and not intent and not numbered_destination(text)):
                try:
                    route = route_plan(text, current_nav.get("places") or [])
                except ValueError as exc:
                    if idle and eligible_proposal(text, current_nav.get("places") or []):
                        report("info", "正在解析复杂指令，核对计划前不会执行")
                        job = asyncio.create_task(propose(text, window.version if local else None))
                    else:
                        report("error", str(exc))
                    continue
            stopping = text == "/stop" or stop_patrol or (route is None and is_stop(text))
            trial = "control" in (body.state.get("nav") or {})
            navigating = executor.running and executor.active_tool in ("patrol", "reverse_patrol", "go_to")
            if control_job and not control_job.done():
                if stopping and pending_action in ("resume", "replace"):
                    await cancel_job()
                    await body.call("stop", {})
                    report("stop", "恢复期间收到停车，已请求保护停车")
                else:
                    report("info", "正在处理导航控制，请稍后再说")
                continue
            nav_state = body.state.get("nav") or {}
            if trial and navigating and not stopping and not intent:
                point = numbered_destination(text)
                if point and point in nav_state.get("places", []):
                    if nav_state.get("control") == "paused" and point == nav_state.get("destination"):
                        intent = {"action": "resume", "place": point}
                    elif nav_state.get("control") == "paused" and nav_state.get("replace") and executor.active_tool == "go_to":
                        intent = {"action": "replace", "place": point}
            if trial and navigating and (stopping or intent):
                if not intent:
                    intent = {"action": "pause"}
                if intent["action"] == "resume" and not executor.edit_can_resume():
                    report("error", "修改后定位、地图或目标变化，禁止继续，请核对")
                    continue
                pending_action = intent["action"]
                report("info", {"pause": "正在停车", "cancel": "正在取消", "resume": "正在核对原任务",
                                "replace": "正在核对新目标", "release": "正在终止导航"}[pending_action])
                control_job = asyncio.create_task(control(intent, executor.begin_control(), ticket))
                continue
            if intent and intent["action"] == "cancel" and executor.running and executor.route:
                await cancel_job()
                report("stop", "已取消剩余步骤，请核对停稳状态")
                continue
            if intent and not stopping and (trial or intent["action"] != "cancel"):
                report("error", "没有可继续或取消的任务")
                continue
            if stopping:
                # 不等大模型：先停，哪怕上一句还在规划中
                await cancel_job()
                stopped, msg = await body.call("stop", {})
                print(f"{'■' if stopped else '✗'} {msg}", flush=True)
                report("stop" if stopped else "error", msg)
                if not stopped:
                    await behaviors.announce("请立即用遥控器接管")
                    continue
                continue
            if trial and navigating:
                report("info", f"原目标{nav_state.get('destination') or '仍在执行'}，当前未切换目标")
                continue
            if executor.running and executor.route:
                report("info", "组合任务执行中，请先停车再下达新指令")
                continue
            await cancel_job()  # 新指令优先
            job = asyncio.create_task(handle(text, route, ticket))
    finally:
        if semantic_job and not semantic_job.done():
            semantic_job.cancel()
            await asyncio.gather(semantic_job, return_exceptions=True)
        if progress_speech and not progress_speech.done():
            progress_speech.cancel()
            await asyncio.gather(progress_speech, return_exceptions=True)
        await cancel_job()
        await body.close()


def main():
    ap = argparse.ArgumentParser(description="A2 brain：语音/文字 -> 大模型 -> 机器狗")
    ap.add_argument("--net", default=config.DEFAULT_NET, choices=sorted(config.NETWORKS),
                    help="连 PC2 用哪套网络（见 brain/config.py NETWORKS）")
    ap.add_argument("--host", default=config.BODY_HOST, help="直接指定 body 地址，优先于 --net")
    ap.add_argument("--port", type=int, default=config.BODY_PORT)
    ap.add_argument("--model", default=config.LLM_MODEL)
    ap.add_argument("--chat-model", default=config.LLM_MODEL,
                    help="闲聊用的对话模型（默认使用配置中的规划模型）")
    ap.add_argument("--followup", action="store_true",
                    help="允许聊天后不喊唤醒词继续说（默认关闭：每次应答完都要重新唤醒）")
    ap.add_argument("--mic", default=config.MIC_DEVICE)
    ap.add_argument("--no-mic", action="store_true")
    ap.add_argument("--dashboard", action="store_true", help="同时启动演示大屏")
    ap.add_argument("--video", default="multicast", choices=["multicast", "relay", "off"],
                    help="视频来源（find 和大屏都用）：multicast=有线直收组播；relay=WiFi 下由 PC2 转发；off=不接视频")
    ap.add_argument("--iface-addr", default="192.168.123.222", help="multicast 模式下服务器在 123 网段的地址")
    ap.add_argument("--bind", default="127.0.0.1", help="大屏监听地址")
    ap.add_argument("--dash-port", type=int, default=8080)
    ap.add_argument("--vision-model", default="qwen3.5-omni-flash", help="find 用的云端视觉模型")
    ap.add_argument("--hfov", type=float, default=110.0, help="相机水平视场角（度），find 对准时用，待标定")
    ap.add_argument("--quiet", action="store_true", help="关闭狗的自动播报")
    ap.add_argument("--silence", type=float, default=1.4,
                    help="说完后静音多少秒算一句结束（默认 1.4，调大可接住更长的停顿）")
    ap.add_argument("--max-record", type=float, default=20.0,
                    help="单句最长录音秒数（默认 20）")
    ap.add_argument("--wake", action="store_true",
                    help="常驻监听：听到唤醒词后才接收指令（默认关闭，按回车说话）")
    ap.add_argument("--wake-words", default="",
                    help="唤醒词，逗号分隔（默认：阿波罗）")
    ap.add_argument("--local-wake", action="store_true",
                    help="配合 --wake，本机转写，每句唤醒，运动中允许短停")
    ap.add_argument("--local-queries", action="store_true",
                    help="仅配合 --local-wake，额外开启 10 秒本地只读追问")
    ap.add_argument("--review-voice-routes", action="store_true",
                    help="原地改口验收用，明确的语音点位路线也先出待确认计划")
    args = ap.parse_args()
    args.host = args.host or config.NETWORKS[args.net]
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        print("\n退出")


if __name__ == "__main__":
    main()
