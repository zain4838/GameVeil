# Detection tests

`eval_frames.py` runs GameVeil's real detection code (the same `Detector`, gating and
context rules as the app) on a folder of screenshots, on any OS:

```
pip install numpy opencv-python onnxruntime && pip install --no-deps nudenet==3.4.2
python tests/eval_frames.py path/to/frames tests/labels_gta6_trailers.json
```

## Results for v1.0.1 (126 trailer frames + 9 frames of a beach video)

| | v1.0.0 (320px square) | v1.0.1 |
|---|---|---|
| Strict: swimwear scenes caught | almost none (0/9 beach-video frames) | 5/9 trailer scenes, 9/9 beach-video frames |
| Strict: false-alarm frames (no swimwear or nudity) | n/a | 1/126 (a car seat; two-scan confirmation usually filters it) |
| Standard: false-alarm frames (the trailers have no nudity) | n/a | 0/126 |

What changed and why:

- **Bigger input that keeps the screen's shape.** The model used to see a 2560x1440 screen
  squeezed into a 320x320 square, which left a woman lying on a beach about 50 px long. Now it
  sees 640x384, and 960x544 whenever people are on screen.
- **Context rules.** The raw model flags T-shirts as "covered breast" at up to 0.71, and clouds,
  arms and men's chests as nudity at 0.35–0.67. Bikini or underwear detections now need a bare
  belly next to them. Nudity detections need one too, or a score of at least 0.60. A "female
  breast" on a male chest is dropped.
- **Two-scan confirmation.** Weak hits must show up in two scans in a row.

Known misses: dark night scenes and people seen from far behind (t1_026, t1_054). These are
limits of the model itself.
