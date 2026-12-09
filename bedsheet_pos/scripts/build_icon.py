"""Helper script to convert shop logo image into multi-size Windows .ico file and place in assets/."""
from __future__ import annotations

from pathlib import Path
from PIL import Image

def generate_logo_ico() -> None:
    root = Path(__file__).resolve().parents[1]
    source_candidates = [
        root.parent / "public" / "assets" / "aistudio" / "Gemini_Generated_Image_92saoe92saoe92sa_4dc1a840.jpeg",
        Path("public/assets/aistudio/Gemini_Generated_Image_92saoe92saoe92sa_4dc1a840.jpeg"),
        root / "assets" / "logo.png",
    ]

    source_path = None
    for cand in source_candidates:
        if cand.exists():
            source_path = cand
            break

    if source_path is None:
        raise FileNotFoundError("Source logo image not found in public assets.")

    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    target_png = assets_dir / "logo.png"
    target_ico = assets_dir / "logo.ico"

    img = Image.open(source_path).convert("RGBA")
    img.save(target_png, "PNG")

    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(target_ico, format="ICO", sizes=sizes)
    print(f"Successfully generated {target_png} and {target_ico}")

if __name__ == "__main__":
    generate_logo_ico()
