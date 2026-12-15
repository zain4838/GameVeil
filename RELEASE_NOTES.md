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
