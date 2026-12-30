import sys
from pathlib import Path

from PIL import Image
from rembg import remove


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    img = Image.open(src).convert("RGB")
    out = remove(img)
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    out.save(dst)
    print(f"prepared {src} -> {dst} mode={out.mode} size={out.size}")


if __name__ == "__main__":
    main()
