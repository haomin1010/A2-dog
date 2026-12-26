"""Read-only status answers. No planner, movement tools or initialization."""
import asyncio
import re
import time


def status_question(text):
    # Match the whole question only. Never swallow a stop or a compound command.
    cmd = re.sub(r"[，,。.!！?？、：:\s]", "", text)
    return bool(re.fullmatch(
        r"(?:请问|请你|请|麻烦你|帮我)?(?:说一下|说说|汇报一下|汇报|查询一下|查询|查看|检查一下)?"
        r"(?:你|机器狗|设备)?(?:现在|当前|目前)?(?:的)?(?:是|处于|处在)?"
        r"(?:(?:什么|啥|哪个)?(?:设备|运行|导航|工作|定位)?状态(?:怎么样|如何)?"
        r"|(?:还有|有没有|有没|是否有|有|完成了?)定位"
        r"|定位(?:还|是否|有没有|有|开没)?(?:开着|开启着|打开着|开启|打开|开|在|有效|正常|成功|完成|好了)"
        r"|还能(?:继续)?(?:巡航|巡回|导航)|能否继续(?:巡航|导航)"
        r"|在哪里|在哪儿|在几号点|在哪个点)"
        r"(?:了|着)?(?:吗|么|呢|没有|没)?", cmd))


def online(body):
    return body.connected and body.pong_at and 0 <= time.monotonic() - body.pong_at < 1.


async def status_answer(body, executor, *, idle):
    if not online(body):
        return "机载连接或心跳异常，定位和任务状态未确认"
    nav = body.state.get("nav") or {}
    # Never contend with motion, stop or resume on the DDS control client.
    probe = None
    if (idle and nav.get("status_probe") and nav.get("control") == "idle"
            and not (nav.get("busy") or nav.get("stop_unconfirmed") or nav.get("held_unfinished"))):
        try:
            ok, reply = await asyncio.wait_for(body.call("read_location", {}), 3)
            probe = reply if ok and reply in ("on", "off") else "unknown"
        except (OSError, asyncio.TimeoutError):
            probe = "unknown"
    if not online(body):
        return "机载连接或心跳异常，定位和任务状态未确认"
    state = body.state
    nav = state.get("nav") or {}
    pose = nav.get("pose") or {}
    valid = (nav.get("localized") and nav.get("configured_map")
             and nav.get("configured_map") == nav.get("localization_map")
             and 0 <= pose.get("age", 99) + time.monotonic() - body.pong_at < 1.5)
    if nav.get("stop_unconfirmed"):
        return "上次停车未确认，请立即用遥控器接管，定位待核实"
    posture = {"standing":"站立", "lying":"趴下"}.get(state.get("posture"), "姿态未确认")
    control = nav.get("control")
    dest = nav.get("destination")
    target = f"目标{dest}" if dest else ""
    if executor.control_pending or control in ("stopping", "resuming", "replacing"):
        task = "导航控制确认中"
    elif control == "paused":
        task = "已暂停，" + target + ("，可说继续" if valid and dest and posture == "站立" else "")
    elif control == "cancelled":
        task = "任务已取消，底层仍暂停，不能续走，请操作端处理"
    elif nav.get("busy") or control == "running":
        task = "正在导航" + ("，" + target if target else "")
    elif nav.get("held_unfinished"):
        task = "旧导航未释放，请操作端核实"
    elif executor.running or state.get("busy") not in (None, "", "read_location"):
        task = "任务执行中"
    elif nav.get("last_control_failure"):
        task = "上次" + nav["last_control_failure"] + "未确认，原任务已终止，不能续走"
    else:
        task = "当前无执行任务，没有可续走的任务"
    if valid and probe in (None, "on"):
        location = "定位有效" + (f"，在{nav['node']}附近" if nav.get("node") else "")
    elif probe == "off" and not nav.get("localized") and not pose:
        location = "定位未开启，请在已知点站稳后重新定位"
    else:
        location = "定位未确认，请核对定位和回执"
    return f"{posture}，{task}，{location}"
