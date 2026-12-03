"""Versioned production document. Durations on the timeline are in seconds."""

from datetime import date
from math import isclose
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORMATS = {
    "ad": (10, 60),
    "short": (60, 300),
    "series": (600, 2700),
    "film": (2700, 7200),
}
LANG = Literal["tr", "en"]
KIND = Literal["ad", "short", "series", "film"]
ASPECT = Literal["16:9", "9:16"]


def identifier():
    return uuid4().hex


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class NewProject(Model):
    title: str = Field(min_length=1, max_length=180, pattern=r"\S")
    format: KIND = "ad"
    duration: int = 20
    languages: list[LANG] = Field(
        default_factory=lambda: ["tr", "en"], min_length=1, max_length=2
    )
    template: Literal["product", "cafe", "blank"] | None = None

    @model_validator(mode="after")
    def validate_format(self):
        low, high = FORMATS[self.format]
        if not low <= self.duration <= high:
            raise ValueError(
                f"{self.format} runtime must be between {low} and {high} seconds"
            )
        if len(set(self.languages)) != len(self.languages):
            raise ValueError("Choose each language once")
        if self.template == "cafe" and self.format != "ad":
            raise ValueError("The neighborhood café template requires the ad format")
        return self


class Entity(Model):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=300)
    kind: str = Field(max_length=80)
    description: str = Field(default="", max_length=30000)
    asset_ids: list[str] = Field(default_factory=list)
    locked_attributes: list[str] = Field(default_factory=list)


class Shot(Model):
    source_start: float = Field(default=0, ge=0, le=7200)
    camera_move: Literal["static", "push-in", "pull-back"] = "static"
    id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=30000)
    duration: float = Field(gt=0, le=7200)
    voiceover: dict[LANG, str] = Field(default_factory=dict)
    asset_id: str | None = None
    aspect_assets: dict[ASPECT, str] = Field(default_factory=dict)
    voice_asset_id: dict[LANG, str] | str | None = None
    composition: dict[ASPECT, str] = Field(default_factory=dict)
    overlay: dict[LANG, str] = Field(default_factory=dict)
    approved: bool = False
    entity_ids: list[str] = Field(default_factory=list)
    keyframe_id: str | None = None


class Clip(Model):
    asset_id: str
    start: float = Field(default=0, ge=0)
    duration: float | None = Field(default=None, gt=0)
    gain: float = Field(default=1, ge=0, le=8)
    language: LANG | None = None


class Track(Model):
    kind: Literal["music", "effects", "voice"]
    clips: list[Clip]


class Timeline(Model):
    tracks: list[Track] = Field(default_factory=list)


class Unit(Model):
    id: str
    title: str
    kind: Literal["episode", "sequence", "act", "reel"]
    description: str = ""
    shot_ids: list[str] = Field(default_factory=list)
    assignee: str = Field(default="", max_length=160)
    notes: str = Field(default="", max_length=12000)
    locked: bool = False


class Production(Model):
    series_bible: str = ""
    continuity: str = ""
    units: list[Unit] = Field(default_factory=list)


class AdReview(Model):
    realistic_digital_character: bool = False
    replica_endorsement: bool = False
    disclosure: dict[LANG, str] = Field(default_factory=dict)


class Document(NewProject):
    id: str
    version: int
    brief: str = Field(max_length=100000)
    script: str = Field(max_length=2000000)
    entities: list[Entity]
    shots: list[Shot]
    timeline: Timeline
    production: Production
    budget_usd: float = Field(ge=0, le=1000000)
    assets: list[dict]
    approvals: list[dict]
    ad_review: AdReview = Field(default_factory=AdReview)
    delivery_spec: str = ""
    rights_notes: str = ""
    delivery: dict[ASPECT, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_references(self):
        from .conformance import validate_delivery

        validate_delivery(self.delivery)
        assets = {a["id"]: a for a in self.assets}
        shots = {s.id for s in self.shots}
        entities = {e.id for e in self.entities}
        for rows in (self.entities, self.shots, self.production.units):
            if len(rows) != len({r.id for r in rows}):
                raise ValueError("Duplicate identifier within production")

        def check_asset(ref, types=None):
            if ref is not None and (
                ref not in assets
                or (types and assets[ref]["media_type"].split("/")[0] not in types)
            ):
                raise ValueError(f"Unknown or incompatible asset {ref}")

        for s in self.shots:
            pictures = set(s.aspect_assets.values())
            if s.asset_id is not None:
                pictures.add(s.asset_id)
            for ref in pictures:
                check_asset(ref, {"image", "video"})
            if s.source_start:
                effective = {
                    s.aspect_assets.get(frame, s.asset_id) for frame in ("16:9", "9:16")
                }
                videos = [
                    assets[ref]
                    for ref in effective
                    if ref and assets[ref]["media_type"].startswith("video/")
                ]
                if not videos or any(
                    v.get("duration_seconds") is not None
                    and s.source_start >= v["duration_seconds"]
                    for v in videos
                ):
                    raise ValueError(
                        "A source trim must start inside each selected video; still plates ignore the trim"
                    )
            check_asset(s.keyframe_id, {"image"})
            for voice in (
                [s.voice_asset_id]
                if isinstance(s.voice_asset_id, str)
                else (s.voice_asset_id or {}).values()
            ):
                check_asset(voice, {"audio"})
            if set(s.entity_ids) - entities:
                raise ValueError("A shot refers to a missing entity")
        for entity in self.entities:
            for ref in entity.asset_ids:
                check_asset(ref)
        for unit in self.production.units:
            if set(unit.shot_ids) - shots:
                raise ValueError("A production unit refers to a missing shot")
        for track in self.timeline.tracks:
            for clip in track.clips:
                check_asset(clip.asset_id, {"audio"})
                if clip.start >= self.duration or (
                    clip.duration and clip.start + clip.duration > self.duration + 0.001
                ):
                    raise ValueError("Audio clip falls outside project runtime")
        return self


def _cafe_template(spec: NewProject):
    scripts = {
        "en": (
            "EXT. ISTANBUL SIDE STREET — MORNING\n"
            "A woman in an olive jacket walks up the wet pavement toward a café.\n\n"
            "INT. NEIGHBORHOOD CAFÉ — CONTINUOUS\n"
            "The barista wipes the oak counter. Espresso streams into an ivory cup. "
            "The barista lifts the saucer and offers it across the counter. "
            "At the window the customer raises the cup, sips and lowers it."
        ),
        "tr": (
            "DIŞ. İSTANBUL'DA BİR ARA SOKAK — SABAH\n"
            "Zeytin yeşili ceketli bir kadın ıslak kaldırımda yürüyerek bir kafeye yaklaşır.\n\n"
            "İÇ. MAHALLE KAFESİ — DEVAM\n"
            "Barista meşe tezgâhı siler. Fildişi renkli fincana espresso akar. "
            "Barista fincanı tabağıyla kaldırıp tezgâhın karşısındaki müşteriye uzatır. "
            "Müşteri pencere kenarında fincanı kaldırır, bir yudum alır ve indirir."
        ),
    }
    entities = [
        Entity(
            id="customer",
            kind="character",
            name="The regular",
            description="An adult woman in an olive jacket stops for coffee on her morning walk. "
            "She keeps the jacket on at the window. Catch her gaze settling on the cup.",
        ),
        Entity(
            id="barista",
            kind="character",
            name="The opening barista",
            description="An adult in a rust shirt and dark apron, opening the café. "
            "Their hands move easily between cloth, machine and saucer.",
        ),
        Entity(
            id="cafe",
            kind="location",
            name="The neighborhood café",
            description="A street-level café on a damp Istanbul side street. Its window faces the pavement. "
            "Pale blue tile, a chrome espresso machine and an oak counter catch the morning light.",
        ),
        Entity(
            id="cup",
            kind="prop",
            name="Ivory espresso cup and saucer",
            description="Plain ivory ceramic, one curved handle, matching saucer. "
            "Carry the same cup from extraction to the customer's first sip.",
        ),
        Entity(
            id="ambience",
            kind="sound",
            name="Morning at the café",
            description="Record wet footfalls and distant street traffic outside, then a quieter room tone "
            "with indistinct voices inside. Add cloth on wood, pump, liquid and ceramic at the visible "
            "contact points. Leave music, dialogue and voiceover out of the mix.",
        ),
    ]
    # Relative lengths keep the same five observable actions at each supported ad runtime.
    beats = [
        (
            "arrival",
            "Approach the café",
            20,
            ["customer", "cafe"],
            "Follow the customer taking two strides along wet paving toward the café window. "
            "Match the soft footsteps to her heel strikes. Let street traffic recede as we cut inside.",
            "Leave room in front of her as she walks toward the window.",
            "Keep her feet and the café window in the frame along her path.",
        ),
        (
            "counter",
            "Clear the counter",
            15,
            ["barista", "cafe"],
            "The barista presses a folded cloth to the damp counter and draws it across once, "
            "leaving a dry strip. Hear the cloth brush the wood above the room tone.",
            "Frame the barista's torso and the full path of the hand.",
            "Keep the working hand and the wiped strip below the barista's face.",
        ),
        (
            "extraction",
            "Pull the espresso",
            25,
            ["barista", "cafe", "cup"],
            "The empty cup waits under the spout. The pump starts, a thin stream reaches the bottom, "
            "and crema rises. Bring the liquid sound forward with the first drops.",
            "Show the chrome spout, the stream and the cup together.",
            "Stack spout, stream and cup vertically, with the rim in focus.",
        ),
        (
            "service",
            "Offer the cup",
            20,
            ["barista", "customer", "cafe", "cup"],
            "The barista lifts the filled cup by its saucer and extends it across the counter. "
            "The customer reaches for it. Keep a faint ceramic tick on the lift.",
            "Include both people's hands on opposite sides of the counter.",
            "Frame the saucer's path between the two hands.",
        ),
        (
            "sip",
            "First sip",
            20,
            ["customer", "cafe", "cup"],
            "At the window, the customer raises the cup by its handle. The rim meets her lips. "
            "She takes one sip, lowers it and looks out. Let the café room tone carry the ending.",
            "Frame her profile against the window with the cup in view.",
            "Leave space below her chin for both the rising and lowering cup.",
        ),
    ]
    shots = [
        Shot(
            id=shot_id,
            title=title,
            description=direction,
            duration=spec.duration * weight / 100,
            entity_ids=[*subjects, "ambience"],
            composition={"16:9": wide, "9:16": portrait},
        )
        for shot_id, title, weight, subjects, direction, wide, portrait in beats
    ]
    return dict(
        brief="Invite people who live nearby to stop for a morning espresso. Follow one regular "
        "from the wet street to her first sip. Tell the story through the barista's work, "
        "the customer's gestures and the changing sounds of the space.",
        script="\n\n".join(scripts[lang] for lang in spec.languages),
        entities=entities,
        shots=shots,
        production=Production(
            continuity="Keep the olive jacket on the customer, the rust shirt and "
            "dark apron on the barista, and the window light on the same side. The cup starts empty "
            "under the spout, is full at service, then goes to the window. On longer cuts, follow the "
            "approach, allow the extraction to develop and hold the customer's look after the sip."
        ),
    )


def project_document(spec: NewProject):
    doc = dict(
        **spec.model_dump(),
        id=identifier(),
        version=1,
        brief="",
        script="",
        entities=[],
        shots=[],
        assets=[],
        approvals=[],
        budget_usd=0,
        production={},
        timeline={},
        delivery={},
    )
    if spec.template == "product":
        doc["brief"] = (
            "Introduce a fictional studio-designed reusable bottle. Show its silhouette, finish and packaging. End on the product name. Make no performance claims."
        )
        doc["script"] = (
            "INT. STUDIO — DAY\nThe bottle enters a pool of light. A close detail reveals the finish. The final frame holds on the pack and name."
        )
        doc["entities"] = [
            dict(
                id="product",
                name="Forma bottle",
                kind="product",
                description="Matte finish, cylindrical body, clear label. Use approved product art for the final cut.",
            )
        ]
        beats = [
            (
                "Reveal",
                "Wide product silhouette in morning light.",
                "Meet Forma.",
                "Forma ile tanışın.",
            ),
            (
                "Detail",
                "A close view follows the curve of the cap.",
                "A closer look.",
                "Biraz daha yakından.",
            ),
            (
                "In use",
                "A hand sets the bottle on a desk.",
                "For your everyday rhythm.",
                "Günlük ritminize eşlik eder.",
            ),
            (
                "Pack shot",
                "Hold on the original package and the Forma name.",
                "Forma.",
                "Forma.",
            ),
        ]
        for i, (title, desc, en, tr) in enumerate(beats):
            doc["shots"].append(
                dict(
                    id=identifier(),
                    title=title,
                    description=desc,
                    duration=spec.duration / 4,
                    voiceover={"en": en, "tr": tr},
                    entity_ids=["product"],
                    overlay={"en": "Forma", "tr": "Forma"} if i == 3 else {},
                )
            )
    elif spec.template == "cafe":
        doc.update(_cafe_template(spec))
    return Document.model_validate(doc).model_dump()


def picture_for(shot, aspect=None):
    """Resolve a channel-specific picture, with the original shared visual as fallback."""
    return (shot.get("aspect_assets") or {}).get(aspect) or shot.get("asset_id")


def still_camera(shot, selected_still, frames):
    """Describe the move on the selected frame, including the preference for other visual takes."""
    move = shot.get("camera_move", "static")
    zooms = {"static": [1.0, 1.0], "push-in": [1.0, 1.06], "pull-back": [1.06, 1.0]}
    if move not in zooms:
        raise ValueError("Unknown still camera move")
    applied = move if selected_still and frames > 1 else "static"
    return {
        "camera_move": move,
        "applied_camera_move": applied,
        "camera_zoom": zooms[applied],
    }


def asset_refs(doc, aspect=None):
    refs = set()
    for s in doc["shots"]:
        refs.update(filter(None, [picture_for(s, aspect), s.get("keyframe_id")]))
        if aspect is None:
            refs.update((s.get("aspect_assets") or {}).values())
        voices = s.get("voice_asset_id") or {}
        refs.update([voices] if isinstance(voices, str) else voices.values())
    for e in doc["entities"]:
        refs.update(e["asset_ids"])
    for t in doc["timeline"]["tracks"]:
        refs.update(c["asset_id"] for c in t["clips"])
    return asset_lineage(doc["assets"], refs)


def asset_lineage(assets, selected_ids):
    """Include original media used to generate or edit the selected assets."""
    refs = set(selected_ids)
    by_id = {a["id"]: a for a in assets}
    pending = list(refs)
    while pending:
        asset = by_id.get(pending.pop(), {})
        for dep in (asset.get("provenance") or {}).get("inputs", []):
            if dep not in refs:
                refs.add(dep)
                pending.append(dep)
    return refs


def permission_present(value):
    text = str(value or "").strip().casefold()
    prefix = text.rstrip(".").split(" ", 1)[0].strip(":,-")
    return bool(text) and prefix not in {
        "unknown",
        "pending",
        "unreviewed",
        "expired",
        "revoked",
        "withdrawn",
        "prohibited",
        "denied",
        "no",
        "none",
        "unlicensed",
        "reddedildi",
    }


def valid_rights(asset):
    return permission_present(asset.get("rights")) and (
        not asset.get("expiry") or asset["expiry"] >= date.today().isoformat()
    )


def check_voice_consent(doc, aid):
    asset = next((a for a in doc["assets"] if a["id"] == aid), {})
    if not valid_rights(asset) or not permission_present(asset.get("consent")):
        raise ValueError(
            "Current performer consent and usage rights are required for voice conditioning"
        )


def cleared_snapshot(doc, current, aspect=None):
    """Picture lock can be historical; rights and consent must still match its approval."""
    active = asset_refs(doc, aspect)
    fresh = {a["id"]: a for a in current["assets"]}
    keys = ("rights", "owner", "territory", "consent", "expiry", "rights_version")
    for a in doc["assets"]:
        if a["id"] not in active:
            continue
        newer = fresh.get(a["id"])
        if not newer or any(a.get(k) != newer.get(k) for k in keys):
            raise ValueError(
                "Rights changed after this edit was approved. Reopen the cut and renew final clearance."
            )
    return dict(doc, assets=[fresh[a["id"]] for a in doc["assets"] if a["id"] in fresh])


def quality(doc, language=None, aspect=None):
    shots = doc["shots"]
    active = asset_refs(doc, aspect)
    selected = [a for a in doc["assets"] if a["id"] in active]
    bad = [a["name"] for a in selected if not valid_rights(a)]
    for a in selected:
        if a.get("kind") == "voice" and a.get("source") == "local-generation":
            for ref in (a.get("provenance") or {}).get("inputs", []):
                try:
                    check_voice_consent(doc, ref)
                except ValueError:
                    bad.append(a["name"] + " (performer consent)")
    frames = (aspect,) if aspect else ("16:9", "9:16")
    ready_frames = {
        f for f in frames if shots and all(picture_for(s, f) for s in shots)
    }
    stages = {a["stage"] for a in doc["approvals"] if a["stage"] != "final"}
    signed = {a.get("aspect") for a in doc["approvals"] if a["stage"] == "final"}
    if None in signed or set(frames) <= signed:
        stages.add("final")
    complete_picture = ready_frames == set(frames)
    checks = [
        (
            "brief",
            "Creative brief",
            bool(doc["brief"].strip()),
            "Describe the product, audience or story.",
        ),
        ("script", "Screenplay", bool(doc["script"].strip()), "Add a screenplay."),
        (
            "duration",
            "Timeline duration",
            bool(shots)
            and isclose(
                sum(s["duration"] for s in shots), doc["duration"], abs_tol=0.02
            ),
            "Shot lengths must total the project runtime.",
        ),
        (
            "boards",
            "Shot approvals",
            bool(shots) and all(s["approved"] for s in shots),
            "Approve the selected shots.",
        ),
        (
            "visuals",
            "Selected visuals",
            complete_picture,
            "Select a visual for each shot.",
        ),
        (
            "rights",
            "Referenced asset rights",
            not bad,
            ", ".join(bad) or "Selected assets carry use declarations.",
        ),
        (
            "clearance",
            "Production clearance",
            bool(doc["rights_notes"].strip()),
            "Record the review of claims, consents, territories and disclosures.",
        ),
        (
            "signoff",
            "Production sign-offs",
            {"script", "boards", "final"} <= stages,
            "Record script, board and final approvals.",
        ),
    ]
    if doc["format"] == "ad":
        review = doc.get("ad_review") or {}
        langs = [language] if language else doc["languages"]
        checks.append(
            (
                "advertising",
                "Turkish advertising declarations",
                not review.get("replica_endorsement")
                and (
                    not review.get("realistic_digital_character")
                    or all(
                        review.get("disclosure", {}).get(l, "").strip() for l in langs
                    )
                ),
                "Real-person digital replicas cannot endorse or appear to have used the product. Realistic digital characters need a visible disclosure in each cut.",
            )
        )
    if language:
        missing = []
        offset = 0.0
        imported = {a["id"]: a for a in doc["assets"]}
        for shot in shots:
            end = offset + shot["duration"]
            refs = shot.get("voice_asset_id") or {}
            ref = refs if isinstance(refs, str) else refs.get(language)
            covers = False
            for track in doc["timeline"]["tracks"]:
                if track["kind"] != "voice":
                    continue
                for clip in track["clips"]:
                    if clip.get("language") and clip["language"] != language:
                        continue
                    duration = clip.get("duration")
                    actual = imported.get(clip["asset_id"], {}).get("duration_seconds")
                    if actual is not None:
                        duration = (
                            min(duration, actual) if duration is not None else actual
                        )
                    if (
                        duration is not None
                        and clip["start"] <= offset + 0.001
                        and clip["start"] + duration >= end - 0.001
                    ):
                        covers = True
            if shot["voiceover"].get(language) and not ref and not covers:
                missing.append(shot["title"])
            offset = end
        checks.append(
            (
                "narration",
                "Selected " + language.upper() + " narration",
                not missing,
                "Select cleared recordings for " + ", ".join(missing)
                if missing
                else "Narration sources selected.",
            )
        )
    return dict(
        checks=[dict(id=k, label=l, ok=bool(ok), detail=d) for k, l, ok, d in checks],
        ready=all(item[2] for item in checks),
    )


def ensure_locked_units(current, proposed, *, allow_unlock=False):
    """Protect a locked unit, its member shots and their relative timeline order."""
    locked = [
        u for u in current.get("production", {}).get("units", []) if u.get("locked")
    ]
    if not locked:
        return
    incoming = Production.model_validate(proposed.get("production", {}))
    units = {u.id: u.model_dump() for u in incoming.units}
    explicit_unlocks = {
        u.id for u in incoming.units if "locked" in u.model_fields_set and not u.locked
    }
    if not isinstance(proposed.get("shots"), list):
        raise ValueError("Shots must be a list.")
    for unit in locked:
        other = units.get(unit["id"])
        message = (
            f"Unlock {unit['title']} in a separate edit before changing its section."
        )
        if other is None:
            raise ValueError(message)
        if not other["locked"] and (
            not allow_unlock or unit["id"] not in explicit_unlocks
        ):
            raise ValueError(message)
        saved = Unit.model_validate(unit).model_dump(exclude={"locked"})
        desired = Unit.model_validate(other).model_dump(exclude={"locked"})
        members = set(unit["shot_ids"])

        def section(source):
            return [
                Shot.model_validate(s).model_dump()
                for s in source["shots"]
                if s["id"] in members
            ]

        if saved != desired or section(current) != section(proposed):
            raise ValueError(message)


def apply_changes(doc, changes):
    permitted = {
        "title",
        "duration",
        "languages",
        "brief",
        "script",
        "entities",
        "shots",
        "timeline",
        "production",
        "delivery",
        "delivery_spec",
        "rights_notes",
        "ad_review",
        "budget_usd",
    }
    if set(changes) - permitted:
        raise ValueError("Unsupported project changes")
    if "shots" in changes and isinstance(changes["shots"], list):
        # Older clients omit this field when saving whole shot lists.
        old_shots = {s["id"]: s for s in doc["shots"]}
        for row in changes["shots"]:
            if not isinstance(row, dict):
                raise ValueError("Invalid shot")
            prior = old_shots.get(row.get("id"), {})
            for setting in ("aspect_assets", "camera_move"):
                if setting not in row and prior.get(setting):
                    row[setting] = prior[setting]
    ensure_locked_units(doc, {**doc, **changes}, allow_unlock=True)
    affected = {k for k, v in changes.items() if v != doc.get(k)}
    if "shots" in affected:
        old = {s["id"]: s for s in doc["shots"]}
        for row in changes["shots"]:
            prior = old.get(row.get("id"))
            if prior and any(
                prior.get(k, {"aspect_assets": {}, "camera_move": "static"}.get(k)) != v
                for k, v in row.items()
                if k != "approved"
            ):
                row["approved"] = False
    if affected & {"script", "brief"}:
        doc["approvals"] = []
    elif affected & {"entities", "shots", "production", "duration"}:
        doc["approvals"] = [a for a in doc["approvals"] if a["stage"] == "script"]
    elif affected - {"title", "budget_usd"}:
        doc["approvals"] = [a for a in doc["approvals"] if a["stage"] != "final"]
    doc.update(changes)
    return Document.model_validate(doc).model_dump()
