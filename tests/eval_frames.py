"""Evaluate GameVeil's real detection code on a folder of screenshots (runs on any OS).

    python tests/eval_frames.py FRAMES_DIR [labels.json]

labels.json: {"strict_should_cover": [...], "neutral": [...], "standard_ok": [...]} (frame
names without extension). Frames are not in the repo; capture your own at your monitor's size.
Runs the same pipeline as the app per frame: light scan, full-res when people are seen,
context rules. (Two-scan confirmation needs consecutive frames and isn't applied here.)
"""
import glob, importlib, json, os, sys, time
import cv2, numpy as np, onnxruntime as ort

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "..", "gameveil.py")).read()
a = src.index("# NudeNet 3.x class order")
b = src.index("# --------------------------------------------------------------------------- capture")
g = {"np": np, "cv2": cv2, "ort": ort, "importlib": importlib, "os": os, "sys": sys, "BASE_DIR": os.path.join(HERE, "..")}
exec(src[a:b], g)

frames = sorted(glob.glob(os.path.join(sys.argv[1], "*.jpg")) + glob.glob(os.path.join(sys.argv[1], "*.png")))
labels = json.load(open(sys.argv[2])) if len(sys.argv) > 2 else {}
pos, neutral, std_ok = (set(labels.get(k, [])) for k in ("strict_should_cover", "neutral", "standard_ok"))
model = g["default_model_path"]()
RES, LIGHT = 960, 640
for level in ("standard", "strict"):
    thr, classes = g["LEVELS"][level]
    det = g["Detector"](model, RES, classes, thr, "cpu", (1440, 2560), extra_res=(LIGHT,))
    hits, full_n, t = set(), 0, time.perf_counter()
    for f in frames:
        im = cv2.imread(f)
        dets, people = det.scan(im, LIGHT)
        if people:
            dets, people = det.scan(im, RES)
            full_n += 1
        if g["select_covers"](dets, det.classes, det.thr):
            hits.add(os.path.splitext(os.path.basename(f))[0])
    ms = (time.perf_counter() - t) / len(frames) * 1000
    if level == "strict":
        print(f"strict  : caught {len(hits & pos)}/{len(pos)}  missed {sorted(pos - hits)}  "
              f"false alarms {sorted(hits - pos - neutral)}")
    else:
        print(f"standard: false alarms {sorted(hits - std_ok - neutral)}")
    print(f"          full-res on {full_n}/{len(frames)} frames, {ms:.0f} ms/frame on this CPU")
