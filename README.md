# GameVeil

Real-time censor overlay for PC games. It watches the screen, finds explicit
areas with the open-source NudeNet model, and covers them with a black box,
pixelation or blur. It never touches the game's files or memory, so it works
with any game and gives anti-cheat nothing to detect.

Tuned for **Ryzen 5 7500F + Radeon RX 6800 XT** (Windows 10 2004+ / 11).

## Download and run

1. Download **[GameVeil.exe](https://github.com/zain4838/GameVeil/releases/latest/download/GameVeil.exe)**
   from the latest release.
2. Double-click it. The first time, it installs itself to
   `%LOCALAPPDATA%\Programs\GameVeil`, adds Desktop and Start Menu shortcuts, and starts.
   After that, open **GameVeil** from the shortcut. Running a newer download updates it.
3. In the game's display settings, pick **Borderless Windowed**
   (no app can draw over exclusive Fullscreen).

The exe isn't code-signed, so Windows SmartScreen may say "Windows protected your PC".
Click **More info → Run anyway**.

| Hotkey | Action |
|---|---|
| Ctrl+Shift+B | censoring on / off (a short ON/OFF notice appears) |
| Ctrl+Shift+L | level: mild → standard → strict |
| Ctrl+Shift+M | style: blackout → pixelate → blur |
| Ctrl+Shift+H | pin / unpin the help card (status and keys) |
| Ctrl+Shift+Q | quit |

The help card shows the keys for a few seconds at start, then gets out of the way.
Nothing else is drawn on screen unless something is being covered or you pin the card.

To uninstall, run `GameVeil.exe --uninstall`.

## What it covers

| Level | Covers | Confidence needed |
|---|---|---|
| mild | exposed breasts, genitals, buttocks, anus | 0.45 (clear cases only) |
| **standard** (default) | same as mild | 0.35 (tuned for game graphics) |
| strict | the above, plus bikini/lingerie tops and bottoms (only with bare skin around them; men are left alone) | 0.30, and scans 20×/s instead of 12×/s to keep up with dancing |

The model was trained on photos, and game characters usually score lower than real people,
so `standard` sits below NudeNet's usual 0.4–0.5.

**How it avoids covering the wrong things.** Without extra rules, the model covers T-shirts,
shorts, a man's back, caps, clouds and bare male chests. GameVeil checks context before covering anything:

- **Skin check.** Swimwear sits in bare skin; a T-shirt, a cap, jeans or a dress don't. A bikini
  top needs bare skin below it (belly), a bikini bottom or bare buttocks need skin around them.
- **Whose body is it?** A "female" detection under a man's face (bare chest, tank top) is dropped.
- "Covered buttocks" isn't used at all: it fired more on men's T-shirt backs than on bikinis.
- A nudity detection also needs a bare belly next to it, or very high confidence.
- Weak detections must show up in two scans in a row.

**Covers follow people.** The model scans 12-20 times a second, but in-game each scan can take
50-150 ms on a busy GPU. Between scans a tracker (template matching on the CPU, ~3 ms a frame)
moves each cover with the person at 30 fps and keeps it on when the model briefly misses her.
It never starts a cover itself, and drops one on a camera cut, when the model no longer sees any
part of a person there, or after 2 s without the model confirming it.

It looks at a 640 px view of the screen, and a sharper 960 px view whenever people are on screen.
Tested on 818 frames (GTA VI gameplay from beaches, pool parties, a nightclub, strip-club exteriors
and free roam, plus the trailers and a beach video): standard never covered clothing; strict covered
about half the swimwear the model can see and nothing clothed except a beige dress and belly-baring
crop tops, which it can't tell from bikini tops (see [tests/README.md](tests/README.md)).

| Style | Looks like | Cost |
|---|---|---|
| **blackout** (default) | solid black box, nothing visible | lowest |
| pixelate | big mosaic blocks, about 8 across the box, so colours show but no detail | a little more |
| blur | heavy blur (shrunk 10×, blurred, enlarged) with only vague colours; it isn't see-through | a little more |

**You can always see where you're going.** Covers never take over the screen:

- Each box gets a 15% margin, capped at 40 px.
- Any single cover bigger than 12% of the screen is blurred instead of blacked out.
- If covers add up to more than 35% of the screen, all of them switch to blur.
- Covers clear as soon as the tracker or the next scan finds nobody there (at most 2 s without the model confirming them).

## Why it barely costs anything on this PC

- **Detection runs on the 6800 XT through DirectML**, with the small 320px model.
  Each scan takes the GPU about a millisecond. At 12 scans a second, that's
  around 1% of its time. The Ryzen 7500F has no integrated GPU, so it always
  uses the 6800 XT.
- **No work when nothing changes.** Desktop Duplication reports "no new frame"
  for static screens, and those scans are skipped.
- **Slow when idle, fast only when needed.** It scans 12 times a second normally
  and 30 times a second only while something is covered.
- **The overlay window is hidden whenever there's nothing to cover.** Most of the
  time, Windows draws the game exactly as if GameVeil wasn't running. When it does
  appear, the window is only as big as the boxes and ignores clicks.
- **It never fights the game for CPU.** It runs at below-normal priority with one
  inference thread and doesn't spin-wait, using a few percent of one thread.

A literal 0% impact isn't possible for any program that looks at the screen.
The goal here is an impact too small to show up in your FPS counter.

## Check the impact yourself

1. Run `GameVeil.exe --stats` (or `run-stats.bat` from source). Every 5 seconds it prints scans per second,
   capture and detection time, and its CPU use.
2. Turn on the Adrenalin performance overlay (Ctrl+Shift+O), stand still in
   a busy spot, and toggle GameVeil with Ctrl+Shift+B. Compare the FPS and
   frame time.

## Tuning

Add options after the exe in the shortcut's Target (for example
`...\GameVeil.exe --mode pixelate`), or pass them to `run.bat` when running from source:

| Option | Default | Notes |
|---|---|---|
| `--level mild\|standard\|strict` | standard | starting level (Ctrl+Shift+L cycles) |
| `--mode blackout\|pixelate\|blur` | blackout | starting style (Ctrl+Shift+M cycles) |
| `--threshold 0.30` | from level | override the level's confidence: lower catches more, with more false alarms |
| `--classes A,B,...` | from level | override the level's NudeNet classes |
| `--scan-fps 12` | 12 (20 on strict) | raise to react faster, lower to save more |
| `--track-fps 30` | 30 | rate while something is covered (follows motion) |
| `--pad 0.15` | 0.15 | bigger margin hides lag on fast camera moves |
| `--pad-max 40` | 40 | cap on the margin, in pixels |
| `--big 0.12` | 0.12 | single covers bigger than this share of the screen are blurred, not black |
| `--cap 0.35` | 0.35 | if covers add up to more than this share of the screen, all are blurred |
| `--hold 0.5` | 0.5 | seconds a box stays after its last detection |
| `--monitor 1` | 0 | for a second screen |
| `--res 960` | 960 | sharper view used when people are on screen (multiple of 32) |
| `--light-res 640` | 640 | view used otherwise; `0` = always use `--res` |
| `--no-context` / `--no-confirm` | off | turn off the context rules / two-scan confirmation |
| `--device cpu` | gpu | only if DirectML fails |
| `--cores 10,11` | off | pin to one physical core (logical 10,11) if you want it fully fenced off |
| `--priority normal` | below | if the game is maxing the CPU and caging gets slow |

## Limits

- Covers rectangles, not outlines. The model sometimes misses things (dark night scenes,
  people seen from far behind), so treat it as a strong filter, not a guarantee.
- Expect roughly 50–120 ms from content appearing to the box appearing.
  The idle scan rate is the main factor.
- If Windows can't hide the overlay from capture (older than 10 version 2004),
  boxes may flicker.

## Run from source / build

- From source: install Python 3.11, run `setup.bat`, then `run.bat`.
- The exe is built on GitHub Actions (`.github/workflows/build.yml`). Every push to `main` builds and
  self-tests it, and a `v*` tag publishes a release. Bump `APP_VERSION` in `gameveil.py` to match the tag.
