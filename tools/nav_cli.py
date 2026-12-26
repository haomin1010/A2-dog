"""SLAM 导航现场工具：在 PC2 上运行（直接访问本机导航服务，不经过 body）。

    python3 tools/nav_cli.py status                      # 定位是否开启、当前位姿、电量、导航状态（只读）
    python3 tools/nav_cli.py watch                       # 持续打印位姿/导航/障碍/到点结果（只读，Ctrl-C 退出）
    python3 tools/nav_cli.py localize lab_v1             # 1006 自动定位（狗要站着、静止）
    python3 tools/nav_cli.py localize lab_v1 --at 0 0 0  # 1004 指定位姿定位：x y yaw(度)
    python3 tools/nav_cli.py mark 门口                   # 把狗当前的位置和朝向记为「门口」
    python3 tools/nav_cli.py places                      # 列出已标记地点和离当前位置的距离
    python3 tools/nav_cli.py unmark 门口
    python3 tools/nav_cli.py goto 门口 [--speed 0.3] [--mode 1]   # ⚠ 狗会走！Ctrl-C = 暂停导航
    python3 tools/nav_cli.py goto --xy 1.0 0.5 [--yaw 90]          # 去一个坐标（测试用）
    python3 tools/nav_cli.py pause | resume | terminate  # 1201 / 1202 / 1901（terminate 会关闭定位）

地点表默认 data/places.json（和 body 用的是同一个文件，标记后 body 不用重启）。
"""
import argparse
import asyncio
import math
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from body.nav import (NavError, PcdSlamNav, Places, SlamNav, err_text, planar_dist,  # noqa: E402
                      pose_from_xyyaw, quat_yaw, target_pose)
from body.topology import TopologyPlaces  # noqa: E402


def fmt_pose(p):
    if p is None:
        return "无（未定位）"
    return f"x={p['x']:.2f} y={p['y']:.2f} yaw={math.degrees(p['yaw']):.0f}°（{p['age']:.1f}s 前，地图 {p.get('map') or '?'}）"


def fmt_ctrl(c):
    if not c:
        return "无"
    sm = c.get("stateMachine") or {}
    obs = c.get("obsInfo") or {}
    pr = c.get("progress") or {}
    return (f"状态 {sm.get('state')} 控制器 {sm.get('ctrName')} 暂停={sm.get('isPause')} "
            f"到达={c.get('is_arrived')} 障碍={obs.get('state')} 进度={pr.get('completion_percentage', 0):.0%}")


async def with_status(nav, seconds=2.5):
    """启动状态订阅并等一会儿收数据。"""
    await nav.start()
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        if nav.pose() is not None and nav.ctrl() is not None:
            break
        await asyncio.sleep(0.1)


async def cmd_status(nav, places, args):
    try:
        print("定位已开启:", nav.is_localized())
    except NavError as e:
        print("导航接口不可用:", e)
        return 1
    await with_status(nav)
    print("WebSocket:", {k: ("已连接" if v else "未连接") for k, v in nav.ws_ok.items()})
    print("当前位姿:", fmt_pose(nav.pose()))
    print("导航状态:", fmt_ctrl(nav.ctrl()))
    col = nav.collision()
    if col and col["age"] < 2:
        print("障碍提示:", err_text(col["code"]))
    print(f"地点表: {places.path}（地图「{places.map or '未设置'}」）地点 {places.names() or '无'}")
    return 0


async def cmd_watch(nav, places, args):
    await nav.start()
    seq = nav.result_seq
    print("只读监视中，Ctrl-C 退出")
    while True:
        await asyncio.sleep(0.5)
        col = nav.collision()
        col_s = f" | 障碍 {err_text(col['code'])}" if col and col["age"] < 1 else ""
        print(f"{time.strftime('%H:%M:%S')} 位姿 {fmt_pose(nav.pose())}{col_s}")
        print(f"         导航 {fmt_ctrl(nav.ctrl())}")
        r = nav.result_since(seq)
        if r is not None:
            seq = nav.result_seq
            print(f"  >>> 到点结果: 到达={r.get('is_arrived')} {err_text(r.get('errorCode'))} {r.get('info', '')}")


async def wait_pose(nav, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        p = nav.pose()
        if p is not None and p["age"] < 1.0:
            return p
        await asyncio.sleep(0.2)
    return None


async def cmd_localize(nav, places, args):
    await nav.start()
    print("⚠ 定位期间狗要站着并保持静止，直到成功")
    t0 = time.monotonic()
    try:
        if args.at:
            x, y, yaw = args.at
            print(f"1004 指定位姿定位：地图 {args.map}，({x}, {y}) {yaw}°")
            await asyncio.to_thread(nav.localize_at, args.map, pose_from_xyyaw(x, y, math.radians(yaw)))
        else:
            print(f"1006 自动定位：地图 {args.map}")
            await asyncio.to_thread(nav.localize_auto, args.map)
    except NavError as e:
        print("✗", e)
        return 1
    print(f"接口返回成功（{time.monotonic() - t0:.1f}s），等待定位位姿…")
    p = await wait_pose(nav, 30)
    if p is None:
        print("✗ 30 秒内没收到 pos_info。用 status 看看 1936 是否为 true，记下现象")
        return 1
    print("✓ 定位成功:", fmt_pose(p))
    print("  请对照实际位置确认；遥控挪动狗时用 watch 看位姿是否跟着变")
    return 0


async def cmd_localize_node(nav, places, args):
    name, target = places.find(f"{args.number}号点")
    if target is None:
        print(f"拓扑中没有 {args.number} 号点")
        return 1
    print(f"请保持三号在{name}静止，机头对准拓扑标定朝向。", flush=True)
    await nav.start()
    try:
        await asyncio.to_thread(nav.localize_at, places.map, target)
    except NavError as exc:
        print(f"初始化定位失败 {exc}")
        return 1
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        p = nav.pose()
        if p and p["age"] < 1.0 and p["map"] == places.map:
            if planar_dist(p, target) <= places.node_radii[name] and await asyncio.to_thread(nav.is_localized):
                print(f"定位成功 {name}，{fmt_pose(p)}")
                return 0
        await asyncio.sleep(0.2)
    print(f"定位未确认，请核对三号是否在{name}并朝向正确。最新位姿 {fmt_pose(nav.pose())}")
    return 1


async def cmd_mark(nav, places, args):
    await nav.start()
    p = await wait_pose(nav, 3)
    if p is None:
        print("✗ 没有定位位姿，先 localize")
        return 1
    data = places.load()
    data = {"map": data.get("map", ""), "places": dict(data.get("places", {}))}
    cur_map = p.get("map") or ""
    if data["map"] and cur_map and data["map"] != cur_map:
        if not args.force:
            print(f"✗ 地点表属于地图「{data['map']}」，当前定位在「{cur_map}」。换地图要清空旧地点，确认的话加 --force")
            return 1
        data = {"map": cur_map, "places": {}}
    data["map"] = data["map"] or cur_map
    if not data["map"]:
        print("✗ pos_info 里没有地图名（pcdName），无法记录")
        return 1
    data["places"][args.name] = {k: round(v, 4) for k, v in target_pose(p).items()}
    places.save(data)
    print(f"✓ 已标记「{args.name}」：{fmt_pose(p)}")
    print(f"  地点表 {places.path}：{'、'.join(data['places'])}")
    return 0


async def cmd_places(nav, places, args):
    await nav.start()
    p = await wait_pose(nav, 2)
    data = places.load()
    print(f"地点表 {places.path}，地图「{data.get('map') or '未设置'}」")
    for name, tp in data["places"].items():
        dist = f"，离当前 {planar_dist(p, tp):.2f} 米" if p else ""
        print(f"  {name}: x={tp['x']:.2f} y={tp['y']:.2f} yaw={math.degrees(quat_yaw(tp)):.0f}°{dist}")
    if not data["places"]:
        print("  （空）")
    return 0


async def cmd_unmark(nav, places, args):
    data = places.load()
    if args.name not in data["places"]:
        print(f"没有「{args.name}」")
        return 1
    data = {"map": data["map"], "places": {k: v for k, v in data["places"].items() if k != args.name}}
    places.save(data)
    print(f"已删除「{args.name}」，剩余 {list(data['places']) or '无'}")
    return 0


async def cmd_goto(nav, places, args):
    await nav.start()
    p = await wait_pose(nav, 3)
    if p is None:
        print("✗ 没有定位位姿，先 localize")
        return 1
    if args.xy:
        target = pose_from_xyyaw(args.xy[0], args.xy[1], math.radians(args.yaw or 0.0))
        label = f"({args.xy[0]}, {args.xy[1]})"
    else:
        name, target = places.find(args.place or "")
        if target is None:
            print(f"✗ 没有地点「{args.place}」，已标记：{places.names() or '无'}")
            return 1
        label = name
    dist = planar_dist(p, target)
    if dist > args.max_dist:
        print(f"✗ 目标 {dist:.1f} 米，超过 --max-dist {args.max_dist}")
        return 1
    print(f"⚠ 狗将导航去 {label}：{dist:.2f} 米，速度 {args.speed}，{'停障' if args.mode == 1 else '绕障'}。"
          f"遥控器拿好。Ctrl-C = 暂停导航")
    # Ctrl-C 明确转成取消本协程，保证一定走到下面的「暂停导航」
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGINT, asyncio.current_task().cancel)
    seq = nav.result_seq
    t0 = time.monotonic()
    goto_fut = asyncio.ensure_future(asyncio.to_thread(nav.goto, target, args.mode, args.speed))
    try:
        await asyncio.shield(goto_fut)
        seq = nav.result_seq
        while True:
            await asyncio.sleep(0.5)
            cur = nav.pose()
            d = planar_dist(cur, target) if cur else float("nan")
            print(f"  {time.monotonic() - t0:5.1f}s 剩 {d:.2f} 米 | {fmt_ctrl(nav.ctrl())}")
            r = nav.result_since(seq)
            if r is not None:
                ok = r.get("is_arrived")
                print(f"{'✓ 到达' if ok else '✗ 未到达'}：{err_text(r.get('errorCode'))} 误差 {d:.2f} 米，"
                      f"用时 {time.monotonic() - t0:.1f}s")
                return 0 if ok else 1
    except NavError as e:
        print("✗ 导航请求失败:", e)
        return 1
    except asyncio.CancelledError:
        if not goto_fut.done():
            print("\n… 1106 请求还没返回，等它落地再暂停")
            await asyncio.wait([goto_fut], timeout=12.0)
        print("\n■ 暂停导航（1201）")
        try:
            nav.pause()
            print("  已暂停。继续走：resume；彻底结束并关闭定位：terminate")
        except NavError as e:
            print("暂停失败，终止导航（1901）:", e)
            nav.terminate()
        return 1
    finally:
        loop.remove_signal_handler(signal.SIGINT)


async def cmd_simple(nav, places, args):
    fn = {"pause": nav.pause, "resume": nav.resume, "terminate": nav.terminate}[args.cmd]
    try:
        if isinstance(nav, PcdSlamNav) and args.cmd in ("pause", "terminate"):
            await with_status(nav, seconds=1.0)
        await asyncio.to_thread(fn)
    except NavError as e:
        print("✗", e)
        return 1
    print("✓", args.cmd, "（terminate 后定位已关闭，再导航前要重新 localize）" if args.cmd == "terminate" else "")
    return 0


def main():
    ap = argparse.ArgumentParser(description="SLAM 导航现场工具（PC2 上运行）")
    ap.add_argument("--host", default="127.0.0.1", help="导航服务地址")
    ap.add_argument("--places", default=str(ROOT / "data" / "places.json"))
    ap.add_argument("--topology", help="单层拓扑 data.json")
    ap.add_argument("--pcd", help="单层拓扑关联的原始 PCD 路径")
    ap.add_argument("--iface", default="eth0", help="PC2 连接内部运控的网卡")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("watch")
    p = sub.add_parser("localize")
    p.add_argument("map")
    p.add_argument("--at", type=float, nargs=3, metavar=("X", "Y", "YAW_DEG"))
    p = sub.add_parser("localize-node", help="以已知的单层拓扑节点初始化定位")
    p.add_argument("number", type=int)
    p = sub.add_parser("mark")
    p.add_argument("name")
    p.add_argument("--force", action="store_true", help="地图变了时清空旧地点表")
    sub.add_parser("places")
    p = sub.add_parser("unmark")
    p.add_argument("name")
    p = sub.add_parser("goto")
    p.add_argument("place", nargs="?")
    p.add_argument("--xy", type=float, nargs=2, metavar=("X", "Y"))
    p.add_argument("--yaw", type=float, default=None, help="--xy 时的目标朝向（度）")
    p.add_argument("--speed", type=float, default=0.3)
    p.add_argument("--mode", type=int, default=1, choices=[0, 1], help="1 停障 / 0 绕障")
    p.add_argument("--max-dist", type=float, default=10.0)
    for name in ("pause", "resume", "terminate"):
        sub.add_parser(name)
    args = ap.parse_args()
    if args.cmd == "goto" and not args.place and not args.xy:
        ap.error("goto 需要地点名或 --xy")
    if bool(args.topology) != bool(args.pcd) or (args.cmd == "localize-node" and not args.topology):
        ap.error("使用单层拓扑需要同时指定 --topology 和 --pcd")
    if args.topology and args.cmd in ("goto", "mark", "unmark"):
        ap.error("单层拓扑的去点由 body 逐段执行，点位由拓扑编辑器管理")

    if args.topology:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize

        try:
            places = TopologyPlaces(args.topology)
            places.verify_pcd(args.pcd)
            ChannelFactoryInitialize(0, args.iface)
            nav = PcdSlamNav(args.host, args.pcd, places.map)
        except NavError as exc:
            ap.error(str(exc))
    else:
        nav = SlamNav(args.host)
        places = Places(args.places)
    handler = {"status": cmd_status, "watch": cmd_watch, "localize": cmd_localize, "mark": cmd_mark,
               "localize-node": cmd_localize_node, "places": cmd_places, "unmark": cmd_unmark,
               "goto": cmd_goto}.get(args.cmd, cmd_simple)

    async def run():
        try:
            return await handler(nav, places, args)
        finally:
            await nav.close()

    try:
        sys.exit(asyncio.run(run()))
    except NavError as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
