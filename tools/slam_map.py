#!/usr/bin/env python3
"""通过 unitree_sdk2 调用宇树 slam_operate 服务（在 PC2 上运行）

官方接口（SLAM 导航服务接口，service=slam_operate，version=1.0.0.1）：
    1801  开始建图    data={"slam_type":"indoor"}
    1802  结束建图    data={"data":{"address":"/home/unitree/example_new_map.pcd"}}
    1804  初始化位姿  data={x,y,z,q_x,q_y,q_z,q_w,address}
    1102  位姿导航    data={"targetPose":{x,y,z,q_x,q_y,q_z,q_w},"mode":1}
    1201  暂停导航    data={}
    1202  恢复导航    data={}
    1901  关闭 SLAM   data={}

用法（在 PC2 上，必须在仓库根目录下让 SDK 可导入）：
    cd ~/lhm/A2-dog
    PYTHONPATH=$PWD python3 tools/slam_map.py eth0 1801 '{"slam_type":"indoor"}'
    PYTHONPATH=$PWD python3 tools/slam_map.py eth0 watch 60
    PYTHONPATH=$PWD python3 tools/slam_map.py eth0 1802 '{"data":{"address":"/home/unitree/example_new_map.pcd"}}'

注意：
- 建图期间用遥控器带狗走，别跑 brain（唤醒词会误触发）
- 结束建图必须给 address（pcd 保存路径），否则地图不会落盘
"""
import json
import os
import sys
import time

SERVICE = "slam_operate"
KEY_TOPIC = "rt/slam_key_info"

# PC2 上 SDK 是跟着代码拷过去的：~/lhm/A2-dog/unitree_sdk2py
for _p in ("~/lhm/A2-dog", "/home/unitree/lhm/A2-dog", "~/lhm/A2-dog/unitree_sdk2_python"):
    _p = os.path.expanduser(_p)
    if os.path.isdir(os.path.join(_p, "unitree_sdk2py")):
        sys.path.insert(0, _p)
        break

from unitree_sdk2py.core.channel import (  # noqa: E402
    ChannelFactoryInitialize,
    ChannelSubscriber,
)
from unitree_sdk2py.rpc.client import Client  # noqa: E402

_inited = False


def _init(iface: str) -> None:
    global _inited
    if not _inited:
        ChannelFactoryInitialize(0, iface)
        _inited = True


def call(iface: str, api_id: int, payload: str) -> int:
    _init(iface)

    cli = Client(SERVICE)          # 内部已建好 request 发布 / response 订阅
    cli.SetTimeout(10.0)
    cli._RegistApi(api_id, 0)      # 不注册的话 _Call 会直接返回"API 未注册"

    print(f"→ api_id={api_id}  data={payload}")
    code, data = cli._Call(api_id, payload)

    print(f"← status.code = {code}")
    if data is None:
        print("✗ 没有收到响应（服务没在跑？网卡不对？api_id 不对？）")
        return 1

    try:
        parsed = json.loads(data)
    except (ValueError, TypeError):
        print(f"✗ 服务回执无法解析：{data!r}")
        return 2

    print(json.dumps(parsed, ensure_ascii=False, indent=2))
    if code != 0 or not isinstance(parsed, dict) or parsed.get("succeed") is not True:
        print("✗ 服务未确认成功")
        return 2
    return 0


def watch(iface: str, seconds: float = 15.0) -> int:
    from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

    _init(iface)

    def _on_key(msg):
        print(f"[key_info] {msg.data}")

    sub = ChannelSubscriber(KEY_TOPIC, String_)
    sub.Init(_on_key, 10)

    print(f"监听 {KEY_TOPIC} {seconds:.0f} 秒（Ctrl-C 结束）…")
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    return 0


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 0

    iface = args[0] if args[0] != "watch" else "eth0"

    if args[0] == "watch" or (len(args) >= 2 and args[1] == "watch"):
        secs = float(args[2]) if len(args) > 2 else 15.0
        return watch(iface, secs)

    if len(args) < 2:
        print(__doc__)
        return 0

    api_id = int(args[1])
    payload = args[2] if len(args) > 2 else "{}"
    json.loads(payload)  # 先校验格式
    return call(iface, api_id, payload)


if __name__ == "__main__":
    sys.exit(main())
