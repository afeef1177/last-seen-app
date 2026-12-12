"""Real image analysis with Pillow: resolution, brightness/lighting class,
blur estimate, dominant colours. These are genuinely computed from the
uploaded pixels and labelled as such. Person detection / pose / Re-ID are
NOT done here — see adapters.py (labelled simulation)."""
from __future__ import annotations

import colorsys
import hashlib
import io
import math

from PIL import Image, ImageFilter, ImageStat


def analyse_image(data: bytes) -> dict:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = img.size
    small = img.resize((min(w, 256), max(1, int(h * min(w, 256) / w))))
    stat = ImageStat.Stat(small.convert("L"))
    brightness = stat.mean[0] / 255.0
    # Saturation near zero + dark => likely infrared/greyscale night footage.
    hsv = small.convert("HSV")
    saturation = ImageStat.Stat(hsv.split()[1]).mean[0] / 255.0
    if brightness < 0.18 and saturation < 0.12:
        condition = "ir"
    elif brightness < 0.30:
        condition = "night"
    elif brightness < 0.45:
        condition = "dusk"
    else:
        condition = "day"
    # Blur estimate: variance of Laplacian approximation via edge energy.
    edges = small.convert("L").filter(ImageFilter.FIND_EDGES)
    edge_var = ImageStat.Stat(edges).var[0]
    blur_score = round(min(1.0, edge_var / 900.0), 3)  # 1 = sharp
    colours = dominant_colours(small, k=5)
    quality = round(min(1.0, 0.35 * min(1.0, min(w, h) / 480)
                        + 0.35 * blur_score
                        + 0.30 * (1 - abs(brightness - 0.5) * 1.2)), 3)
    return {
        "width": w, "height": h,
        "brightness": round(brightness, 3), "saturation": round(saturation, 3),
        "lighting_condition": condition,
        "sharpness": blur_score,
        "blurry": blur_score < 0.25,
        "quality_score": quality,
        "dominant_colours": colours,
        "sha256": hashlib.sha256(data).hexdigest(),
        "method": "REAL (Pillow): resolution, brightness, saturation, edge-energy "
                  "sharpness and dominant colours computed from uploaded pixels",
    }


def dominant_colours(img: Image.Image, k: int = 5) -> list[dict]:
    quant = img.quantize(colors=k, method=Image.MEDIANCUT).convert("RGB")
    counts = sorted(quant.getcolors(maxcolors=100000), reverse=True)
    total = sum(c for c, _ in counts)
    out = []
    for count, (r, g, b) in counts[:k]:
        out.append({"hex": f"#{r:02x}{g:02x}{b:02x}", "rgb": [r, g, b],
                    "share": round(count / total, 3), "name": colour_name(r, g, b)})
    return out


def colour_name(r: int, g: int, b: int) -> str:
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if v < 0.15:
        return "black"
    if s < 0.12:
        return "white" if v > 0.85 else "grey"
    names = [(15, "red"), (45, "orange"), (70, "yellow"), (160, "green"),
             (200, "cyan"), (260, "blue"), (320, "purple"), (361, "red")]
    deg = h * 360
    return next(name for limit, name in names if deg < limit)
