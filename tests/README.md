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

## v1.0.5: review round

Each rule switched off in turn on all 818 frames. Removed because they changed nothing: the
male-chest overlap rule (the face rule covers it) and the "skin ring on top of belly context"
requirement, whose removal added one real catch in the trailers (standard 2/9, strict 5/9, no new
false covers). Kept: the face rule (without it, 2 more covers on men and a false cover in a trailer)
and the belly context for covered classes (4 of 24 strict catches depend on it).

Tried and rejected for the tracker: moving lost covers with the whole camera shift, and letting a
lost cover keep searching. Together: pool fight +12 hits but beach clip strays 10 -> 30 of 145.
Not a net win.

## v1.0.4: tracking between scans (30 fps clips)

Two 5-second clips captured at 30 fps (a fight at a pool party, a woman walking at a beach gym),
replayed with the model's answer arriving 100 ms or 170 ms late, as on a GPU busy with the game.
"Hit" = the model's own detection on that exact frame has a cover on it; "stray" = a cover where
the model sees no part of a person on that frame.

| clip, delay | v1.0.3 hit | v1.0.4 hit | v1.0.3 stray | v1.0.4 stray |
|---|---|---|---|---|
| pool fight, 100 ms | 125/191 | 137/191 | 41% | 29% |
| beach gym, 100 ms | 108/135 | 125/135 | 1% | 2% |
| pool fight, 170 ms | 93/191 | 105/191 | 57% | 41% |
| beach gym, 170 ms | 69/135 | 103/135 | 15% | 8% |

Short gaps where a cover dropped and came back: 1 in 600 frames. A street clip: no covers at all.
Remaining strays are covers lagging for a moment during fast camera swings.

## v1.0.3: 818 frames, hand-labelled detections

627 more gameplay frames (two beach videos, a pool-party video, a nightclub tour, strip-club
exteriors, an hour of free roam), captured fullscreen at 2560x1440. Every model detection
scoring 0.3+ on them (135) was labelled by eye: 56 real swimwear/skin, 13 borderline (bikini
tops or crop tops worn with jeans), 66 clothing (T-shirt backs, Jason's cap, tank tops, jeans,
denim shorts, a Hawaiian shirt).

Scores alone can't separate them (a T-shirt back scored 0.62 as "covered buttocks", real bikini
bottoms 0.34-0.46), so v1.0.3 adds a skin check (skin-coloured share around the box, or below it
for chests) and drops "female" hits under a male face. Cut-offs were chosen so no clothing
detection passes.

| | standard | strict |
|---|---|---|
| Labelled swimwear detections covered (of 56) | 5 (thongs) | 24 |
| Labelled clothing detections covered (of 66) | 0 | 0 |
| Other frames covered wrongly (191 earlier frames) | 0 | 3: a beige dress (t2_094), two belly-baring crop tops |
| Beach video | - | 9/9 |

Replaying the scan loop on four 5-second clips at 10 fps: covers land on the women, never on
Jason, one single-scan gap in 200 frames. Some clear bikinis get no model detection at all for
seconds at a time (the model's limit; NudeNet's larger 640m model found nothing more).

## v1.0.2: clothed people in gameplay

In play, v1.0.1 on strict covered a clothed Jason (back, neck, cap) and Lucia/Mandy in shirts and
shorts. On 56 gameplay frames the raw model called men's backs and shirts "covered buttocks"
(0.30–0.41), a crop top "covered breast" (0.73, belly only 0.50) and Jason's bare chest
"female breast" (0.71). v1.0.2: covered classes (chest, groin, buttocks) need a belly scoring
≥0.60 next to them (bikinis score 0.67–0.79); unaided nudity needs ≥0.75; bare male chests are
no longer covered on strict. On all 191 frames (trailers, gameplay, beach video): **0 false
alarms** on both levels; strict caught 13/18 (4/9 trailer scenes, lost the mud pit; 9/9 beach).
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
