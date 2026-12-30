import argparse
from pathlib import Path

from PIL import Image
from rembg import remove

NAMES = ("front", "left", "back", "right")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("grid_path")
    parser.add_argument("out_dir")
    parser.add_argument("--num-views", type=int, default=6)
    parser.add_argument("--indices", type=str, default="0,2,3,4")
    args = parser.parse_args()

    indices = [int(x.strip()) for x in args.indices.split(",") if x.strip()]
    if len(indices) != len(NAMES):
        raise SystemExit(f"need {len(NAMES)} view indices, got {len(indices)}")
    if len(set(indices)) != len(indices):
        raise SystemExit("view indices must be unique")

    grid_path = Path(args.grid_path)
    out_dir = Path(args.out_dir)
    grid = Image.open(grid_path).convert("RGB")
    w, h = grid.size
    view_w = w // args.num_views
    if view_w <= 0:
        raise SystemExit("grid is too small for the requested num_views")

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, idx in zip(NAMES, indices):
        if idx < 0 or idx >= args.num_views:
            raise SystemExit(f"view index {idx} out of range 0..{args.num_views - 1}")
        view = grid.crop((idx * view_w, 0, (idx + 1) * view_w, h))
        cut = remove(view)
        cut.save(out_dir / f"{name}.png")
        print(f"{name}: idx={idx} {cut.size} {cut.mode}")


if __name__ == "__main__":
    main()
