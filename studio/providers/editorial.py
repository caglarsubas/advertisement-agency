"""Deterministic editing tools for projects without a model connection."""

import re


def edit(target: str, before: str, direction: str, project: dict) -> tuple[str, str]:
    instruction = direction.casefold()
    original = before.strip()
    source = original or str(project.get("brief") or project.get("title") or "").strip()
    if not source:
        raise ValueError(
            "Add a project title, brief, or source text for the offline editor."
        )
    tr = target.endswith((".tr", "/tr")) or any(
        word in instruction for word in ("kısalt", "alternatif", "yeniden yaz")
    )
    sentences = re.split(r"(?<=[.!?])\s+|\n+", source)
    # Exact replacements preserve names and locked copy everywhere else.
    replacement = re.fullmatch(
        r'\s*replace\s+"([^"]+)"\s+with\s+"([^"]*)"\s*[.]?\s*', direction, flags=re.I
    )
    if replacement:
        old, new = replacement.groups()
        if old not in source:
            raise ValueError("The requested phrase is absent from the current text.")
        return source.replace(old, new), "Replaced the exact phrase in the source."
    if target.strip("/") in ("rights_notes", "delivery_spec"):
        raise ValueError(
            'For a clearance or delivery specification, use Replace "old" with "new" or edit the field directly.'
        )
    if any(
        word in instruction
        for word in ("shorten", "shorter", "concise", "tighten", "kısalt")
    ):
        # First remove wordy constructions, then extract complete beats where possible.
        reduced = source
        for pattern, substitute in (
            (r"\bin order to\b", "to"),
            (r"\bat this point in time\b", "now"),
            (r"\b(?:really|very|actually|basically|simply)\s+", ""),
        ):
            reduced = re.sub(pattern, substitute, reduced, flags=re.I)
        if reduced == source and len(sentences) > 1:
            reduced = " ".join(
                [sentences[0], sentences[-1]] if len(sentences) > 2 else sentences[:1]
            )
        if reduced == source:
            words = source.split()
            if len(words) < 3:
                raise ValueError(
                    "The offline editor needs at least three words to shorten this text."
                )
            reduced = (
                " ".join(words[: max(2, len(words) * 2 // 3)]).rstrip(",;:.!?") + "…"
            )
        return (
            reduced,
            "Condensed the source. Review the retained story beats and claims.",
        )
    if any(
        word in instruction for word in ("alternat", "alternate", "vary", "variation")
    ):
        if len(sentences) > 1:
            return "\n".join(
                [sentences[-1], *sentences[:-1]]
            ), "Moved the final beat to the opening."
        if "/voiceover/" in target or "/overlay/" in target:
            clauses = [
                s.strip() for s in re.split(r"[,;—–]", source.strip(".!?")) if s.strip()
            ]
            if len(clauses) > 1:
                return ". ".join(
                    [clauses[-1], *clauses[:-1]]
                ) + ".", "Reordered the source copy."
            return source.rstrip(".!?") + "?", "Tried the same line as a question."
        if tr:
            return (
                "Yakın plan. " + source + "\nGeniş planda çevreyi açığa çıkar.",
                "Alternatif kamera düzeni.",
            )
        return (
            "Open in close-up. " + source + "\nPull wide to reveal the setting.",
            "Proposed an alternate staging.",
        )
    if any(word in instruction for word in ("warm", "intimate", "gentle", "samimi")):
        prefix = "Yumuşak ışık. " if tr else "Soft light. "
        end = "Tepkiyi bekle." if tr else "Hold on the reaction."
    elif any(
        word in instruction for word in ("pace", "fast", "energetic", "punch", "hızlı")
    ):
        prefix = "Hareketle aç. " if tr else "Open on the action. "
        end = "Hareketle kes." if tr else "Cut on movement."
    else:
        prefix = "İlk plan. " if tr else "Opening image. "
        end = "Detaya yaklaş." if tr else "Move in on the detail."
    return prefix + "\n".join(
        sentences
    ) + "\n" + end, "Drafted an offline staging treatment using the source text."
