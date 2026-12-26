"""PC2 read-only recorder for SLAM RPCs, navigation state and measured odometry."""
import argparse
import asyncio
import json
import math
import time
from collections import Counter
from pathlib import Path


async def capture(seconds, output):
    import websockets
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
    from unitree_sdk2py.core.channel_name import ChannelType, GetClientChannelName
    from unitree_sdk2py.idl.unitree_api.msg.dds_ import Request_, Response_
    from unitree_sdk2py.idl.unitree_go.msg.dds_ import SportModeState_

    loop = asyncio.get_running_loop()
    counts = Counter()
    last_odom = 0
    subscribers = []

    def record(kind, payload, timestamp):
        counts[kind] += 1
        row = dict(t_ns=timestamp, kind=kind, seq=counts[kind], data=payload)
        output.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rpc(msg):
        stamp = time.monotonic_ns()
        identity = msg.header.identity
        if isinstance(msg, Request_):
            kind = "request"
            data = dict(parameter=msg.parameter)
        else:
            kind = "reply"
            data = dict(code=msg.header.status.code, response=msg.data)
        data.update(api=identity.api_id, id=identity.id)
        loop.call_soon_threadsafe(record, kind, data, stamp)

    def odometry(msg):
        nonlocal last_odom
        now = time.monotonic_ns()
        if now - last_odom >= 50000000:
            last_odom = now
            data = dict(x=msg.position[0], y=msg.position[1], vx=msg.velocity[0],
                        vy=msg.velocity[1], yaw_speed=msg.yaw_speed)
            loop.call_soon_threadsafe(record, "odom", data, now)

    async def listen(port):
        async with websockets.connect(f"ws://127.0.0.1:{port}", ping_interval=None) as ws:
            record("connected", port, time.monotonic_ns())
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") in ("pos_info", "ctrl_info", "task_result", "collision"):
                    record(msg["type"], msg, time.monotonic_ns())
            raise ConnectionError(f"WebSocket {port} closed")

    ChannelFactoryInitialize(0, "eth0")
    tasks = []
    try:
        for channel, message, handler in (
            (GetClientChannelName("slam_operate", ChannelType.SEND), Request_, rpc),
            (GetClientChannelName("slam_operate", ChannelType.RECV), Response_, rpc),
            ("rt/sportmodestate", SportModeState_, odometry),
        ):
            sub = ChannelSubscriber(channel, message)
            sub.Init(handler, 100)
            subscribers.append(sub)
        record("start", time.time_ns(), time.monotonic_ns())
        tasks = [asyncio.create_task(listen(port)) for port in (18082, 18083)]
        done, _ = await asyncio.wait(tasks, timeout=seconds, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        for sub in subscribers:
            sub.Close()
        await asyncio.gather(*tasks, return_exceptions=True)
        print(dict(counts), flush=True)
    if counts["connected"] != 2 or not counts["ctrl_info"] or not counts["odom"]:
        raise RuntimeError("Missing navigation state or odometry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or not 0 < args.seconds <= 600:
        parser.error("Duration must be in (0, 600] seconds")
    with args.output.open("x", encoding="utf-8", buffering=1) as stream:
        asyncio.run(capture(args.seconds, stream))
