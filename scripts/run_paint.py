import os
import sys
import time
from pathlib import Path

HUNYUAN21_DIR = os.path.abspath(os.path.expanduser(os.environ.get("HY3D_HUNYUAN3D21_DIR", ""))) if os.environ.get("HY3D_HUNYUAN3D21_DIR") else ""
if HUNYUAN21_DIR:
    sys.path.insert(0, os.path.join(HUNYUAN21_DIR, "hy3dpaint"))
    sys.path.insert(0, HUNYUAN21_DIR)
REALESRGAN_CKPT = os.path.abspath(
    os.path.expanduser(
        os.environ.get(
            "HY3D_REALESRGAN_CKPT",
            str(Path(HUNYUAN21_DIR or ".") / "hy3dpaint" / "ckpt" / "RealESRGAN_x4plus.pth"),
        )
    )
)


def _model_ref(value: str) -> str:
    """Resolve a local path now (before any chdir); leave repo ids untouched."""
    value = os.path.expanduser(value)
    if os.path.isabs(value) or os.path.exists(value):
        return os.path.abspath(value)
    return value


PAINT_MODEL = _model_ref(os.environ.get("HY3D_PAINT_MODEL", "tencent/Hunyuan3D-2.1"))
DINO_MODEL = _model_ref(os.environ.get("HY3D_DINO_MODEL", "facebook/dinov2-giant"))

from torchvision_fix import fix_torchvision_functional_tensor

fix_torchvision_functional_tensor()

from textureGenPipeline import Hunyuan3DPaintConfig, Hunyuan3DPaintPipeline


def main() -> None:
    mesh_path = os.path.abspath(os.path.expanduser(sys.argv[1]))
    image_path = os.path.abspath(os.path.expanduser(sys.argv[2]))
    out_dir = Path(sys.argv[3]).expanduser().resolve()
    if HUNYUAN21_DIR:
        os.chdir(HUNYUAN21_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    config = Hunyuan3DPaintConfig(max_num_view=6, resolution=512)
    config.realesrgan_ckpt_path = REALESRGAN_CKPT
    config.multiview_pretrained_path = PAINT_MODEL
    config.dino_ckpt_path = DINO_MODEL
    pipeline = Hunyuan3DPaintPipeline(config)
    t0 = time.time()
    out = pipeline(mesh_path=mesh_path, image_path=image_path, save_glb=True)
    glb = os.path.splitext(out)[0] + ".glb"
    print(f"paint done in {time.time() - t0:.1f}s obj={out} glb={glb}")


if __name__ == "__main__":
    main()
