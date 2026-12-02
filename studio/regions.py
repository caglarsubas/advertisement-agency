from PIL import Image, ImageOps


def composite_region(candidate, reference, region):
    """Preserve all original pixels outside a normalized image-edit selection."""
    with Image.open(reference) as src, Image.open(candidate) as generated:
        original = ImageOps.exif_transpose(src).convert("RGBA")
        edited = generated.convert("RGBA").resize(
            original.size, Image.Resampling.LANCZOS
        )
    width, height = original.size
    left, top, right, bottom = region
    box = (
        min(width - 1, int(left * width)),
        min(height - 1, int(top * height)),
        max(1, round(right * width)),
        max(1, round(bottom * height)),
    )
    box = (box[0], box[1], max(box[0] + 1, box[2]), max(box[1] + 1, box[3]))
    original.paste(edited.crop(box), box)
    original.save(candidate, "PNG")
