"""Create an isolated, fictional four-shot ad with the studio's local model workers."""

import argparse
import os
import time

import httpx


def produce(client, motion):
    def request(method, url, **kwargs):
        response = client.request(method, url, **kwargs)
        response.raise_for_status()
        return response.json()

    def finish(job):
        while job["status"] in {"queued", "running"}:
            time.sleep(2)
            job = request("GET", base + "/jobs/" + job["id"])
        if job["status"] != "completed":
            raise RuntimeError(f"{job['id']}: {job.get('error') or job['status']}")
        return job

    required = {"image", "voice", "video"} if motion else {"image", "voice"}
    models = request("GET", "/api/local-models")
    unavailable = [
        models[k]["model"] for k in sorted(required) if not models[k]["configured"]
    ]
    if unavailable:
        raise ValueError("Provision local workers first: " + ", ".join(unavailable))

    project = request(
        "POST",
        "/api/projects",
        json={
            "title": "Forma · Local generation",
            "format": "ad",
            "duration": 20,
            "languages": ["en", "tr"],
            "template": "product",
        },
    )
    base = "/api/projects/" + project["id"]
    print("Project", project["id"], flush=True)

    def generate(sid, **params):
        job = request("POST", f"{base}/shots/{sid}/generate", json=params)
        return finish(job)["result"]["asset_id"]

    def update(**changes):
        current = request("GET", base)
        return request(
            "PATCH", base, json={"version": current["version"], "changes": changes}
        )

    product = project["entities"][0]
    product.update(
        description="Forest-green brushed steel reusable water bottle on pale travertine.",
        locked_attributes=[
            "Tall cylindrical body",
            "Ribbed green cap",
            "Narrow gold seam",
            "Unprinted exterior",
        ],
    )
    for shot in project["shots"]:
        shot["entity_ids"] = [product["id"]]
    project = update(entities=[product], shots=project["shots"])
    directions = [
        "Entire bottle standing upright, centered on pale travertine in a naturally lit studio, soft olive backdrop.",
        "Close photographic detail of the same bottle's cap, brushed steel and narrow gold seam.",
        "The same bottle being gently placed on a work table beside an open sketchbook.",
        "Final front-on pack shot of the same bottle and its unprinted kraft carton, with room for an editorial title.",
    ]
    hero = None
    for index, (shot, direction) in enumerate(
        zip(project["shots"], directions, strict=True)
    ):
        sid = shot["id"]
        still = generate(
            sid, kind="image", prompt=direction, seed=1924 + index, reference_id=hero
        )
        if not hero:
            hero = still
            product["asset_ids"] = [hero]
            update(entities=[product])
        picture = (
            generate(
                sid,
                kind="video",
                prompt=direction
                + " A subtle camera push-in with stable product identity.",
                seed=875 + index,
                reference_id=still,
            )
            if motion
            else still
        )
        voices = {
            language: generate(sid, kind="voice", language=language, seed=425 + index)
            for language in project["languages"]
        }
        shots = request("GET", base)["shots"]
        shots[index].update(
            asset_id=picture,
            keyframe_id=still,
            voice_asset_id=voices,
            entity_ids=[product["id"]],
        )
        if index == len(directions) - 1:
            portrait = generate(
                sid,
                kind="image",
                aspect="9:16",
                reference_id=still,
                seed=4132,
                prompt="Portrait pack shot. Preserve the complete bottle and carton in a narrow composition. Leave some empty upper space for copy.",
            )
            shots[index]["aspect_assets"] = {"9:16": portrait}
        update(shots=shots)
        print("Selected local takes for", shot["title"], flush=True)

    for language in project["languages"]:
        for aspect in ("16:9", "9:16"):
            job = request(
                "POST",
                base + "/renders",
                json={
                    "language": language,
                    "aspect": aspect,
                    "mode": "preview",
                    "settings": {"burn_captions": True},
                },
            )
            result = finish(job)
            print(
                language,
                aspect,
                str(client.base_url).rstrip("/") + result["files"]["video"],
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--motion",
        action="store_true",
        help="Run local video inference for all four shots.",
    )
    args = parser.parse_args()
    headers = {}
    if token := os.environ.get("STUDIO_ACCESS_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    with httpx.Client(base_url=args.url, headers=headers, timeout=45) as http:
        produce(http, args.motion)
