"""Inspect compact foreground regions whose interiors abruptly take on the local background."""

from __future__ import annotations

import base64
import hashlib
from io import BytesIO
from statistics import median
from typing import Literal

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat
from pydantic import BaseModel, ConfigDict, Field

from ..providers import connectors

REVISION = "local-silhouette-visibility-v1"


class Appearance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    before: str = Field(min_length=8, max_length=220)
    after: str = Field(min_length=8, max_length=220)
    same_outline_visible: bool
    intervening_surface_or_cut: Literal["visible", "absent", "unclear"]
    event: Literal["interior_becomes_background", "ordinary_change", "unresolved"]


def _compact_blobs(image):
    """Find connected patches with strong local color contrast on a thumbnail."""
    channels = ImageChops.difference(
        image, image.filter(ImageFilter.GaussianBlur(6))
    ).split()
    difference = ImageChops.lighter(
        channels[0], ImageChops.lighter(channels[1], channels[2])
    )
    mask = bytearray(difference.point(lambda v: 255 if v >= 21 else 0).tobytes())
    width, height = image.size
    for i, occupied in enumerate(mask):
        if not occupied:
            continue
        stack = [i]
        mask[i] = 0
        count = 0
        left, top, right, bottom = width, height, 0, 0
        while stack:
            j = stack.pop()
            y, x = divmod(j, width)
            count += 1
            left, top, right, bottom = (
                min(left, x),
                min(top, y),
                max(right, x),
                max(bottom, y),
            )
            for k in (
                j - 1 if x else -1,
                j + 1 if x + 1 < width else -1,
                j - width,
                j + width,
            ):
                if 0 <= k < len(mask) and mask[k]:
                    mask[k] = 0
                    stack.append(k)
        w, h = right + 1 - left, bottom + 1 - top
        # A boundary exit, a long edge, or a thin line cannot establish an opaque interior.
        if (
            5 <= min(w, h) <= max(w, h) <= min(width, height) // 3
            and max(w, h) <= 2.5 * min(w, h)
            and count >= 0.55 * w * h
            and left >= 3
            and top >= 3
            and right + 3 < width
            and bottom + 3 < height
        ):
            yield left, top, right + 1, bottom + 1


def _distance(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def _appearance(image, box):
    left, top, right, bottom = box
    w, h = right - left, bottom - top
    # Estimate the surround separately on each side to tolerate a textured background.
    patches = (
        (left - 3, top, left, bottom),
        (right, top, right + 3, bottom),
        (left, top - 3, right, top),
        (left, bottom, right, bottom + 3),
    )
    sides = [ImageStat.Stat(image.crop(patch)).median for patch in patches]
    bg = [median(c) for c in zip(*sides)]
    inner = left + w // 3, top + h // 3, right - w // 3, bottom - h // 3
    center = ImageStat.Stat(image.crop(inner)).median
    # Sample the corners of the bounding box interior for surviving pieces of silhouette.
    px = image.load()
    edges = [
        _distance(px[left + round((w - 1) * x), top + round((h - 1) * y)], bg)
        for x, y in (
            (0.25, 0.15),
            (0.75, 0.15),
            (0.25, 0.85),
            (0.75, 0.85),
            (0.15, 0.35),
            (0.85, 0.35),
            (0.15, 0.65),
            (0.85, 0.65),
        )
    ]
    return _distance(center, bg), sorted(edges, reverse=True)[1], sides


def _intact_translation(before, after, box):
    """Veto a change if sliding the original raster patch recovers the object's appearance."""
    left, top, right, bottom = box
    w, h = right - left, bottom - top
    patch = before.crop(box)

    def error(x, y):
        changed = ImageChops.difference(
            patch, after.crop((left + x, top + y, right + x, bottom + y))
        )
        return sum(ImageStat.Stat(changed).mean) / 3

    aligned = error(0, 0)
    for dx in range(-w, w + 1, max(1, w // 8)):
        for dy in range(-h, h + 1, max(1, h // 8)):
            if (abs(dx) >= w * 0.25 or abs(dy) >= h * 0.25) and error(dx, dy) <= min(
                16, 0.67 * aligned
            ):
                return True
    return False


def _changes(frames, times):
    small = []
    for path in frames:
        with Image.open(path) as im:
            picture = im.convert("RGB")
            picture.thumbnail((192, 192), Image.Resampling.BOX)
            small.append(picture)
    proposals = []
    for i in range(1, len(small) - 2):
        if times[i + 2] - times[i - 1] > 0.4:
            continue
        for box in _compact_blobs(small[i]):
            initial, _, sides = _appearance(small[i], box)
            if initial < 34:
                continue
            following, edge, ends = _appearance(small[i + 1], box)
            if following > min(initial * 0.48, 24) or edge < 16:
                continue
            surround_drift = median(_distance(a, b) for a, b in zip(sides, ends))
            if surround_drift > 12:
                continue
            prior, _, _ = _appearance(small[i - 1], box)
            later, later_edge, _ = _appearance(small[i + 2], box)
            if (
                prior < initial * 0.68
                or later > min(initial * 0.58, 28)
                or later_edge < 13
            ):
                continue
            if _intact_translation(small[i], small[i + 1], box):
                continue
            width, height = small[i].size
            norm = [
                round(k / extent, 6)
                for k, extent in zip(box, (width, height, width, height))
            ]
            proposals.append(
                dict(
                    frames=[i - 1, i, i + 1, i + 2],
                    box=norm,
                    before_contrast=initial,
                    after_contrast=following,
                    remaining_edge=edge,
                    surround_drift=surround_drift,
                )
            )
    # Verify the strongest independent events, without repeatedly diagnosing the same change.
    selected = []
    for prop in sorted(
        proposals,
        key=lambda p: p["before_contrast"] - p["after_contrast"],
        reverse=True,
    ):
        if all(abs(prop["frames"][1] - q["frames"][1]) > 3 for q in selected):
            selected.append(prop)
            if len(selected) == 2:
                break
    return sorted(selected, key=lambda p: p["frames"][1])


def _region_sheet(frames, proposal):
    """Keep a full shot for identity and a fixed, expanded source crop for each exposure."""
    sheet = Image.new("RGB", (4 * 250, 352), "#171717")
    draw = ImageDraw.Draw(sheet)
    for col, n in enumerate(proposal["frames"]):
        with Image.open(frames[n]) as src:
            image = src.convert("RGB")
        w, h = image.size
        left, top, right, bottom = [
            round(k * s) for k, s in zip(proposal["box"], (w, h, w, h))
        ]
        cx, cy = (left + right) // 2, (top + bottom) // 2
        radius = max(12, round(1.75 * max(right - left, bottom - top)))
        crop = image.crop(
            (
                max(0, cx - radius),
                max(0, cy - radius),
                min(w, cx + radius),
                min(h, cy + radius),
            )
        )
        draw_image = image.copy()
        ImageDraw.Draw(draw_image).rectangle(
            (left, top, right, bottom), outline="#00ff7a", width=max(1, w // 300)
        )
        for y, panel, size in [(0, draw_image, (248, 140)), (143, crop, (248, 180))]:
            fitted = ImageOps.contain(panel, size, Image.Resampling.LANCZOS)
            sheet.paste(fitted, (col * 250 + (250 - fitted.width) // 2, y))
        draw.text((col * 250 + 5, 326), f"F{n}", fill="white")
    out = BytesIO()
    sheet.save(out, "JPEG", quality=94)
    return out.getvalue()


def assess_visibility(frames, frame_times, model):
    candidates = _changes(frames, frame_times)
    findings = []
    for candidate in candidates:
        data = _region_sheet(frames, candidate)
        candidate["sheet_sha256"] = hashlib.sha256(data).hexdigest()
        raw = connectors._request(
            connectors.ROUTES["ollama"],
            "",
            "/api/chat",
            {
                "model": model,
                "stream": False,
                "format": Appearance.model_json_schema(),
                "messages": [
                    {
                        "role": "user",
                        "content": "Inspect the same green-boxed position in each of four successive original video frames. "
                        "Below each frame is an enlargement without markings. Describe the object initially at the "
                        "center, then what occupies its interior and outline. Consider an ordinary moving object, "
                        "occluder, turning textured surface, changing highlights, shadow, or camera motion first. "
                        "Use interior_becomes_background only when part of the SAME outlined object visibly remains "
                        "while its formerly filled body independently takes on the surround, with no intervening "
                        "surface. If identification is difficult answer unresolved. Keep descriptions short and visual.",
                        "images": [base64.b64encode(data).decode("ascii")],
                    }
                ],
                "options": {"temperature": 0, "seed": 42, "num_predict": 240},
            },
        )
        if raw.get("done_reason") == "length":
            raise ValueError("Incomplete local appearance verification.")
        observation = Appearance.model_validate_json(raw["message"]["content"])
        candidate["observation"] = observation.model_dump()
        if (
            observation.same_outline_visible
            and observation.intervening_surface_or_cut == "absent"
            and observation.event == "interior_becomes_background"
        ):
            _, before, after, corroborating = candidate["frames"]
            findings.append(
                dict(
                    category="object_continuity",
                    severity="major",
                    start_frame=after,
                    end_frame=after,
                    evidence_frames=[before, after, corroborating],
                    origin="local_visibility_review",
                    box=candidate["box"],
                    description=f"F{before}: {observation.before} F{after}: {observation.after} "
                    f"The previously filled foreground interior takes on its surrounding background.",
                )
            )
    return dict(revision=REVISION, candidates=candidates, findings=findings)
