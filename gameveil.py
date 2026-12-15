"""
GameVeil - real-time on-screen censor overlay for PC games.

Tuned for: Ryzen 5 7500F (6C/12T, no integrated GPU) + Radeon RX 6800 XT.

How it stays out of the game's way:
  * Detection runs on the 6800 XT through DirectML (ONNX Runtime) with the
    small 320px NudeNet model: well under 1% of the GPU's time per scan.
  * Screen capture uses Desktop Duplication, which hands back "nothing new"
    when the screen hasn't changed, so static screens cost no inference.
  * Scans run at a low idle rate and only speed up while something is caged.
  * The overlay window is fully HIDDEN whenever there is nothing to cover, so
    almost all of the time Windows presents the game exactly as if this
    program were not running. When shown, it is only as big as the boxes.
  * Below-normal process priority, one inference thread, no spin-waiting,
    OpenCV threading off: it never competes with the game for CPU cores.

Hotkeys (work from inside the game):
  Ctrl+Shift+B  toggle censoring on/off
  Ctrl+Shift+L  cycle level: mild / standard / strict
  Ctrl+Shift+M  cycle style: blackout / pixelate / blur
  Ctrl+Shift+H  pin/unpin the help card (status + keys)
  Ctrl+Shift+Q  quit

A help card shows the keys for a few seconds at start, and a short ON/OFF
notice appears on each toggle. Otherwise nothing is drawn unless pinned.

The game must run in BORDERLESS WINDOWED mode. No window can draw over
exclusive fullscreen.
"""
import argparse
import ctypes
import importlib
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes

APP_VERSION = "1.0.4"
FROZEN = getattr(sys, "frozen", False)  # True when running as GameVeil.exe
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

if sys.platform != "win32":
    sys.exit("GameVeil runs on Windows only.")

# Physical-pixel coordinates everywhere (must happen before any window/capture).
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()

import cv2
import numpy as np
import onnxruntime as ort
import tkinter as tk

cv2.setNumThreads(1)  # no OpenCV thread pool spinning on the game's cores

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

user32.GetAncestor.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
SW_HIDE = 0
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80, 0x80000, 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
BELOW_NORMAL_PRIORITY_CLASS = 0x4000
WM_HOTKEY = 0x0312
MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x2, 0x4, 0x4000

KEY_COLOR = "#ff00fe"  # painted pixels of this colour are see-through

# NudeNet 3.x class order (used only if it can't be read from the installed package).
FALLBACK_LABELS = [
    "FEMALE_GENITALIA_COVERED", "FACE_FEMALE", "BUTTOCKS_EXPOSED", "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED", "MALE_BREAST_EXPOSED", "ANUS_EXPOSED", "FEET_EXPOSED",
    "BELLY_COVERED", "FEET_COVERED", "ARMPITS_COVERED", "ARMPITS_EXPOSED", "FACE_MALE",
    "BELLY_EXPOSED", "MALE_GENITALIA_EXPOSED", "ANUS_COVERED", "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED",
]
EXPLICIT = ["FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED",
            "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"]
# name: (confidence threshold, classes). Game renders score lower than photos,
# so "standard" sits below NudeNet's usual 0.4-0.5.
LEVELS = {
    "mild": (0.45, EXPLICIT),
    "standard": (0.35, EXPLICIT),
    # Swimwear/underwear. Bare male chests are not covered (the model can't tell a
    # shirtless man from nudity reliably, and in a third-person game it's the player).
    # "Covered buttocks" isn't used: on gameplay it fired more on men's T-shirt backs
    # (up to 0.62) than on bikini bottoms (0.34-0.46). Thongs come through as exposed.
    "strict": (0.30, EXPLICIT + ["FEMALE_BREAST_COVERED", "FEMALE_GENITALIA_COVERED"]),
}
MODES = ["blackout", "pixelate", "blur"]
# Idle scans per second per level; strict scans faster to keep up with dancing.
LEVEL_SCAN_FPS = {"mild": 12, "standard": 12, "strict": 20}


def plan_covers(boxes, mw, mh, pad, pad_max, mode, big, cap):
    """Turn detections into [(x0, y0, x1, y1, style)] on a mw x mh screen.

    Visibility guards: padding is capped at pad_max px; any single cover larger than
    `big` of the screen is drawn as blur (see-through-ish, no detail) instead of
    black; and if all covers together exceed `cap` of the screen, every cover is
    blur, so the screen can never go mostly black."""
    rects = []
    for x, y, w, h in boxes:
        px, py = min(w * pad, pad_max), min(h * pad, pad_max)
        x0, y0 = max(0, int(x - px)), max(0, int(y - py))
        x1, y1 = min(mw, int(x + w + px)), min(mh, int(y + h + py))
        if x1 > x0 and y1 > y0:
            rects.append((x0, y0, x1, y1))
    screen = float(mw * mh)
    total = sum((r[2] - r[0]) * (r[3] - r[1]) for r in rects) / screen
    out = []
    for r in rects:
        area = (r[2] - r[0]) * (r[3] - r[1]) / screen
        style = "blur" if (total > cap or (area > big and mode == "blackout")) else mode
        out.append(r + (style,))
    return out


# --------------------------------------------------------------------------- model

def default_model_path():
    here = os.path.join(BASE_DIR, "models", "320n.onnx")
    if os.path.exists(here):
        return here
    try:
        import nudenet
        return os.path.join(os.path.dirname(nudenet.__file__), "320n.onnx")
    except Exception:
        return here


def load_labels():
    try:
        labels = getattr(importlib.import_module("nudenet.nudenet"), "__labels", None)
        if labels:
            return list(labels)
    except Exception:
        pass
    return FALLBACK_LABELS


# Context rules, tuned on GTA VI trailer and gameplay frames (see tests/README.md).
CONTEXT_SKIN = "BELLY_EXPOSED"            # a bare belly next to it = swimwear/underwear, not a T-shirt
# Covered classes fire on clothed people (shirts, shorts, a man's back, a cap) at 0.3-0.73,
# so they need a clearly bare belly next to them: bikinis score 0.67-0.79 there, crop tops ~0.5.
NEEDS_CONTEXT = {"FEMALE_BREAST_COVERED", "FEMALE_GENITALIA_COVERED", "BUTTOCKS_COVERED"}
COVERED_SKIN = 0.60                      # belly score that counts as context for covered classes
EXPLICIT_SKIN = 0.30                     # belly score that counts as context for explicit classes
SURE_EXPLICIT = 0.75                     # explicit classes this confident need no context (a man's bare chest hit 0.71)
SURE_COVERED = 0.85                      # covered classes this confident need no context
# Skin check: share of skin-coloured pixels in a ring around the box (0.75 x its size
# on each side). Swimwear sits in skin; a T-shirt back, a cap or jeans don't. Cut-offs
# picked on 135 hand-labelled detections from GTA VI gameplay so that none of the
# clothed ones pass. (minimum score, minimum skin ring) per class:
# A chest is judged by the skin *below* it instead (belly vs. shirt/dress fabric), since
# neck and arms are bare above a T-shirt too.
RING_RULES = {"FEMALE_BREAST_COVERED": (0.48, 0.40),     # skin below the box
              "FEMALE_GENITALIA_COVERED": (0.54, 0.65),
              "BUTTOCKS_EXPOSED": (0.40, 0.20)}
BELOW_CLASSES = {"FEMALE_BREAST_COVERED", "FEMALE_BREAST_EXPOSED"}
FEMALE_ONLY = {"FEMALE_BREAST_COVERED", "FEMALE_BREAST_EXPOSED",
               "FEMALE_GENITALIA_COVERED", "FEMALE_GENITALIA_EXPOSED"}
FACE_GATE = 0.40                         # a face this confident decides whose body it is
CONTEXT_RING = 0.30                      # skin ring needed on top of belly/confidence context
SHOW_NOW = 0.45                          # covers this confident skip two-scan confirmation (the context
                                         # rules already reject clothed people; 0 false alarms unconfirmed)
PEOPLE_GATE = 0.30                       # any class this confident = people on screen -> full-res scans
FLOOR = 0.25                             # lowest score considered at all


def _near(a, b, k=1.0):
    """Box a overlaps box b grown by k x b's larger side."""
    ax, ay, aw, ah = a[:4]
    bx, by, bw, bh = b[:4]
    m = k * max(bw, bh)
    return not (ax + aw < bx - m or bx + bw + m < ax or ay + ah < by - m or by + bh + m < ay)


def _iou(a, b):
    ax, ay, aw, ah = a[:4]
    bx, by, bw, bh = b[:4]
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / (aw * ah + bw * bh - inter + 1e-9)


def _owner_face(d, faces):
    """Label of the face that most likely belongs to the body part d: the nearest face
    above it, roughly in line horizontally. None if no face fits."""
    x, y, w, h = d[:4]
    cx, best, label = x + w / 2, None, None
    for f in faces:
        fx, fy, fw, fh = f[:4]
        fcx, fcy = fx + fw / 2, fy + fh / 2
        if fcy > y + h / 2 or abs(fcx - cx) > max(w, fw) * 1.2 or y - fcy > 6 * fh:
            continue
        dist = abs(fcx - cx) + max(0.0, y - fcy)
        if best is None or dist < best:
            best, label = dist, f[4]
    return label


def select_covers(dets, classes, thr, context=True):
    """dets: [(x, y, w, h, label, score)] from Detector.scan. Returns the ones to cover.

    Without context the model covers T-shirts, clouds and bare male chests; the
    rules keep swimwear and nudity and drop those."""
    belly = [d for d in dets if d[4] == CONTEXT_SKIN and d[5] >= EXPLICIT_SKIN]
    bare = [d for d in belly if d[5] >= COVERED_SKIN]
    male = [d for d in dets if d[4] == "MALE_BREAST_EXPOSED" and d[5] >= 0.30]
    faces = [d for d in dets if d[4] in ("FACE_MALE", "FACE_FEMALE") and d[5] >= FACE_GATE]
    out = []
    for d in dets:
        label, score = d[4], d[5]
        # skin around the box, and below it (see Detector.skin_ring)
        ring = (d[7] if label in BELOW_CLASSES else d[6]) if len(d) > 7 else 1.0
        if label not in classes or score < thr:
            continue
        if context:
            rule = RING_RULES.get(label)
            by_skin = rule is not None and score >= rule[0] and ring >= rule[1]
            if label in NEEDS_CONTEXT:
                ctx = score >= SURE_COVERED or any(_near(d, b) for b in bare)
                if not (by_skin or (ctx and ring >= CONTEXT_RING)):
                    continue
            if label in EXPLICIT:
                ctx = score >= SURE_EXPLICIT or any(_near(d, b) for b in belly)
                if not (by_skin or (ctx and ring >= CONTEXT_RING)):
                    continue
            if label == "FEMALE_BREAST_EXPOSED" and any(_iou(d, m) > 0.3 for m in male):
                continue
            if label in FEMALE_ONLY and _owner_face(d, faces) == "FACE_MALE":
                continue  # a "female" hit on a man (bare chest, tank top, shirt)
        out.append(d)
    return out


def confirm(covers, previous):
    """Two-scan confirmation: a cover below SHOW_NOW is shown only if the previous
    scan had one nearby too. One-frame flukes never appear; confident hits do at once."""
    return [c for c in covers if c[5] >= SHOW_NOW or any(_near(c, p, 0.5) for p in previous)]


TRACK_TTL = 2.0         # seconds a cover may be carried by the tracker without the model re-confirming it
TRACK_MIN_MATCH = 0.50  # template match (normalised correlation) below this = target lost
TRACK_PAD = 0.5         # the tracked patch is the cover plus this much of its size on each side (more texture)
PRESENCE = 0.30         # any body-part class this confident = a person is there (keeps a carried cover alive)
CUT_DIFF = 38.0         # mean grey-level change of a 64x36 thumbnail that counts as a camera cut


class Tracks:
    """Keeps covers on people between model scans.

    The model decides what to cover; this only follows those covers frame to frame by
    template matching (each cover's own patch, searched for near where it was), on a
    quarter-size greyscale copy of the screen. It never starts a cover by itself. A track
    ends when its patch stops matching (person hidden or turned away), when the camera cuts,
    or when the model hasn't re-confirmed it for TRACK_TTL seconds. ~1 ms per cover on CPU."""

    def __init__(self):
        self.items = []     # dicts: box (x, y, w, h) in frame px, tpl, seen (time last confirmed)
        self.thumb = None

    @staticmethod
    def grey(frame, step):
        return cv2.cvtColor(np.ascontiguousarray(frame[::step, ::step, :3]), cv2.COLOR_BGR2GRAY)

    @staticmethod
    def step_for(box):
        return 2 if min(box[2], box[3]) < 64 else 4  # keep templates >= ~16 px

    def _template(self, frame, box, greys):
        """Grey patch around the cover (padded by TRACK_PAD), and the cover's offset in it."""
        st = self.step_for(box)
        g = greys.setdefault(st, self.grey(frame, st))
        bx, by, bw, bh = box
        px, py = bw * TRACK_PAD, bh * TRACK_PAD
        H, W = g.shape
        x0, y0 = max(0, int((bx - px) / st)), max(0, int((by - py) / st))
        x1, y1 = min(W, int((bx + bw + px) / st)), min(H, int((by + bh + py) / st))
        if x1 - x0 < 6 or y1 - y0 < 6:
            return None, (0, 0)
        return g[y0:y1, x0:x1].copy(), (bx - x0 * st, by - y0 * st)

    def cut(self, frame):
        """True if this frame is a camera cut (or a jump) relative to the last one seen."""
        t = cv2.resize(self.grey(frame, 8), (64, 36), interpolation=cv2.INTER_AREA).astype(np.int16)
        cut = self.thumb is not None and float(np.abs(t - self.thumb).mean()) > CUT_DIFF
        self.thumb = t
        return cut

    def update(self, frame, now, check_cut=True):
        """Move every track to where its patch is in `frame`; drop lost and stale ones.
        Returns False if the frame was a camera cut (all tracks dropped)."""
        if check_cut and self.cut(frame):
            self.items = []
            return False
        greys, keep = {}, []
        for t in self.items:
            if now - t["seen"] > TRACK_TTL:
                continue
            if t.get("lost") or t["tpl"] is None:
                keep.append(t)  # held in place until the next scan decides (no flicker)
                continue
            st = self.step_for(t["box"])
            g = greys.setdefault(st, self.grey(frame, st))
            th, tw = t["tpl"].shape
            ox, oy = t["off"]
            x, y = int(round((t["box"][0] - ox) / st)), int(round((t["box"][1] - oy) / st))
            mx, my = max(6, tw // 2), max(6, th // 2)  # search half a patch around the last position
            H, W = g.shape
            x0, y0, x1, y1 = max(0, x - mx), max(0, y - my), min(W, x + tw + mx), min(H, y + th + my)
            if x1 - x0 < tw or y1 - y0 < th:
                continue
            res = cv2.matchTemplate(g[y0:y1, x0:x1], t["tpl"], cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            if not score >= TRACK_MIN_MATCH:  # also catches NaN (flat patches)
                t["lost"] = True  # stop moving it; the next scan keeps or ends it
                keep.append(t)
                continue
            b = t["box"]
            t["box"] = ((x0 + loc[0]) * st + ox, (y0 + loc[1]) * st + oy, b[2], b[3])
            keep.append(t)
        self.items = keep
        return True

    def confirm(self, boxes, det_frame, frame, now, presence=None):
        """Model result for `det_frame` (may be a few frames old): refresh matching tracks,
        start new ones, drop carried ones where the model no longer sees any part of a
        person (`presence` boxes; None = don't check), then bring all forward to `frame`."""
        greys, fresh = {}, []
        for b in boxes:
            for t in self.items:
                if _near(b, t["box"], 0.5):
                    t["dead"] = True  # replaced by the fresh detection
            tpl, off = self._template(det_frame, b, greys)
            fresh.append({"box": tuple(b), "tpl": tpl, "off": off, "seen": now})
        for t in self.items:
            if t.get("lost"):
                t["dead"] = True  # tracker lost it and the model didn't find it again
            elif presence is not None and not any(_near(t["box"], p, 0.25) for p in presence):
                t["dead"] = True  # nobody there any more (walked off, or a stuck track)
        self.items = [t for t in self.items if not t.pop("dead", False)] + fresh
        if frame is not det_frame and fresh:
            self.update(frame, now, check_cut=False)  # catch up from the scanned frame

    def boxes(self):
        return [t["box"] for t in self.items]


class Detector:
    """NudeNet (YOLOv8) on ONNX Runtime.

    Input sizes are the long side of the model input. The input keeps the screen's
    aspect ratio (NudeNet's models accept any multiple of 32), so a 16:9 screen
    becomes e.g. 960x544 instead of being letterboxed into a square where almost
    half the pixels would be padding."""

    def __init__(self, model_path, res, classes, threshold, device, frame_shape=(1440, 2560), extra_res=()):
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.enable_mem_pattern = False  # required by DirectML
        so.intra_op_num_threads = 2 if device == "cpu" else 1
        so.inter_op_num_threads = 1
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")  # sleep, don't spin

        providers = []
        if device == "gpu":
            if "DmlExecutionProvider" in ort.get_available_providers():
                # 7500F has no iGPU, so adapter 0 is the 6800 XT.
                providers.append(("DmlExecutionProvider", {"device_id": 0}))
            else:
                print("! DirectML not available (is onnxruntime-directml installed?). Using CPU.")
        providers.append("CPUExecutionProvider")

        self.sess = ort.InferenceSession(model_path, so, providers=providers)
        self.provider = self.sess.get_providers()[0]
        self.inp = self.sess.get_inputs()[0].name
        self.res = res
        self.labels = load_labels()
        n_classes = self.sess.get_outputs()[0].shape[1] - 4
        if n_classes != len(self.labels):
            raise RuntimeError(f"model has {n_classes} classes but {len(self.labels)} labels are known")
        self.set_filter(classes, threshold)

        self.buffers = {}
        self.presence = []  # boxes where the last scan saw any body part (see Tracks.confirm)
        # Warm-up for the monitor's shape at every size we'll use: DirectML compiles
        # shaders per input size on first use. Do it now, not mid-game.
        for r in {res, *extra_res}:
            _, _, _, pw, ph = self.geometry(*frame_shape, res=r)
            blob = self.buffer(ph, pw)[1]
            for _ in range(2):
                self.sess.run(None, {self.inp: blob})

    def set_filter(self, classes, threshold):
        unknown = set(classes) - set(self.labels)
        if unknown:
            raise RuntimeError(f"unknown classes: {', '.join(sorted(unknown))}")
        self.classes = set(classes)
        self.thr = threshold
        # Classes worth extracting: the ones we cover plus the context ones.
        keep = self.classes | {CONTEXT_SKIN, "MALE_BREAST_EXPOSED", "FACE_MALE", "FACE_FEMALE"}
        self.relevant = np.array([i for i, l in enumerate(self.labels) if l in keep])
        self.want = np.array([l in self.classes for l in self.labels])

    def geometry(self, h, w, res=None):
        s = (res or self.res) / max(h, w)
        nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
        return s, nw, nh, -(-nw // 32) * 32, -(-nh // 32) * 32

    def buffer(self, ph, pw):
        if (ph, pw) not in self.buffers:
            self.buffers[(ph, pw)] = (np.zeros((ph, pw, 3), np.uint8), np.zeros((1, 3, ph, pw), np.float32))
        return self.buffers[(ph, pw)]

    def scan(self, frame, res=None):
        """Run the model once. Returns (dets, people): dets = [(x, y, w, h, label, score)]
        for the relevant classes (per-class NMS, score >= FLOOR) in frame pixels;
        people = any class at all scored >= PEOPLE_GATE somewhere."""
        h, w = frame.shape[:2]
        s, nw, nh, pw, ph = self.geometry(h, w, res)
        canvas, blob = self.buffer(ph, pw)
        # Nearly free pre-decimation (strided view) so the real resize touches few pixels.
        step = max(1, int(1 / s) // 2)
        src = np.ascontiguousarray(frame[::step, ::step, :3])
        small = cv2.resize(src, (nw, nh), interpolation=cv2.INTER_AREA)
        self.skin = None  # computed lazily, only if something is found
        canvas[:] = 0
        canvas[:nh, :nw] = small
        # BGR HWC uint8 -> RGB CHW float32 [0,1], into a preallocated buffer.
        np.multiply(canvas[:, :, ::-1].transpose(2, 0, 1), 1 / 255.0, out=blob[0], casting="unsafe")

        out = self.sess.run(None, {self.inp: blob})[0][0]  # (4 + classes, anchors)
        scores = out[4:]
        people = bool(scores.max() >= PEOPLE_GATE)
        best = scores.max(0)
        pa = np.flatnonzero(best >= PRESENCE)
        if pa.size > 64:
            pa = pa[np.argsort(best[pa])[-64:]]
        pb = out[:4, pa].T / s
        self.presence = [(float(x - w / 2), float(y - h / 2), float(w), float(h)) for x, y, w, h in pb]
        rel = scores[self.relevant]                        # (relevant classes, anchors)
        ci, ai = np.nonzero(rel >= FLOOR)                  # every (class, anchor) pair worth a look
        if ai.size == 0:
            return [], people
        conf = rel[ci, ai]
        b = out[:4, ai].T / s
        rects = np.stack([b[:, 0] - b[:, 2] / 2, b[:, 1] - b[:, 3] / 2, b[:, 2], b[:, 3]], 1)
        labels = self.relevant[ci]
        dets = []
        for c in np.unique(labels):                        # NMS per class
            m = np.flatnonzero(labels == c)
            idx = cv2.dnn.NMSBoxes(rects[m].tolist(), conf[m].tolist(), FLOOR, 0.45)
            for i in np.array(idx).reshape(-1):
                j = m[i]
                dets.append(tuple(map(float, rects[j])) + (self.labels[c], float(conf[j])))
        dets = [d + self.skin_ring(small, d, s) for d in dets]
        return dets, people

    def skin_ring(self, small, d, s):
        """(around, below): share of skin-coloured pixels in a ring around box d (frame
        pixels) and in a box-sized area right below it, measured on the model-input image
        `small` (scale s). YCrCb ranges cover light to dark skin."""
        if self.skin is None:
            ycc = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)
            m = cv2.inRange(ycc, (40, 135, 80), (255, 180, 130))
            self.skin = cv2.integral(m // 255)
        H, W = small.shape[:2]
        x, y, w, h = (v * s for v in d[:4])
        def area(x0, y0, x1, y1):
            x0, y0 = int(max(0, min(W, x0))), int(max(0, min(H, y0)))
            x1, y1 = int(max(0, min(W, x1))), int(max(0, min(H, y1)))
            I = self.skin
            return int(I[y1, x1] - I[y0, x1] - I[y1, x0] + I[y0, x0]), max(0, x1 - x0) * max(0, y1 - y0)
        out_n, out_a = area(x - 0.75 * w, y - 0.75 * h, x + 1.75 * w, y + 1.75 * h)
        in_n, in_a = area(x, y, x + w, y + h)
        below_n, below_a = area(x, y + h, x + w, y + 2 * h)
        return (out_n - in_n) / max(1, out_a - in_a), below_n / max(1, below_a)

    def detect(self, frame, detail=False, res=None, context=True):
        """Covers for one frame: scan + context rules (no two-scan confirmation)."""
        dets, _ = self.scan(frame, res)
        covers = select_covers(dets, self.classes, self.thr, context)
        return covers if detail else [c[:4] for c in covers]


# --------------------------------------------------------------------------- capture

class Capture:
    """Desktop Duplication (bettercam / dxcam). grab() returns None when nothing changed."""

    def __init__(self, monitor):
        self.cam, self.name = None, "mss"
        for mod in ("bettercam", "dxcam"):
            try:
                cam = importlib.import_module(mod).create(output_idx=monitor, output_color="BGRA")
                if cam is not None:
                    self.cam, self.name = cam, mod
                    break
            except Exception:
                pass
        if self.cam is None:
            import mss
            self.sct = getattr(mss, "MSS", mss.mss)()
            self.mon = self.sct.monitors[monitor + 1]

    def grab(self):
        if self.cam is not None:
            return self.cam.grab()
        return np.asarray(self.sct.grab(self.mon))

    def close(self):
        try:
            if self.cam is not None:
                self.cam.release()
        except Exception:
            pass


# --------------------------------------------------------------------------- worker

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.enabled = True
        self.quit = False
        self.error = None
        self.ready = False
        self.boxes = []
        self.frame = None
        self.version = 0
        self.last_hit = -1e9
        self.level = "standard"
        self.mode = "blackout"
        self.filter_version = 0  # bumped when level changes
        self.hud_pinned = False
        self.toast = None  # (text, seconds), consumed by the overlay thread
        self.n_scans = self.n_unchanged = 0
        self.t_grab = self.t_infer = self.t_track = 0.0
        self.n_full = self.n_grabs = 0


def filter_for(state, args):
    """(threshold, classes) for the current level; --threshold / --classes override it."""
    thr, classes = LEVELS[state.level]
    return (args.threshold if args.threshold is not None else thr), (args.classes or classes)


def detection_loop(state, args, det, job):
    """Runs the model on the newest frame handed over in `job`, in its own thread, so the
    tracker keeps covers moving at full rate while the GPU is busy (in-game, a scan can
    take 50-150 ms waiting behind the game's own frames)."""
    applied_filter = state.filter_version
    previous = []          # last scan's covers, for two-scan confirmation
    people_until = 0.0     # full-res scans until this time
    while not state.quit:
        if not job["ready"].wait(0.1):
            continue
        job["ready"].clear()
        frame = job["frame"]
        if state.filter_version != applied_filter:
            applied_filter = state.filter_version
            thr, classes = filter_for(state, args)
            det.set_filter(classes, thr)
            previous = []
        try:
            t1 = time.perf_counter()
            full = not args.light_res or t1 < people_until
            dets, people = det.scan(frame, args.res if full else args.light_res)
            if not full and people:  # someone appeared: look again, properly, right now
                full = True
                dets, people = det.scan(frame, args.res)
            if people:
                people_until = time.perf_counter() + 2.0
            covers = select_covers(dets, det.classes, det.thr, not args.no_context)
            boxes = [c[:4] for c in (covers if args.no_confirm else confirm(covers, previous))]
            previous = covers
        except Exception as e:
            state.error = f"detection failed: {e}"
            state.quit = True
            break
        t2 = time.perf_counter()
        state.n_scans += 1
        state.n_full += full
        state.t_infer += t2 - t1
        job["result"] = (frame, boxes, applied_filter, list(det.presence))
        job["busy"] = False


def worker(state, args):
    try:
        cap = Capture(args.monitor)
        thr, classes = filter_for(state, args)
        det = Detector(args.model, args.res, classes, thr, args.device, args.frame_shape,
                       extra_res=(args.light_res,) if args.light_res else ())
    except Exception as e:
        state.error = f"startup failed: {e}"
        state.quit = True
        return
    print(f"  capture : {cap.name}")
    sizes = f"{args.light_res}px, {args.res}px when people are on screen" if args.light_res else f"{args.res}px"
    print(f"  model   : {os.path.basename(args.model)} @ {sizes} on {det.provider}")
    print(f"  context : {'on' if not args.no_context else 'OFF'}")
    idle = args.scan_fps or "12-20 (by level)"
    print(f"  scanning: {idle} scans/s, covers tracked at {args.track_fps} fps")
    state.ready = True

    job = {"ready": threading.Event(), "frame": None, "busy": False, "result": None}
    threading.Thread(target=detection_loop, args=(state, args, det, job), daemon=True).start()
    tracks = Tracks()
    applied_filter = state.filter_version
    frame = None           # newest captured frame
    fresh = False          # frame changed since the last scan was started
    last_submit, urgent = 0.0, True
    next_t = time.perf_counter()
    while not state.quit:
        if not state.enabled:
            tracks.items = []
            time.sleep(0.1)
            continue
        if state.filter_version != applied_filter:
            applied_filter = state.filter_version
            tracks.items, urgent = [], True
            with state.lock:
                state.boxes = []
        now = time.perf_counter()
        if now < next_t:
            time.sleep(next_t - now)
            continue
        scan_fps = args.scan_fps or LEVEL_SCAN_FPS[state.level]
        next_t = now + 1.0 / (args.track_fps if tracks.items else scan_fps)

        t0 = time.perf_counter()
        grabbed = cap.grab()
        t1 = time.perf_counter()
        state.n_grabs += 1
        state.t_grab += t1 - t0
        moved = False
        if grabbed is None:  # screen unchanged (e.g. paused): what was covered stays covered
            state.n_unchanged += 1
            for t in tracks.items:
                t["seen"] = t1
        else:
            frame, fresh = grabbed, True
            moved = bool(tracks.items)
            if not tracks.update(frame, t1):
                urgent = True  # camera cut: covers dropped, rescan right away
        res = job["result"]
        if res is not None:
            job["result"] = None
            det_frame, boxes, filt, presence = res
            if filt == applied_filter and frame is not None:
                tracks.confirm(boxes, det_frame, frame, time.perf_counter(), presence)
                moved = moved or bool(boxes)
        state.t_track += time.perf_counter() - t1
        # Hand the model the newest frame when it's free and a scan is due.
        if frame is not None and fresh and not job["busy"] and (urgent or now - last_submit >= 1.0 / scan_fps):
            job["frame"], job["busy"] = frame, True
            job["ready"].set()
            last_submit, urgent, fresh = now, False, False

        boxes = tracks.boxes()
        with state.lock:
            if boxes:
                state.last_hit = time.perf_counter()
                if moved:
                    state.boxes = boxes
                    state.frame = frame  # a reference, not a copy; needed for blur/pixelate covers
                    state.version += 1
            elif state.boxes:
                state.boxes = []
    cap.close()


def hotkeys(state):
    ok = user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("B"))
    ok &= user32.RegisterHotKey(None, 2, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("Q"))
    ok &= user32.RegisterHotKey(None, 3, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("H"))
    ok &= user32.RegisterHotKey(None, 4, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("L"))
    ok &= user32.RegisterHotKey(None, 5, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("M"))
    if not ok:
        print("! Could not register some hotkeys (another app owns one of Ctrl+Shift+B/L/M/H/Q).")
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            if msg.wParam == 1:
                state.enabled = not state.enabled
                print("  GameVeil", "ON" if state.enabled else "OFF")
                state.toast = ("GameVeil  ON" if state.enabled else "GameVeil  OFF", 1.5)
            elif msg.wParam == 3:
                state.hud_pinned = not state.hud_pinned
            elif msg.wParam == 4:
                names = list(LEVELS)
                state.level = names[(names.index(state.level) + 1) % len(names)]
                state.filter_version += 1
                print("  level:", state.level)
                state.toast = (f"Level  {state.level.upper()}", 1.5)
            elif msg.wParam == 5:
                state.mode = MODES[(MODES.index(state.mode) + 1) % len(MODES)]
                print("  style:", state.mode)
                state.toast = (f"Style  {state.mode}", 1.5)
            elif msg.wParam == 2:
                state.quit = True
                return


# --------------------------------------------------------------------------- overlay

class Overlay:
    def __init__(self, state, args, mon):
        self.state, self.args = state, args
        self.mx, self.my, self.mw, self.mh = mon["left"], mon["top"], mon["width"], mon["height"]
        self.visible = False
        self.drawn = -1
        self.images = []

        root = self.root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", KEY_COLOR)
        root.configure(bg=KEY_COLOR)
        self.canvas = tk.Canvas(root, bg=KEY_COLOR, highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0, width=self.mw, height=self.mh)
        root.geometry(f"1x1+{self.mx}+{self.my}")
        root.update()

        self.hwnd = user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
        ex = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE,
                              ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        if not user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE):
            print("! Windows would not exclude the overlay from capture (needs Win10 2004+).")
            print("  Boxes may flicker because the detector can see them.")
        user32.ShowWindow(self.hwnd, SW_HIDE)

        # Help card: small, click-through, never focused, hidden from capture.
        hud = self.hud = tk.Toplevel(root)
        hud.overrideredirect(True)
        hud.attributes("-topmost", True)
        hud.attributes("-alpha", 0.88)
        hud.configure(bg="#14161a")
        self.hud_label = tk.Label(hud, bg="#14161a", fg="#f2f2f2", justify="left",
                                  font=("Segoe UI", 11), padx=14, pady=10)
        self.hud_label.pack()
        hud.geometry(f"1x1+{self.mx}+{self.my}")
        hud.update()
        self.hud_hwnd = user32.GetAncestor(hud.winfo_id(), 2)
        ex = user32.GetWindowLongW(self.hud_hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(self.hud_hwnd, GWL_EXSTYLE,
                              ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        user32.SetWindowDisplayAffinity(self.hud_hwnd, WDA_EXCLUDEFROMCAPTURE)
        user32.ShowWindow(self.hud_hwnd, SW_HIDE)
        self.hud_text = None
        self.hud_visible = False
        self.toast_text, self.toast_until = None, 0.0
        state.toast = (None, 6.0)  # full help card for a few seconds at startup

        self.stat_t = time.perf_counter()
        self.stat_cpu = time.process_time()
        self.stat_n = 0
        self.stat_full = 0
        self.stat_grab = self.stat_infer = self.stat_track = 0.0
        self.stat_grabs = 0
        self.stat_unch = 0

    def hide(self):
        if self.visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False
            self.drawn = -1

    def render(self, boxes, frame):
        a = self.args
        rects = plan_covers(boxes, self.mw, self.mh, a.pad, a.pad_max, self.state.mode, a.big, a.cap)
        if not rects:
            self.hide()
            return
        ux0, uy0 = min(r[0] for r in rects), min(r[1] for r in rects)
        ux1, uy1 = max(r[2] for r in rects), max(r[3] for r in rects)

        c = self.canvas
        c.delete("all")
        self.images.clear()
        for x0, y0, x1, y1, mode in rects:
            lx, ly, w, h = x0 - ux0, y0 - uy0, x1 - x0, y1 - y0
            if mode == "blackout" or frame is None:
                c.create_rectangle(lx, ly, lx + w, ly + h, fill="#000000", outline="")
                continue
            crop = frame[y0:y1, x0:x1, :3]
            if mode == "pixelate":
                blk = max(12, min(w, h) // 8)
                small = cv2.resize(crop, (max(1, w // blk), max(1, h // blk)), interpolation=cv2.INTER_AREA)
                img = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
            else:  # blur: shrink, blur, grow (cheap and very strong)
                small = cv2.resize(crop, (max(1, w // 10), max(1, h // 10)), interpolation=cv2.INTER_AREA)
                small = cv2.GaussianBlur(small, (0, 0), 3)
                img = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
            from PIL import Image, ImageTk
            photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)))
            self.images.append(photo)
            c.create_image(lx, ly, image=photo, anchor="nw")
        c.update_idletasks()
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, self.mx + ux0, self.my + uy0,
                            ux1 - ux0, uy1 - uy0, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        self.visible = True

    def help_text(self):
        s, a = self.state, self.args
        status = "ON" if s.enabled else "OFF"
        if not s.ready and not s.error:
            status += "  (starting...)"
        return (f"GameVeil  {status}   ·   {s.level}   ·   {s.mode}\n"
                f"Ctrl+Shift+B   censoring on / off\n"
                f"Ctrl+Shift+L   level  (mild / standard / strict)\n"
                f"Ctrl+Shift+M   style  (blackout / pixelate / blur)\n"
                f"Ctrl+Shift+H   {'unpin' if s.hud_pinned else 'pin'} this card\n"
                f"Ctrl+Shift+Q   quit")

    def update_hud(self, now):
        s = self.state
        if s.toast is not None:
            text, secs = s.toast
            s.toast = None
            self.toast_text, self.toast_until = text, now + secs
        if s.hud_pinned:
            text = self.help_text()
        elif now < self.toast_until:
            text = self.toast_text or self.help_text()
        else:
            text = None
        if text is None:
            if self.hud_visible:
                user32.ShowWindow(self.hud_hwnd, SW_HIDE)
                self.hud_visible = False
            return
        if text != self.hud_text or not self.hud_visible:
            self.hud_label.configure(text=text)
            self.hud.update_idletasks()
            w, h = self.hud.winfo_reqwidth(), self.hud.winfo_reqheight()
            x, y = self.mx + self.mw - w - 24, self.my + 24
            user32.SetWindowPos(self.hud_hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self.hud_text, self.hud_visible = text, True

    def print_stats(self, now):
        s = self.state
        dt = now - self.stat_t
        if dt < 5:
            return
        n = s.n_scans - self.stat_n
        cpu = (time.process_time() - self.stat_cpu) / dt * 100
        # Averages over this 5 s window only (earlier versions averaged since start).
        grabs = s.n_grabs - self.stat_grabs
        grab = (s.t_grab - self.stat_grab) / max(1, grabs) * 1000
        track = (s.t_track - self.stat_track) / max(1, grabs) * 1000
        infer = (s.t_infer - self.stat_infer) / max(1, n) * 1000
        full = (s.n_full - self.stat_full) / max(1, n) * 100
        print(f"  [stats] {n / dt:4.1f} scans/s ({full:3.0f}% full-res) | unchanged {s.n_unchanged - self.stat_unch:3d} | "
              f"grab {grab:4.1f} ms | track {track:4.1f} ms | detect {infer:4.1f} ms | CPU {cpu:4.1f}% of one thread "
              f"({cpu / os.cpu_count():.2f}% of the 7500F)")
        self.stat_t, self.stat_cpu, self.stat_n, self.stat_full = now, time.process_time(), s.n_scans, s.n_full
        self.stat_grab, self.stat_infer, self.stat_unch = s.t_grab, s.t_infer, s.n_unchanged
        self.stat_grabs, self.stat_track = s.n_grabs, s.t_track

    def tick(self):
        s = self.state
        if s.quit:
            self.root.destroy()
            return
        now = time.perf_counter()
        with s.lock:
            version, boxes, frame, last = s.version, s.boxes, s.frame, s.last_hit
        if s.enabled and boxes and now - last < self.args.hold:
            if version != self.drawn:
                self.render(boxes, frame)
                self.drawn = version
            elif int(now) != int(now - 0.01):  # once a second: stay above the game
                user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        else:
            self.hide()
        self.update_hud(now)
        if self.args.stats and s.ready:
            self.print_stats(now)
        # Poll fast only while caging; otherwise this loop is ~40 cheap wakeups/s.
        self.root.after(8 if self.visible else 25, self.tick)

    def run(self):
        self.root.after(25, self.tick)
        self.root.mainloop()


# --------------------------------------------------------------------------- install

INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Programs", "GameVeil")
INSTALLED_EXE = os.path.join(INSTALL_DIR, "GameVeil.exe")
VERSION_FILE = os.path.join(INSTALL_DIR, "version.txt")
CREATE_NEW_CONSOLE, CREATE_NO_WINDOW, DETACHED_PROCESS = 0x10, 0x08000000, 0x8


def _powershell(script):
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                   check=False, creationflags=CREATE_NO_WINDOW)


def _ps_quote(path):
    return "'" + path.replace("'", "''") + "'"


def install_or_run():
    """Running GameVeil.exe from anywhere (e.g. Downloads) installs or updates the copy in
    %LOCALAPPDATA%\\Programs\\GameVeil, adds Desktop + Start Menu shortcuts, and launches it.
    Running the installed copy (or a shortcut) just runs."""
    me = os.path.abspath(sys.executable)
    if os.path.normcase(me) == os.path.normcase(INSTALLED_EXE):
        return
    try:
        installed = open(VERSION_FILE).read().strip()
    except OSError:
        installed = None
    if installed != APP_VERSION or not os.path.exists(INSTALLED_EXE):
        print(f"Installing GameVeil {APP_VERSION} to {INSTALL_DIR} ...")
        os.makedirs(INSTALL_DIR, exist_ok=True)
        try:
            shutil.copy2(me, INSTALLED_EXE)
        except PermissionError:
            raise SystemExit("The installed GameVeil is running. Quit it (Ctrl+Shift+Q) and try again.")
        with open(VERSION_FILE, "w") as f:
            f.write(APP_VERSION)
        target = _ps_quote(INSTALLED_EXE)
        workdir = _ps_quote(INSTALL_DIR)
        _powershell(
            "$w = New-Object -ComObject WScript.Shell; "
            "foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { "
            "  $s = $w.CreateShortcut((Join-Path $d 'GameVeil.lnk')); "
            f"  $s.TargetPath = {target}; $s.WorkingDirectory = {workdir}; "
            "  $s.Description = 'GameVeil censor overlay'; $s.Save() }")
        print("Installed. Shortcuts added to the Desktop and Start Menu.")
        print("Next time, just open GameVeil from the Desktop or Start Menu.")
        print("You can delete the downloaded file.\n")
        time.sleep(2)
    subprocess.Popen([INSTALLED_EXE] + sys.argv[1:], cwd=INSTALL_DIR, creationflags=CREATE_NEW_CONSOLE)
    sys.exit(0)


def uninstall():
    _powershell(
        "foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { "
        "  Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $d 'GameVeil.lnk') }")
    if os.path.isdir(INSTALL_DIR):
        # The folder may hold this very exe, so delete it a moment after we exit.
        subprocess.Popen(f'cmd /c timeout /t 3 /nobreak >nul & rmdir /s /q "{INSTALL_DIR}"',
                         creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS)
    print("GameVeil uninstalled (shortcuts removed; program folder is deleted in a few seconds).")


def selftest(args):
    """Headless check used by the build: model loads, inference runs, capture libs import."""
    thr, classes = LEVELS["strict"]
    det = Detector(args.model, args.res, classes, thr, "cpu", extra_res=(args.light_res,))
    frame = np.zeros((1440, 2560, 4), np.uint8)
    t = time.perf_counter()
    for _ in range(10):
        boxes = det.detect(frame)
    ms = (time.perf_counter() - t) * 100
    assert boxes == [], boxes
    # Exercise the box/NMS path with a fake model output, on a skin-coloured frame.
    skin = np.zeros_like(frame)
    skin[:] = (120, 160, 210, 255)  # BGRA, inside the skin range
    real_run = det.sess.run
    L = det.labels
    fake = np.zeros((1, 4 + len(L), 6), np.float32)
    fake[0, :4, 0] = [160, 90, 40, 20]
    fake[0, 4 + L.index("BUTTOCKS_EXPOSED"), 0] = 0.9
    det.sess.run = lambda *a, **k: [fake]
    boxes = det.detect(skin, res=320)
    assert len(boxes) == 1 and abs(boxes[0][2] - 320) < 1, boxes  # 40px at 320 -> 320px at 2560
    assert det.detect(frame, res=320) == [], "no skin around it (clothing): dropped"
    # Skin check: a covered chest over fabric (T-shirt, dress) is dropped, over skin it's kept.
    fake[:] = 0
    fake[0, :4, 0] = [160, 90, 40, 20]
    fake[0, 4 + L.index("FEMALE_BREAST_COVERED"), 0] = 0.6
    assert det.detect(frame, res=320) == [], "covered chest over fabric must be dropped"
    assert len(det.detect(skin, res=320)) == 1, "covered chest over bare skin must be kept"
    # ...unless the face it belongs to is a man's (tank top, bare chest).
    fake[0, :4, 1] = [160, 60, 14, 14]
    fake[0, 4 + L.index("FACE_MALE"), 1] = 0.8
    assert det.detect(skin, res=320) == [], "a 'female' hit under a male face must be dropped"
    # A "female breast" on a male chest is dropped.
    fake[:] = 0
    fake[0, :4, 0] = fake[0, :4, 1] = [160, 90, 40, 20]
    fake[0, 4 + L.index("FEMALE_BREAST_EXPOSED"), 0] = 0.67
    fake[0, 4 + L.index("MALE_BREAST_EXPOSED"), 1] = 0.38
    labels_found = [c[4] for c in det.detect(skin, detail=True, res=320)]
    assert "FEMALE_BREAST_EXPOSED" not in labels_found, "male chest must not count as female breast"
    det.sess.run = real_run
    # Two-scan confirmation.
    weak, strong = (0, 0, 50, 50, "BUTTOCKS_EXPOSED", 0.4), (0, 0, 50, 50, "BUTTOCKS_EXPOSED", 0.9)
    assert confirm([weak], []) == [] and confirm([weak], [weak]) == [weak] and confirm([strong], []) == [strong]
    # Clothed people from gameplay frames, as (x, y, w, h, label, score, skin around, skin below):
    # a T-shirt back, a T-shirt chest, Jason's cap - none may be covered; a bikini top is.
    strict_thr, strict_cls = LEVELS["strict"]
    clothed = [(500, 300, 200, 200, "BUTTOCKS_COVERED", 0.62, 0.3, 0.1),
               (900, 300, 100, 80, "FEMALE_BREAST_COVERED", 0.66, 0.4, 0.05),
               (1500, 100, 120, 90, "BUTTOCKS_COVERED", 0.62, 0.2, 0.3)]
    assert select_covers(clothed, set(strict_cls), strict_thr) == [], "clothed people must not be covered"
    bikini = [(500, 300, 100, 80, "FEMALE_BREAST_COVERED", 0.63, 0.55, 0.7)]
    assert len(select_covers(bikini, set(strict_cls), strict_thr)) == 1, "bikini must be covered on strict"
    # Tracker: a cover follows a textured patch that moves; a camera cut drops it;
    # a carried cover with nobody left there is dropped at the next scan.
    rng = np.random.default_rng(1)
    tex = cv2.resize(rng.integers(0, 255, (180, 320, 3), dtype=np.uint8), (2560, 1440), interpolation=cv2.INTER_NEAREST)
    f0 = np.dstack([tex, np.full((1440, 2560), 255, np.uint8)])
    f1 = np.roll(f0, (24, 40), axis=(0, 1))
    tr = Tracks()
    tr.cut(f0)
    tr.confirm([(1000, 600, 160, 120)], f0, f0, 0.0)
    assert tr.update(f1, 0.03) and len(tr.items) == 1, tr.items
    bx, by = tr.boxes()[0][:2]
    assert abs(bx - 1040) <= 8 and abs(by - 624) <= 8, tr.boxes()
    assert not tr.update(np.full_like(f1, 230), 0.06) and tr.items == [], "camera cut must drop covers"
    tr.confirm([(1000, 600, 160, 120)], f0, f0, 0.1)
    tr.confirm([], f0, f0, 0.2, presence=[(0, 0, 50, 50)])
    assert tr.items == [], "a carried cover with no person there must be dropped"
    # Visibility guards.
    W, H = 2560, 1440
    small = plan_covers([(100, 100, 200, 300)], W, H, 0.15, 40, "blackout", 0.12, 0.35)
    assert small == [(70, 60, 330, 440, "blackout")], small  # pad 30 x, 45->40 y (capped)
    huge = plan_covers([(0, 0, 1200, 900)], W, H, 0.15, 40, "blackout", 0.12, 0.35)
    assert huge[0][4] == "blur", huge
    many = plan_covers([(i * 500, 0, 450, 800) for i in range(5)], W, H, 0.15, 40, "pixelate", 0.12, 0.35)
    assert all(r[4] == "blur" for r in many), many
    assert plan_covers([(100, 100, 200, 300)], W, H, 0.15, 40, "pixelate", 0.12, 0.35)[0][4] == "pixelate"
    for mod in ("mss", "bettercam", "PIL.ImageTk"):
        importlib.import_module(mod)
    print(f"selftest ok: {det.provider}, {ms:.1f} ms/scan on CPU, providers {ort.get_available_providers()}")


# --------------------------------------------------------------------------- main

def parse_args():
    p = argparse.ArgumentParser(description="GameVeil: real-time censor overlay for PC games.")
    p.add_argument("--mode", choices=MODES, default="blackout",
                   help="how to cover at start (blackout is the cheapest); Ctrl+Shift+M cycles")
    p.add_argument("--level", choices=list(LEVELS), default="standard",
                   help="what to cover at start; Ctrl+Shift+L cycles")
    p.add_argument("--threshold", type=float, default=None,
                   help="override the level's confidence threshold 0-1 (lower = more cautious)")
    p.add_argument("--pad", type=float, default=0.15, help="extra margin around each box, as a fraction of its size")
    p.add_argument("--pad-max", type=int, default=40, help="cap on that margin, in pixels")
    p.add_argument("--big", type=float, default=0.12,
                   help="a single cover bigger than this share of the screen is blurred, not blacked out")
    p.add_argument("--cap", type=float, default=0.35,
                   help="if covers add up to more than this share of the screen, all are blurred")
    p.add_argument("--hold", type=float, default=0.5, help="seconds a box stays after its last detection")
    p.add_argument("--scan-fps", type=float, default=None,
                   help="scans per second while nothing is caged (default: 12, or 20 on strict)")
    p.add_argument("--track-fps", type=float, default=30, help="scans per second while something is caged")
    p.add_argument("--monitor", type=int, default=0, help="monitor index (0 = primary)")
    p.add_argument("--device", choices=["gpu", "cpu"], default="gpu", help="gpu = 6800 XT via DirectML")
    p.add_argument("--model", default=None, help="path to a NudeNet .onnx model (default: bundled 320n)")
    p.add_argument("--res", type=int, default=960,
                   help="model input long side when people are on screen (multiple of 32)")
    p.add_argument("--light-res", type=int, default=640,
                   help="model input long side otherwise; 0 = always use --res")
    p.add_argument("--no-context", action="store_true", help="disable the context rules (raw model output)")
    p.add_argument("--no-confirm", action="store_true", help="disable two-scan confirmation")
    p.add_argument("--classes", default=None, help="override the level's classes (comma-separated NudeNet names)")
    p.add_argument("--priority", choices=["below", "normal"], default="below", help="process CPU priority")
    p.add_argument("--cores", default=None, help="pin to logical cores, e.g. 10,11 (default: let Windows decide)")
    p.add_argument("--stats", action="store_true", help="print timing and CPU use every 5 s")
    p.add_argument("--version", action="version", version=f"GameVeil {APP_VERSION}")
    p.add_argument("--uninstall", action="store_true", help="remove the installed copy and its shortcuts")
    p.add_argument("--no-install", action="store_true", help="run this exe in place without installing")
    p.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    a.model = a.model or default_model_path()
    if a.classes:
        a.classes = [c.strip() for c in a.classes.split(",") if c.strip()]
    if (a.scan_fps is not None and a.scan_fps <= 0) or a.track_fps <= 0:
        p.error("--scan-fps and --track-fps must be positive")
    return a


def main():
    args = parse_args()
    if args.uninstall:
        uninstall()
        return
    if not os.path.exists(args.model):
        sys.exit(f"Model not found: {args.model}\nRun setup.bat first.")
    if args.selftest:
        selftest(args)
        return
    if FROZEN and not args.no_install:
        install_or_run()

    proc = kernel32.GetCurrentProcess()
    if args.priority == "below":
        kernel32.SetPriorityClass(proc, BELOW_NORMAL_PRIORITY_CLASS)
    if args.cores:
        mask = sum(1 << int(c) for c in args.cores.split(","))
        kernel32.SetProcessAffinityMask(proc, mask)

    import mss
    with getattr(mss, "MSS", mss.mss)() as sct:
        if args.monitor + 1 >= len(sct.monitors):
            sys.exit(f"No monitor {args.monitor}; found {len(sct.monitors) - 1}.")
        mon = dict(sct.monitors[args.monitor + 1])
    args.frame_shape = (mon["height"], mon["width"])

    print("GameVeil starting (Ctrl+Shift+B toggle, Ctrl+Shift+H help card, Ctrl+Shift+Q quit)")
    print(f"  monitor : {args.monitor} ({mon['width']}x{mon['height']}), level: {args.level}, style: {args.mode}")
    state = State()
    state.level, state.mode = args.level, args.mode
    threading.Thread(target=worker, args=(state, args), daemon=True).start()
    threading.Thread(target=hotkeys, args=(state,), daemon=True).start()
    Overlay(state, args, mon).run()
    if state.error:
        sys.exit("GameVeil " + state.error)
    print("GameVeil stopped.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        # Keep the console open on errors when started by double-click.
        if FROZEN and e.code not in (0, None) and "--selftest" not in sys.argv:
            print(e.code if isinstance(e.code, str) else f"Exited with code {e.code}")
            input("Press Enter to close...")
        raise
    except Exception:
        if not FROZEN or "--selftest" in sys.argv:
            raise
        import traceback
        traceback.print_exc()
        input("GameVeil crashed (details above). Press Enter to close...")
        sys.exit(1)
