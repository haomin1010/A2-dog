"""Parse complete waypoint instructions locally, before dispatching any skill."""
import re

from .tools import sanitize
from .waypoints import _clean, _NUMBER, _PLACE, numbered_place

_GO = re.compile(r"(?:前往|去|走到|回到|返回|导航到|到)(" + _PLACE.pattern + ")")
_WAIT = re.compile(rf"(?:原地)?(?:等待|等|停留|停顿|停|休息)({_NUMBER})秒钟?")
_TURN = re.compile(r"(?:原地)?(?:向|往)?(左|右)?(?:转|旋转)(?:一|1)圈")
_SAY = re.compile(r"(?:播报|说一句|说)([一-鿿A-Za-z0-9]{1,30}?)(?=[,、。;]|然后|接着|最后|再|$)")
_JOIN = re.compile(r"[,、。;]*(?:之后|以后|后)?[,、。;]*(?:然后|接着|最后|随后)?[,、。;]*再?")
_PREFIX = re.compile(r"(?:阿波罗[,、]?)?(?:请你|请|麻烦你|麻烦)?(?:首先|先)?[,、]?")
_INVALID = "请按顺序说完整动作，例如先去四号点，等五秒，再去八号点"


_SCAN = (r"(?:(?:原地)?(?:旋转|转)(?:一|1)圈[,、]?(?:再)?)?"
         r"(?:看看|看一下|看一看|数一数|数数|统计|清点|环视|扫描|查看)?(?:一下)?"
         r"(?:周围|附近|四周|现场|周边|这里|那里)?(?:一共)?"
         r"(?:的人数|人数|人员数量|人有多少|(?:有)?(?:几个|几位|多少个?|几名)(?:人|同学|人员))")
_SURVEY = re.compile(_SCAN)
_GROUP = re.compile(r"(?:分别|依次)?(?:去|前往|到|走到|导航到)(?P<points>" + _PLACE.pattern
                    + r"(?:(?:和|与|以及|、|,|还有)" + _PLACE.pattern + r")+)"
                    + r"[,、]?(?:分别|各自|各|都|依次)?[,、]?" + _SCAN)
_SUMMARY = re.compile(r"[,、。]?(?:然后|最后|再)?[,、]?(?:(?:告诉我|比较一下|对比一下|看看)?"
                      r"(?:哪个点|哪里|哪边|哪个地方|哪个位置)(?:的)?人(?:数)?更多|"
                      r"(?:汇总|总结|报告|播报)(?:一下)?(?:统计|每个点的|各点的)?(?:情况|结果|人数))$")
_OBSERVE = re.compile(r"(看看|看一下|看一看|观察一下|找一下|找一找|寻找|找)([^,、。;]{1,30}?)(?=[,、。;]|然后|最后|接着|再|$)")
_PATROL_STEP = re.compile(r"(?:开始)?(?:巡航|巡回|巡检)(?:一圈|1圈)?")
ROUTE_TOOLS = {"go_to", "wait", "speak", "turn", "look", "find", "survey", "patrol"}


def route_plan(text, places):
    """Only a route starting with an explicit destination may authorize motion."""
    line = _PREFIX.sub("", _clean(text), count=1).removesuffix("吧")
    line = _SUMMARY.sub("", line)
    group = _GROUP.fullmatch(line)
    if group:
        points = [numbered_place(m[0]) for m in _PLACE.finditer(group["points"])]
        if len(points) > 4 or any(p not in places for p in points):
            raise ValueError("请确认全部点号存在，一次最多环视四处")
        return [action for p in points for action in
                (("go_to", {"place":p}), ("survey", {"description":"人", "face":False}))]
    steps = []
    while line:
        if len(steps) >= 8:
            raise ValueError("一次最多安排八步")
        if m := _GO.match(line):
            place = numbered_place(m[1])
            if place not in places:
                raise ValueError(f"地图上没有{place}，整条计划未执行")
            name, args = "go_to", {"place": place}
        elif m := _PATROL_STEP.match(line):
            name, args = "patrol", {}
        elif not steps:
            raise ValueError(_INVALID)
        elif m := _WAIT.match(line):
            seconds = int(numbered_place(m[1] + "号点")[:-2])
            if not 1 <= seconds <= 30:
                raise ValueError("请指定一到三十秒的等待时间")
            name, args = "wait", {"seconds": seconds}
        elif m := _SURVEY.match(line):
            name, args = "survey", {"description":"人", "face":False}
        elif m := _OBSERVE.match(line):
            if re.search(r"号点|别动|停|不要|转圈|巡航|巡回|转一圈", m[2]):
                raise ValueError(_INVALID)
            if m[1].startswith(("找","寻找")):
                name, args = "find", {"description":m[2]}
            else:
                name, args = "look", {"question":m[2]}
        elif m := _TURN.match(line):
            name = "turn"
            args = {"direction": "right" if m[1] == "右" else "left", "angle_deg": 360}
        elif m := _SAY.match(line):
            if re.search(r"阿波罗|号点|不要|别动|停|站住|转圈|巡回|巡航|stop", m[1], re.I):
                raise ValueError("播报内容不能包含控制口令")
            name, args = "speak", {"text": m[1]}
        else:
            raise ValueError(_INVALID)
        steps.append((name, sanitize(name, args)))
        line = line[m.end():]
        if line:
            join = _JOIN.match(line)
            if join.end() == len(line) or (not join.end() and _GO.match(line)):
                raise ValueError(_INVALID)
            line = line[join.end():]
    if not steps:
        raise ValueError(_INVALID)
    return steps


def validate_proposal(text, places, calls):
    """Model suggestions stay inside explicitly named destinations and skills."""
    line = _clean(text)
    points = [numbered_place(m[0]) for m in _PLACE.finditer(line)]
    if not points or any(p not in places for p in points) or not 1 <= len(calls) <= 8:
        raise ValueError(_INVALID)
    if re.search(r"不要|别|取消|不去|不用|不想|禁止|停止|停下|急停|站住|假如|如果|能否|是否", line):
        raise ValueError(_INVALID)
    checks = {"turn":r"转|旋转", "survey":r"统计|人数|环视|几[个位名]|多少|清点|数一数|数数",
              "find":r"找|搜寻|寻找", "look":r"看|观察|检查|识别|拍|什么|查看",
              "patrol":r"巡航|巡回|巡检", "speak":r"播报|说|喊", "wait":r"等|停留|休息"}
    result = []
    for name, raw in calls:
        if name not in ROUTE_TOOLS or not isinstance(raw,dict):
            raise ValueError(_INVALID)
        if name in checks and not re.search(checks[name],line):
            raise ValueError("模型增加了未要求的动作")
        if name == "go_to":
            raw = {"place":numbered_place(raw.get("place"))} if isinstance(raw.get("place"),str) else {}
        if name == "survey":
            raw = {"description":"人","face":False,**raw}
            if raw["face"] is not False:
                raise ValueError(_INVALID)
        args = sanitize(name, raw)
        if args != raw or any(isinstance(v,bool) for k,v in raw.items() if k!="face"):
            raise ValueError(_INVALID)
        if name == "turn" and args["angle_deg"] > 360:
            raise ValueError(_INVALID)
        if name == "speak" and args["text"] not in line:
            raise ValueError("不能在执行前编造播报结果")
        result.append((name,args))
    if [a["place"] for n,a in result if n=="go_to"] != points:
        raise ValueError("计划点号或顺序不匹配")
    return result


def eligible_proposal(text, places):
    line = _clean(text)
    points = [numbered_place(m[0]) for m in _PLACE.finditer(line)]
    return (bool(points) and all(p in places for p in points)
            and re.search(r"去|前往|到|返回",line)
            and re.search(r"看|找|统计|清点|环视|检查|人数|观察|巡航|巡回|巡检|搜寻|识别|几个人|多少人", line)
            and not re.search(r"别|不|取消|停|站住|是否|如果|假如|能否|吗",line))
