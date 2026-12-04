"""Measure brief out-and-back changes in presentation order within a continuous shot."""

from functools import lru_cache
from statistics import median

from PIL import Image, ImageChops, ImageStat


_GRID = (8, 6)
_MAX_SECONDS = 0.125
_MAX_FRAMES = 4


def _tiles(image):
    return image.resize(_GRID, Image.Resampling.BOX).tobytes()


def _exposure_change(levels, before, start, end, after):
    entering = [b - a for a, b in zip(levels[before], levels[start])]
    returning = [b - a for a, b in zip(levels[after], levels[end])]
    first, last = median(entering), median(returning)
    strength = min(abs(first), abs(last))
    sign = 1 if first >= 0 else -1
    coherent = sum(min(sign * a, sign * b) >= 5 for a, b in zip(entering, returning))
    outside = abs(median(b - a for a, b in zip(levels[before], levels[after])))
    if strength >= 10 and coherent >= 0.6 * len(entering) and outside <= 0.7 * strength:
        return strength, (
            f"Median tile luminance changes {first:+.0f} levels on entry and "
            f"{-last:+.0f} on exit across most of the image."
        )


def _regional_jump(difference, before, start, end, after, count):
    # A regional jump must reverse at both boundaries, with comparatively
    # little motion inside, outside, or on the two neighboring transitions.
    opening, closing = difference(before, start), difference(end, after)
    exterior, interior = difference(before, after), difference(start, end)
    previous = difference(max(0, before - 1), before)
    following = difference(after, min(after + 1, count - 1))
    best_change, best_tile = 0, 0
    for tile, (a, b) in enumerate(zip(opening, closing)):
        jump = min(a, b)
        if (
            jump >= 18
            and jump > best_change
            and max(exterior[tile], interior[tile]) < 0.4 * jump
            and max(previous[tile], following[tile]) < 0.6 * jump
        ):
            best_change, best_tile = jump, tile
    if best_change:
        row, column = divmod(best_tile, _GRID[0])
        return best_change, (
            f"Regional detail jumps out and back between flanking frames {before} and {after}. "
            f"Tile (column {column + 1}/8, row {row + 1}/6) changes at least {best_change} "
            "luminance levels at both boundaries after exposure compensation."
        )


def temporal_findings(frames, fps, frame_times=None):
    """Return inclusive intervals. Input thumbnails contain full-frame grayscale pixels."""
    levels = [_tiles(image) for image in frames]
    means = [ImageStat.Stat(image).mean[0] for image in frames]
    times = frame_times or [i / fps for i in range(len(frames))]

    @lru_cache(maxsize=64)
    def difference(left, right):
        """Per-tile mean absolute difference after compensating for overall brightness."""
        shift = round(median(b - a for a, b in zip(levels[left], levels[right])))
        base = frames[left].point(lambda p: p + shift) if shift else frames[left]
        return _tiles(ImageChops.difference(base, frames[right]))

    events = []
    for start in range(1, len(frames) - 1):
        before = start - 1
        # Preserve the original single-frame high-contrast flash test at any cadence.
        a, b, c = means[before : start + 2]
        pulse = min(abs(b - a), abs(b - c))
        if abs(a - c) < 12 and pulse >= 35:
            detail = f"Mean luminance changes {a:.0f} → {b:.0f} → {c:.0f} in adjacent frames."
            events.append(("luminance_flash", pulse, start, start, detail))

        for after in range(start + 1, min(len(frames), start + _MAX_FRAMES + 1)):
            if times[after] - times[start] > _MAX_SECONDS + 1e-8:
                break
            end = after - 1
            exposure = _exposure_change(levels, before, start, end, after)
            if exposure:
                strength, detail = exposure
                events.append(("luminance_flash", strength, start, end, detail))
                continue
            jump = _regional_jump(difference, before, start, end, after, len(frames))
            if jump:
                strength, detail = jump
                events.append(("temporal_jump", strength, start, end, detail))

    # Dedupe overlapping windows, preferring the clearest return. A broad exposure
    # pulse can also change regional detail (especially where it clips highlights).
    # Do not attribute a second geometry defect to the same evidence.
    used = set()
    findings = []
    for category, _, start, end, detail in sorted(events, key=lambda e: (e[0], -e[1])):
        indices = range(start, end + 1)
        if used.isdisjoint(indices):
            used.update(indices)
            findings.append(
                {
                    "category": category,
                    "detector": "temporal_stability",
                    "severity": "major",
                    "start_frame": start,
                    "end_frame": end,
                    "description": detail,
                }
            )
    return sorted(findings, key=lambda f: f["start_frame"])
