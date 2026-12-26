"""Export time-aligned evidence from a ROS 2 Humble SQLite bag."""
import argparse
import csv
import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from rclpy.serialization import deserialize_message
from sensor_msgs.msg import PointCloud2
from std_msgs.msg import String


def load_messages(bag, topic, message_type):
    rows = []
    for db_file in sorted(bag.glob("*.db3")):
        with sqlite3.connect(db_file.resolve().as_uri() + "?mode=ro", uri=True) as conn:
            rows.extend(conn.execute(
                "SELECT messages.timestamp, messages.data FROM messages "
                "JOIN topics ON topics.id=messages.topic_id WHERE topics.name=?", (topic,)
            ))
    return [(ts, deserialize_message(data, message_type)) for ts, data in sorted(rows)]


def timestamp(ns):
    zone = timezone(timedelta(hours=8))
    return datetime.fromtimestamp(ns / 1e9, zone).isoformat(timespec="milliseconds")


def records(bag, topic):
    for receive_ns, message in load_messages(bag, topic, String):
        item = json.loads(message.data)
        ns = item.get("sec", 0) * 10**9 + item.get("nanosec", 0)
        yield ns or receive_ns, item


def write_rows(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def read_xyz(cloud):
    fields = {field.name: field for field in cloud.fields}
    endian = ">" if cloud.is_bigendian else "<"
    formats = {7: "f4", 8: "f8"}
    axes = []
    for name in ("x", "y", "z"):
        field = fields[name]
        axis = np.ndarray((cloud.height, cloud.width), dtype=endian + formats[field.datatype],
                          buffer=cloud.data, offset=field.offset,
                          strides=(cloud.row_step, cloud.point_step))
        axes.append(axis.ravel())
    points = np.column_stack(axes)
    return points[np.isfinite(points).all(axis=1)]


def export(bag, out):
    out.mkdir(parents=True, exist_ok=True)
    poses, routes, events, clouds = [], [], [], []
    for ns, item in records(bag, "/slam_info"):
        kind = item.get("type")
        if kind == "pos_info":
            p = item.get("data", {}).get("currentPose")
            if p:
                poses.append((timestamp(ns), ns, p["x"], p["y"], p["z"]))
        elif kind == "realtime_trajectory":
            for idx, p in enumerate(item.get("data", {}).get("trajectory", [])):
                routes.append((timestamp(ns), ns, idx, p["x"], p["y"]))
        elif kind == "collision":
            events.append((timestamp(ns), ns, kind, item.get("errorCode"), "", item.get("info", "")))

    for ns, item in records(bag, "/slam_key_info"):
        if item.get("type") == "task_result":
            events.append((timestamp(ns), ns, "task_result", item.get("errorCode"),
                           item.get("data", {}).get("is_arrived"), item.get("info", "")))

    for topic in ("/pre_collision_clouds", "/collision_clouds"):
        for receive_ns, cloud in load_messages(bag, topic, PointCloud2):
            ns = cloud.header.stamp.sec * 10**9 + cloud.header.stamp.nanosec or receive_ns
            if cloud.width * cloud.height:
                for x, y, z in read_xyz(cloud):
                    clouds.append((timestamp(ns), ns, receive_ns, topic, cloud.header.frame_id, x, y, z))

    write_rows(out / "actual_pose.csv", ("time_cst", "time_ns", "x_m", "y_m", "z_m"), poses)
    write_rows(out / "planned_trajectory.csv", ("time_cst", "time_ns", "sample_index", "x_m", "y_m"), routes)
    write_rows(out / "alerts_and_results.csv", ("time_cst", "time_ns", "type", "code", "arrived", "info"), sorted(events))
    write_rows(out / "collision_points.csv", ("time_cst", "time_ns", "receive_ns", "topic", "frame_id", "x_m", "y_m", "z_m"), clouds)
    print(f"poses={len(poses)} planned_frames={len(set(row[1] for row in routes))} "
          f"events={len(events)} collision_points={len(clouds)}")
    print("events by type/code", Counter((row[2], row[3]) for row in events))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bag", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    export(args.bag, args.out)
