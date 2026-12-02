"""Resolve shot direction and image references from an approved production snapshot."""

from .domain import picture_for


def generation_inputs(
    doc,
    shot,
    kind,
    language,
    aspect,
    override="",
    reference=None,
    series_context="",
    *,
    end_reference=None,
):
    if kind == "voice":
        return {
            "prompt": override.strip() or shot["voiceover"].get(language, ""),
            "references": [reference] if reference else [],
        }
    assets = {a["id"]: a for a in doc["assets"]}
    selected = [e for e in doc["entities"] if e["id"] in shot.get("entity_ids", [])]
    references = []

    def include(aid):
        if (
            aid
            and aid not in references
            and assets.get(aid, {}).get("media_type", "").startswith("image/")
        ):
            references.append(aid)

    include(reference)
    if not reference:
        include((shot.get("aspect_assets") or {}).get(aspect))
        include(shot.get("keyframe_id"))
        include(picture_for(shot, aspect))
        for entity in selected:
            for aid in entity.get("asset_ids", []):
                include(aid)
    # Video uses one opening frame. Additional entity images belong to the image contact sheet.
    if kind == "video":
        references = references[:1]
    lines = [
        "Shot: " + shot["title"],
        "Action: " + (override.strip() or shot["description"]),
    ]
    if end_reference:
        if kind != "video" or not assets.get(end_reference, {}).get(
            "media_type", ""
        ).startswith("image/"):
            raise ValueError("Choose a project image for the video end frame.")
        if not references:
            raise ValueError("Choose a starting image for end-frame guidance.")
        references.append(end_reference)
        lines.append(
            "Perform the action continuously from the starting image to the ending image."
        )
    if doc.get("brief"):
        lines.append("Creative brief: " + doc["brief"][:1400])
    for e in selected:
        lines.append(f"{e['kind']} {e['name']}: {e['description'][:900]}")
        if e.get("locked_attributes"):
            lines.append("Preserve: " + ", ".join(e["locked_attributes"])[:600])
    if notes := doc.get("production", {}).get("continuity"):
        lines.append("Continuity: " + notes[:900])
    if series_context:
        lines.append("Series references: " + series_context[:1200])
    if framing := shot.get("composition", {}).get(aspect):
        lines.append("Framing: " + framing)
    lines.append("Leave advertising copy and graphic overlays to editorial finishing.")
    return {"prompt": "\n".join(lines)[:12000], "references": references[:6]}


def contact_sheet(paths):
    """Make a single image-worker reference from explicitly linked production references."""
    from PIL import Image, ImageOps

    count = len(paths)
    cols = 2 if count <= 4 else 3
    side = 384
    board = Image.new(
        "RGB", (cols * side, ((count + cols - 1) // cols) * side), "#eeeae4"
    )
    for i, path in enumerate(paths):
        with Image.open(path) as image:
            thumb = ImageOps.exif_transpose(image).convert("RGB")
            thumb.thumbnail((side - 12, side - 12), Image.Resampling.LANCZOS)
            x = (i % cols) * side + (side - thumb.width) // 2
            y = (i // cols) * side + (side - thumb.height) // 2
            board.paste(thumb, (x, y))
    return board
