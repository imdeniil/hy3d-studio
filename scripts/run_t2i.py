import os
import sys
import time
from pathlib import Path

import torch
from diffusers import AutoencoderKL, StableDiffusionXLPipeline

BASE_MODEL = os.path.expanduser(
    os.environ.get("HY3D_SDXL_MODEL", "stabilityai/stable-diffusion-xl-base-1.0")
)
VAE_MODEL = os.path.expanduser(
    os.environ.get("HY3D_SDXL_VAE_MODEL", "madebyollin/sdxl-vae-fp16-fix")
)

SUFFIX = (
    "single object only, centered, close-up, fills most of the frame, "
    "plain light gray background, studio lighting, high detail"
)
NEGATIVE = (
    "multiple objects, two objects, text, letters, watermark, logo, collage, "
    "cropped, part of object, blurry, low quality, deformed"
)


def main() -> None:
    prompt_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    user_prompt = prompt_path.read_text(encoding="utf-8").strip()
    prompt = f"{user_prompt}, {SUFFIX}"
    seed = int(os.environ.get("HY3D_T2I_SEED", "42"))
    steps = int(os.environ.get("HY3D_T2I_STEPS", "20"))
    vae = AutoencoderKL.from_pretrained(VAE_MODEL, torch_dtype=torch.float16, local_files_only=True)
    pipe = StableDiffusionXLPipeline.from_pretrained(
        BASE_MODEL,
        vae=vae,
        torch_dtype=torch.float16,
        local_files_only=True,
    )
    pipe.to("cuda")
    t0 = time.time()
    image = pipe(
        prompt=prompt,
        negative_prompt=NEGATIVE,
        num_inference_steps=steps,
        guidance_scale=6.5,
        width=1024,
        height=1024,
        generator=torch.Generator(device="cuda").manual_seed(seed),
    ).images[0]
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    print(f"t2i done in {time.time() - t0:.1f}s seed={seed} -> {out}")


if __name__ == "__main__":
    main()
