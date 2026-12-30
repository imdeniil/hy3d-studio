import os
import sys
import time
from pathlib import Path

import torch
from PIL import Image

HUNYUAN_DIR = os.path.abspath(os.path.expanduser(os.environ.get("HY3D_HUNYUAN3D2_DIR", ""))) if os.environ.get("HY3D_HUNYUAN3D2_DIR") else ""
if HUNYUAN_DIR:
    sys.path.insert(0, HUNYUAN_DIR)
from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

SHAPE_MODEL = os.path.expanduser(os.environ.get("HY3D_SHAPE_MODEL", "tencent/Hunyuan3D-2mv"))


def main() -> None:
    views_dir, out = Path(sys.argv[1]), sys.argv[2]
    images = {
        name: Image.open(views_dir / f"{name}.png").convert("RGBA")
        for name in ("front", "left", "back", "right")
    }
    pipeline = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
        SHAPE_MODEL,
        subfolder="hunyuan3d-dit-v2-mv",
        variant="fp16",
    )
    t0 = time.time()
    mesh = pipeline(
        image=images,
        num_inference_steps=30,
        octree_resolution=256,
        num_chunks=10000,
        generator=torch.manual_seed(42),
        output_type="trimesh",
    )[0]
    mesh.export(out)
    print(f"shape done in {time.time() - t0:.1f}s verts={len(mesh.vertices)} faces={len(mesh.faces)} -> {out}")


if __name__ == "__main__":
    main()
