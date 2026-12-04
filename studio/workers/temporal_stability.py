"""Measure brief out-and-back changes in presentation order within a continuous shot."""

from bisect import bisect_left
from functools import lru_cache
from itertools import accumulate
from statistics import correlation, median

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


def contrast_drift_events(frames, fps, frame_times=None):
    """Find a brief contrast contraction that either persists to the end or snaps back."""
    times = frame_times or [i / fps for i in range(len(frames))]
    if len(frames) < 5:
        return []

    bounds = []
    for frame in frames:
        counts = list(accumulate(frame.histogram()))
        bounds.append(
            (
                bisect_left(counts, counts[-1] * 0.1),
                bisect_left(counts, counts[-1] * 0.9),
            )
        )

    def same_layout(i, j):
        before, after = _tiles(frames[i]), _tiles(frames[j])
        return (
            min(max(before) - min(before), max(after) - min(after)) >= 16
            and correlation(before, after) >= 0.96
        )

    events = []
    for last in range(4, len(frames)):
        low, high = bounds[last]
        if high - low < 40:
            continue  # A completed fade to a solid color is a conventional transition.
        rebound = last + 1 < len(frames)
        if rebound:
            closing_low, closing_high = bounds[last + 1]
            if low - closing_low < 12 or closing_high - high < 12:
                continue  # Only inspect internal boundaries showing an abrupt recovery.
        boundary_time = times[last + 1] if rebound else times[last]
        earliest = max(3, bisect_left(times, boundary_time - 0.25) + 1)
        for start in range(earliest, last):
            prior = bounds[start - 3 : start]
            pre_low, pre_high = prior[-1]
            width = pre_high - pre_low
            if any(abs(a - pre_low) > 4 or abs(b - pre_high) > 4 for a, b in prior):
                continue  # Measure onset against a stable local range.
            first_low, first_high = bounds[start]
            if (
                low - pre_low < 12
                or pre_high - high < 12
                or high - low > 0.7 * width
                or width - (first_high - first_low) < 10
                or (first_high - first_low) - (high - low) < 10
                or not same_layout(start - 1, last)
            ):
                continue
            description = (
                f"The scene layout persists as shadows rise from {pre_low} to {low} and "
                f"highlights fall from {pre_high} to {high} (10th and 90th luminance percentiles). "
            )
            if rebound:
                if (
                    abs(pre_low - closing_low) > max(5, (low - pre_low) / 4)
                    or abs(pre_high - closing_high) > max(5, (pre_high - high) / 4)
                    or not same_layout(start - 1, last + 1)
                ):
                    continue
                event = {
                    "category": "contrast_rebound",
                    "severity": "major",
                    "detector": "temporal_stability",
                }
                description += f"Frame {last + 1} abruptly restores them to {closing_low} and {closing_high}."
            else:
                event = {"category": "endpoint_contrast_drift", "severity": "minor"}
                description += (
                    "Check whether the ending was meant to dissolve toward a midtone."
                )
            events.append(
                {
                    **event,
                    "start_frame": start,
                    "end_frame": last,
                    "description": description,
                }
            )
            break
    return events
