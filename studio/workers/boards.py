"""Portable raster artwork for draft storyboards and deterministic titles."""

import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont


@lru_cache(maxsize=64)
def font(size, bold=False):
    suffix = " Bold" if bold else ""
    candidates = [
        f"/System/Library/Fonts/Supplemental/Verdana{suffix}.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans"
        + ("-Bold" if bold else "")
        + ".ttf",
        "C:/Windows/Fonts/" + ("arialbd.ttf" if bold else "arial.ttf"),
        "DejaVuSans" + ("-Bold" if bold else "") + ".ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _wrap(text, face, width):
    lines = []
    for raw in text.splitlines():
        line = ""
        for word in raw.split():
            if line and face.getlength(line + " " + word) > width:
                lines.append(line)
                line = ""
            for letter in word:
                if line and face.getlength(line + letter) > width:
                    lines.append(line)
                    line = ""
                line += letter
            line += " "
        lines.append(line.rstrip())
    return "\n".join(lines)


def titles(size, copy, caption="", logo=None):
    w, h = size
    unit = min(w, h)
    panel = Image.new("RGBA", size)
    pen = ImageDraw.Draw(panel)
    for text, top, strong in ((copy, 0.10, True), (caption, 0.79, False)):
        if not text:
            continue
        available = int(w * 0.78)
        for point in range(max(12, int(unit * (0.068 if strong else 0.043))), 7, -1):
            face = font(point, strong)
            lines = _wrap(text, face, available)
            bounds = pen.multiline_textbbox(
                (0, 0), lines, font=face, spacing=point // 6
            )
            if bounds[3] < h * (0.45 if strong else 0.14):
                break
        else:
            raise ValueError("Screen copy is too long to fit in the title-safe area")
        pad = int(unit * 0.015)
        x, y = (w - available) // 2, int(h * top)
        pen.rounded_rectangle(
            (x - pad, y - pad, x + bounds[2] + pad, y + bounds[3] + pad),
            radius=pad,
            fill=(12, 17, 16, 212),
        )
        pen.multiline_text((x, y), lines, fill="white", font=face, spacing=point // 6)
    if logo:
        with Image.open(logo) as source:
            mark = source.convert("RGBA")
        mark.thumbnail((int(w * 0.15), int(h * 0.09)))
        panel.alpha_composite(
            mark, (round(w * 0.89) - mark.width, round(h * 0.71) - mark.height)
        )
    return panel


def board(project, shot, number, size):
    w, h = size
    portrait = h > w
    t = min(w, h)
    points = [(91, 123, 107), (211, 128, 79), (110, 105, 130), (198, 170, 105)]
    rgb = points[number % len(points)]
    base = Image.new("RGB", (80, 80))
    small = base.load()
    for y in range(80):
        for x in range(80):
            dist = math.hypot((x - 59) / 80, (y - 21) / 105)
            light = 0.64 + 0.60 * max(0, 1 - dist)
            small[x, y] = tuple(min(255, round(i * light + 10)) for i in rgb)
    canvas = base.resize(size, Image.Resampling.BICUBIC)
    pen = ImageDraw.Draw(canvas)
    horizon = int(h * 0.76)
    pen.polygon(
        [(0, horizon), (w, horizon - int(h * 0.09)), (w, h), (0, h)],
        fill=tuple(int(c * 0.68) for c in rgb),
    )
    cx = int(w * (0.52 if portrait else 0.65))
    bottom = int(h * 0.81)
    shadow = Image.new("RGBA", size)
    ImageDraw.Draw(shadow).ellipse(
        (cx - 0.23 * t, bottom - 0.045 * t, cx + 0.44 * t, bottom + 0.032 * t),
        fill=(13, 20, 18, 135),
    )
    canvas = Image.alpha_composite(
        canvas.convert("RGBA"), shadow.filter(ImageFilter.GaussianBlur(0.023 * t))
    )
    pen = ImageDraw.Draw(canvas)
    shape = any(e.get("name") == "Forma bottle" for e in project.get("entities", []))
    if shape:
        bottle_h = int(min(h * 0.53, t * (0.72 if number % 4 == 1 else 0.66)))
        radius = int(bottle_h * 0.175)
        top = bottom - bottle_h
        if number % 4 == 3:
            back = (cx - radius * 1.85, top + radius * 0.6, cx - radius * 0.22, bottom)
            pen.rectangle(back, fill=(202, 174, 129), outline=(152, 133, 103), width=2)
            pen.line(
                (back[0] + radius * 0.24, back[1], back[0] + radius * 0.24, bottom),
                fill=(163, 143, 111),
                width=2,
            )
        mask = Image.new("L", size)
        silhouette = ImageDraw.Draw(mask)
        silhouette.rounded_rectangle(
            (cx - radius, top + 0.14 * bottle_h, cx + radius, bottom),
            radius=radius * 0.36,
            fill=255,
        )
        silhouette.rounded_rectangle(
            (
                cx - radius * 0.57,
                top + 0.07 * bottle_h,
                cx + radius * 0.57,
                top + 0.25 * bottle_h,
            ),
            radius=5,
            fill=255,
        )
        body = Image.new("RGB", (128, 1))
        for x in range(128):
            v = int(
                35
                + 70 * math.exp(-(((x - 48) / 33) ** 2))
                + 21 * math.exp(-(((x - 110) / 11) ** 2))
            )
            body.putpixel((x, 0), (int(v * 0.67), int(v * 0.96), int(v * 0.86)))
        strip = body.resize((2 * radius + 1, bottle_h + 1), Image.Resampling.BICUBIC)
        canvas.paste(
            strip,
            (cx - radius, top),
            mask.crop((cx - radius, top, cx + radius + 1, bottom + 1)),
        )
        pen.rounded_rectangle(
            (cx - radius * 0.60, top, cx + radius * 0.60, top + bottle_h * 0.115),
            radius=radius * 0.14,
            fill=(44, 54, 46),
        )
        for i in range(9):
            x = int(cx - radius * 0.5 + i * radius / 8)
            pen.line(
                (x, top + 2, x, top + bottle_h * 0.095),
                fill=(79, 85, 69),
                width=max(1, int(t * 0.002)),
            )
        pen.text(
            (cx, bottom - bottle_h * 0.33),
            "forma",
            anchor="mm",
            fill=(225, 231, 207),
            font=font(max(10, int(radius * 0.42)), True),
        )
    else:
        pen.ellipse(
            (cx - 0.21 * t, bottom - 0.44 * t, cx + 0.20 * t, bottom - 0.03 * t),
            fill=tuple(int(c * 0.51) for c in rgb),
        )
        pen.polygon(
            [
                (cx - 0.28 * t, bottom),
                (cx + 0.06 * t, bottom - 0.34 * t),
                (cx + 0.23 * t, bottom),
            ],
            fill=tuple(min(255, int(c * 1.18)) for c in rgb),
        )
    label = f"STORYBOARD  /  {number + 1:02d}"
    pen.text(
        (int(w * 0.065), int(h * 0.06)),
        label,
        font=font(max(10, int(t * 0.024)), True),
        fill=(246, 241, 221),
    )
    title = _wrap(
        "" if any((shot.get("overlay") or {}).values()) else shot.get("title", ""),
        font(max(14, int(t * 0.055)), True),
        int(w * 0.70),
    )
    pen.multiline_text(
        (int(w * 0.065), int(h * 0.125)),
        title,
        font=font(max(14, int(t * 0.055)), True),
        fill=(249, 246, 230),
        spacing=3,
    )
    return canvas.convert("RGB")
