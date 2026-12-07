"""Assemble the README GIF from recorded frames (web/demo, `npm run demo`).

    pip install pillow
    python scripts/make_gif.py web/demo/frames docs/demo.gif [--width 900]
"""

import argparse
import json
from pathlib import Path

from PIL import Image


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frames", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--width", type=int, default=900)
    ap.add_argument("--colors", type=int, default=128)
    args = ap.parse_args()
    spec = json.loads((args.frames / "frames.json").read_text())
    images, durations = [], []
    for f in spec:
        im = Image.open(args.frames / f["file"]).convert("RGB")
        h = round(im.height * args.width / im.width)
        im = im.resize((args.width, h), Image.LANCZOS)
        images.append(im.quantize(colors=args.colors, method=Image.MEDIANCUT,
                                  dither=Image.Dither.NONE))
        durations.append(f["ms"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(args.out, save_all=True, append_images=images[1:], duration=durations,
                   loop=0, optimize=True, disposal=1)
    print(f"{args.out}: {len(images)} frames, {sum(durations) / 1000:.1f} s, "
          f"{args.out.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
