"""Build the TD application icon without runtime font dependencies."""

from pathlib import Path
import os
from PIL import Image, ImageDraw, ImageFont

root = Path(__file__).resolve().parent.parent
assets = root / "assets"
assets.mkdir(exist_ok=True)
fonts = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arialbd.ttf",
         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")]
font_path = next((path for path in fonts if path.is_file()), None)
if font_path is None:
    raise SystemExit("需要 Arial Bold 或 DejaVu Sans Bold 来生成图标。已有 PNG/ICO 可直接使用。")
image = Image.new("RGB", (1024, 1024), "#2463eb")
draw = ImageDraw.Draw(image)
font = ImageFont.truetype(str(font_path), 556)
bounds = draw.textbbox((0, 0), "TD", font=font)
draw.text(((1024 - (bounds[2] - bounds[0])) / 2 - bounds[0],
           (1024 - (bounds[3] - bounds[1])) / 2 - bounds[1]), "TD", font=font, fill="white")
for size in (40, 128, 256, 512):
    image.resize((size, size), Image.Resampling.LANCZOS).save(assets / f"td-{size}.png")
image.resize((256, 256), Image.Resampling.LANCZOS).save(assets / "td.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
(assets / "td.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><rect width="512" height="512" fill="#2463eb"/><text x="256" y="268" fill="white" font-family="Arial,DejaVu Sans,sans-serif" font-size="278" font-weight="700" text-anchor="middle" dominant-baseline="middle">TD</text></svg>\n', encoding="utf-8")
print("TD icons generated.")
