Download **GameVeil.exe** below and double-click it.

- First run: installs to `%LOCALAPPDATA%\Programs\GameVeil`, adds Desktop and Start Menu shortcuts, and starts.
- After that: open GameVeil from the shortcut.
- Set your game to **Borderless Windowed**. Ctrl+Shift+B toggles, Ctrl+Shift+Q quits.

The exe isn't code-signed, so Windows SmartScreen may say "Windows protected your PC": click **More info → Run anyway**.

## What's new in 1.0.2

- **No more covers on clothed people.** Strict no longer covers a clothed back, neck, cap, shorts or a shirt with a bit of cleavage, or a man's bare chest. Swimwear covers now need clearly bare skin next to them. Tested on 56 gameplay frames, 126 trailer frames and a beach video: no false covers on either level.
- **No blinking.** A cover that's up stays through one missed scan, and boxes hold 0.5 s.
- **Faster to appear on camera cuts.** Confident hits show on the first scan instead of waiting for a second.
- **Honest stats.** `--stats` now shows timings for the last 5 seconds instead of averages since start.

## What's new in 1.0.3

- **Tested on 818 GTA VI frames** from beaches, pool parties, a nightclub, strip-club exteriors and free roam; every detection hand-checked.
- **Skin check.** Swimwear only gets covered when there's bare skin around it (below it, for tops). T-shirts, caps, jeans, denim shorts and tank tops aren't covered: 0 of 66 clothing detections pass.
- **Men are left alone.** "Female" hits under a man's face are dropped, and "covered buttocks" (which mostly hit T-shirt backs) is no longer used.
- **Strict catches more swimwear:** 24 of 56 real bikini detections, up from 3.
- Known: strict may still cover a belly-baring crop top or a skin-coloured dress.

## What's new in 1.0.4

- **Covers follow people.** A tracker moves each cover with the person 30 times a second between model scans, and keeps it on when the model briefly loses her. On 30 fps test clips with an in-game scan delay, covers were on target up to 49% more often, and covers left behind on empty spots dropped by about a third.
- **No flicker from missed scans:** 1 short gap in 600 test frames.
- Detection now runs in its own thread, so a slow scan never freezes the covers.
- `--stats` also shows the tracker's time per frame (about 3 ms).

## What's new in 1.0.5

- Review round: three rules that no longer changed any result on the 818 test frames were removed (the tracker and skin check made them redundant). One of them was blocking a real catch: trailer test set now 2/9 on standard (was 1/9) and 5/9 on strict (was 4/9), with no new false covers.
- Covers are only redrawn when one really moved: about 15% fewer redraws, which matters with blur and pixelate.
