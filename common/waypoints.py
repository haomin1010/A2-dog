"""解析口语点号和明确的巡航指令。"""
import re
import unicodedata


_DIGITS = dict(zip("一二三四五六七八九", range(1, 10)))
_DIGITS["两"] = 2
_CHINESE_DIGITS = "一二两三四五六七八九"
_NUMBER = rf"[0-9]{{1,3}}|[{_CHINESE_DIGITS}]?十[{_CHINESE_DIGITS}]?|[零{_CHINESE_DIGITS}]"
_PLACE = re.compile(rf"第?({_NUMBER})号点(?:位)?")
_PREFIX = r"(?:阿波罗[，,、:：]?)?(?:请(?:你)?|麻烦(?:你)?)?"
_COMMAND = re.compile(_PREFIX + r"(?:去|前往|到|走到|回到|返回|导航到)(.+?)(?:吧|一下)?")
_PATROL = re.compile(_PREFIX + r"(?:开始)?(?:巡航|巡回)(?:一圈|1圈)?(?:吧|一下)?")
_STOP_PATROL = re.compile(_PREFIX + r"(?:结束|停止|取消|停下)(?:巡航|巡回)(?:吧|一下)?")


def _clean(text):
    return "".join(unicodedata.normalize("NFKC", text or "").split()).strip("，,。.!！？?、：:")


def numbered_place(text):
    match = _PLACE.fullmatch(_clean(text))
    if not match:
        return None
    raw = match[1]
    if raw.isdecimal():
        number = int(raw)
    elif "十" in raw:
        tens, _, ones = raw.partition("十")
        number = 10 * _DIGITS.get(tens, 1) + _DIGITS.get(ones, 0)
    else:
        number = _DIGITS.get(raw, 0)
    return f"{number}号点"


def numbered_destination(text, aliases=None):
    """处理单一、明确的点号或地点别名指令。"""
    match = _COMMAND.fullmatch(_clean(text))
    if not match:
        return None
    destination = match[1]
    return (aliases or {}).get(destination) or numbered_place(destination)


def mentions_numbered_place(text):
    return _PLACE.search(_clean(text)) is not None


def patrol_requested(text):
    return _PATROL.fullmatch(_clean(text)) is not None


def patrol_stop_requested(text):
    return _STOP_PATROL.fullmatch(_clean(text)) is not None


def match_place(place, places):
    place = (place or "").strip()
    if not place:
        return None
    if place in places:
        return place
    number = numbered_place(place)
    if number is not None:
        return next((name for name in places if numbered_place(name) == number), None)
    hits = [name for name in places if numbered_place(name) is None and (name in place or place in name)]
    return hits[0] if len(hits) == 1 else None


def leg_intent(text):
    """Only explicit commands may resume the current task."""
    t = _clean(text)
    if t == "/terminate-nav":
        return {"action": "release"}
    if re.fullmatch(_PREFIX + r"(?:取消|结束)(?:任务|导航|巡回|巡航)", t):
        return {"action": "cancel"}
    match = re.fullmatch(_PREFIX + r"(?:继续|恢复)(巡回|巡航|导航|任务)?(?:吧)?", t)
    if match:
        return {"action": "resume", "patrol": match[1] in ("巡回", "巡航")}
    match = re.fullmatch(_PREFIX + r"继续((?:去|前往|到).+)", t)
    if match and (point := numbered_destination(match[1])):
        return {"action": "resume", "place": point}
    return None
