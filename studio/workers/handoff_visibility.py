"""Describe the visible framing independently when the handoff tracker finds no participants."""

import base64
import hashlib
import subprocess
from io import BytesIO

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from ..providers import connectors
from .frame_review import _vision_model


class View(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    composition: Literal[
        "two_or_more_people",
        "one_person",
        "isolated_body_part_or_object",
        "empty_setting",
        "unreadable",
    ]
    working_hands: Literal["two_or_more", "one_visible", "none_visible", "unresolved"]
    description: str = Field(min_length=12, max_length=350)


def sample_composition(path, frame_count):
    """Produce a record for each third. Missing detections alone never establish framing."""
    model, weights = _vision_model()
    windows = []
    for i in range(3):
        lo, hi = (
            i * frame_count // 3,
            max(i * frame_count // 3, (i + 1) * frame_count // 3 - 1),
        )
        indices = sorted({lo, (lo + hi) // 2, hi})
        width, height = 384, 216
        expr = "+".join(f"eq(n,{n})" for n in indices)
        raw = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(path),
                "-an",
                "-vf",
                f"select='{expr}',scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
                "-fps_mode",
                "passthrough",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ]
        )
        stride = width * height * 3
        if len(raw) != len(indices) * stride:
            raise ValueError(
                "Composition evidence sampling did not return the requested frames."
            )
        sheet = Image.new("RGB", (width * len(indices), height + 20), "#151515")
        draw = ImageDraw.Draw(sheet)
        for j, n in enumerate(indices):
            picture = Image.frombytes(
                "RGB", (width, height), raw[j * stride : (j + 1) * stride]
            )
            sheet.paste(picture, (j * width, 0))
            draw.text((j * width + 5, height + 2), f"F{n}", fill="white")
        encoded = BytesIO()
        sheet.save(encoded, "JPEG", quality=92)
        b = encoded.getvalue()
        prompt = (
            "Describe the actual camera framing in these three chronological stills. "
            "In one short sentence name which heads, bodies, hands or objects are visibly in the frame. "
            "Only choose two_or_more_people when two distinct people are visible, or one_person when a recognizable person is visible. "
            "Use isolated_body_part_or_object for a readable close view limited to objects or a body part, "
            "empty_setting for recognizable scenery without people, unreadable when the image cannot be interpreted. "
            "If the panels differ use the largest number of actual visible people and working hands seen at any moment. Independently count visible task-engaged hands, even if wrists, faces or bodies are out of frame. When a pair of working hands is plausibly occluded choose unresolved; report one_visible only for clear views showing one acting hand. Do not infer people or hands outside the frame."
        )
        response = connectors._request(
            connectors.ROUTES["ollama"],
            "",
            "/api/chat",
            {
                "model": model,
                "stream": False,
                "format": View.model_json_schema(),
                "messages": [
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [base64.b64encode(b).decode("ascii")],
                    }
                ],
                "options": {"temperature": 0, "seed": 42, "num_predict": 220},
            },
        )
        view = View.model_validate_json(response["message"]["content"])
        windows.append(
            dict(
                frames=indices,
                pixel_sheet_sha256=hashlib.sha256(b).hexdigest(),
                **view.model_dump(),
            )
        )
    return {
        "revision": "handoff-framing-v2",
        "model": model,
        "model_digest": weights,
        "windows": windows,
    }
