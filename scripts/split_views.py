import sys
from pathlib import Path

from PIL import Image
from rembg import remove

NAMES = ("front", "left", "back", "right")


def main() -> None:
    grid_path, out_dir = sys.argv[1], Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    grid = Image.open(grid_path).convert("RGB")
    w, h = grid.size
    view_w = w // len(NAMES)
    for i, name in enumerate(NAMES):
        view = grid.crop((i * view_w, 0, (i + 1) * view_w, h))
        cut = remove(view)
        cut.save(out_dir / f"{name}.png")
        print(f"{name}: {cut.size} {cut.mode}")


if __name__ == "__main__":
    main()
