#!/usr/bin/env bash
# Read live mapping topics on PC2.
source /opt/ros/humble/setup.bash || exit 1
exec /usr/bin/python3 - "${1:-8}" "${2:-0}" <<'PY'
import math
import sys
import time

import rclpy
from nav_msgs.msg import Odometry
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import PointCloud2


seconds = float(sys.argv[1])
minimum_motion = float(sys.argv[2])
cloud_sizes = []
positions = []

rclpy.init()
node = rclpy.create_node("a2_mapping_readout")
node.create_subscription(
    PointCloud2, "/unitree/slam_mapping/points",
    lambda msg: cloud_sizes.append(msg.width * msg.height), qos_profile_sensor_data,
)
node.create_subscription(
    Odometry, "/unitree/slam_mapping/odom",
    lambda msg: positions.append((msg.pose.pose.position.x, msg.pose.pose.position.y)),
    qos_profile_sensor_data,
)

try:
    print(f"正在采样 {seconds:g} 秒", flush=True)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.25)
    valid_sizes = [size for size in cloud_sizes if size > 0]
    travel = max((math.dist(positions[0], p) for p in positions), default=0.0)
    print(f"有效点云帧={len(valid_sizes)}，每帧点数末三帧={valid_sizes[-3:]}")
    print(f"里程计帧={len(positions)}，采样内最大位移={travel:.2f} m")
    ok = len(valid_sizes) >= 2 and len(positions) >= 2 and travel >= minimum_motion
    print("采集检查通过" if ok else "采集检查未通过")
finally:
    node.destroy_node()
    rclpy.shutdown()

raise SystemExit(0 if ok else 1)
PY
