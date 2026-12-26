#!/usr/bin/env python3
"""视觉定位精度评测（A 线任务书 3.4 的「评测脚本」交付物）。

做法：在**真实背景帧**上贴一块已知位置/大小的色块，用 `brain.vision.locate()`
去找它，用 IoU 衡量定位精度。GT 由程序生成，绝对精确，**不需要人工标注**。

    # 1) 先截一批背景帧（狗开机、有画面时）
    python3 tools/capture_frames.py --every 2 --count 30

    # 2) 单模型评测（默认用最新的 data/frames/<时间>/）
    python3 tools/eval_vision.py --n 20 --model qwen3.5-omni-flash

    # 3) 一次比几个模型
    python3 tools/eval_vision.py --n 20 --compare

    # 4) 指定背景目录
    python3 tools/eval_vision.py --bg data/frames/20261125_233000 --n 20

指标：平均 IoU / 中位 IoU / IoU@0.5 命中率 / IoU@0.75 命中率 / 延迟 P50、max
"""
import argparse
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

from brain.vision import locate  # noqa: E402

PALETTE = [("red", (0, 0, 255)), ("blue", (255, 0, 0)), ("green", (0, 180, 0))]
DEFAULT_MODELS = ["qwen3.5-omni-flash", "qwen3.5-flash", "qwen3-vl-plus"]


def newest_frames_dir() -> Path:
    base = Path(__file__).resolve().parent.parent / "data" / "frames"
    subs = sorted([p for p in base.glob("*") if p.is_dir()])
    return subs[-1] if subs else base


def iou(a, b) -> float:
    if not a or not b:
        return 0.0
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    bb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = aa + bb - inter
    return inter / union if union > 1e-9 else 0.0


def make_sample(bg, rng):
    """在背景上贴一个随机位置/大小的色块，返回 (图, GT 归一化框, 颜色名)。"""
    h, w = bg.shape[:2]
    name, bgr = rng.choice(PALETTE)
    bw = rng.randint(int(w * 0.08), int(w * 0.22))
    bh = rng.randint(int(h * 0.10), int(h * 0.35))
    x = rng.randint(int(w * 0.05), max(int(w * 0.05) + 1, w - bw - int(w * 0.05)))
    y = rng.randint(int(h * 0.05), max(int(h * 0.05) + 1, h - bh - int(h * 0.05)))
    img = bg.copy()
    cv2.rectangle(img, (x, y), (x + bw, y + bh), bgr, -1)
    gt = [x / w, y / h, (x + bw) / w, (y + bh) / h]
    return img, gt, name


def run_model(model: str, bgs, n: int, seed: int, verbose: bool = True):
    rng = random.Random(seed)
    rows = []
    if verbose:
        print(f"\n########## {model} ##########")
        print(f"{'#':<3}{'颜色':<7}{'GT':<30}{'预测':<30}{'IoU':>7}{'耗时':>8}")
    for i in range(1, n + 1):
        bg = cv2.imread(str(rng.choice(bgs)))
        if bg is None:
            continue
        img, gt, color = make_sample(bg, rng)
        t0 = time.monotonic()
        try:
            targets = locate(img, f"{color}色方块", model=model)
        except Exception as e:
            print(f"  #{i} 调用失败: {e}")
            targets = []
        dt = time.monotonic() - t0
        pred = list(targets[0].box) if targets else None
        v = iou(pred, gt)
        rows.append({"iou": v, "latency": dt})
        if verbose:
            gt_s = "[" + ",".join(f"{x:.3f}" for x in gt) + "]"
            pr_s = ("[" + ",".join(f"{x:.3f}" for x in pred) + "]") if pred else "未找到"
            print(f"{i:<3}{color:<7}{gt_s:<30}{pr_s:<30}{v:>7.3f}{dt:>7.2f}s")

    if not rows:
        return None
    ious = sorted(r["iou"] for r in rows)
    lat = sorted(r["latency"] for r in rows)
    res = {
        "model": model,
        "n": len(rows),
        "mean_iou": sum(ious) / len(ious),
        "median_iou": ious[len(ious) // 2],
        "hit50": sum(1 for v in ious if v >= 0.5) / len(ious),
        "hit75": sum(1 for v in ious if v >= 0.75) / len(ious),
        "p50": lat[len(lat) // 2],
        "max": lat[-1],
    }
    if verbose:
        print(f"  平均 IoU {res['mean_iou']:.3f} | 中位 {res['median_iou']:.3f} | "
              f"@0.5 {res['hit50']*100:.0f}% | @0.75 {res['hit75']*100:.0f}% | "
              f"P50 {res['p50']:.2f}s / max {res['max']:.2f}s")
    return res


def main():
    ap = argparse.ArgumentParser(description="A 线视觉定位精度评测")
    ap.add_argument("--bg", default=None, help="背景帧目录（默认取 data/frames 下最新的）")
    ap.add_argument("--n", type=int, default=20, help="样本数")
    ap.add_argument("--model", default="qwen3.5-omni-flash")
    ap.add_argument("--compare", action="store_true", help="依次评测 DEFAULT_MODELS")
    ap.add_argument("--models", nargs="*", default=None, help="--compare 时自定义模型列表")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    bg_dir = Path(args.bg) if args.bg else newest_frames_dir()
    bgs = sorted(bg_dir.glob("*.jpg")) + sorted(bg_dir.glob("*.png"))
    if not bgs:
        sys.exit(f"❌ {bg_dir} 里没有图片。先跑：python3 tools/capture_frames.py --every 2 --count 30")

    print(f"背景帧：{bg_dir}（{len(bgs)} 张）  样本：{args.n}  种子：{args.seed}")

    models = (args.models or DEFAULT_MODELS) if args.compare else [args.model]
    results = []
    for m in models:
        r = run_model(m, bgs, args.n, args.seed, verbose=not args.quiet)
        if r:
            results.append(r)

    if args.compare and results:
        print("\n===== 汇总 =====")
        print(f"{'模型':<24}{'平均IoU':>9}{'@0.5':>7}{'@0.75':>7}{'P50':>8}{'max':>8}")
        for r in results:
            print(f"{r['model']:<24}{r['mean_iou']:>9.3f}{r['hit50']*100:>6.0f}%"
                  f"{r['hit75']*100:>6.0f}%{r['p50']:>7.2f}s{r['max']:>7.2f}s")
        best = max(results, key=lambda r: r["mean_iou"])
        fastest = min(results, key=lambda r: r["p50"])
        print(f"\n最准：{best['model']}（IoU {best['mean_iou']:.3f}）"
              f"　最快：{fastest['model']}（P50 {fastest['p50']:.2f}s）")


if __name__ == "__main__":
    main()
