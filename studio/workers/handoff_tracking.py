"""Locally detect and associate people, their hands and a cup at every source timestamp."""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REVISION = "native-hands-cup-v1"
CACHE = Path.home() / ".cache/advertisement-agency"
MODELS = {
    "yolox_s.onnx": (
        "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx",
        "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
    ),
    "hand_landmarker.task": (
        "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
        "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1",
    ),
    "pose_landmarker_lite.task": (
        "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
        "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a",
    ),
}
PACKAGES = ("mediapipe", "onnxruntime", "opencv-contrib-python", "numpy")
TIP_NAMES = {
    0: "wrist",
    4: "thumb_tip",
    5: "index_base",
    8: "index_tip",
    9: "middle_base",
    12: "middle_tip",
    16: "ring_tip",
    17: "pinky_base",
    20: "pinky_tip",
}
MAX_FRAMES = 1200


class TrackerUnavailable(RuntimeError):
    """Required inference assets or the local runtime are unavailable."""


def model_directory():
    return Path(
        os.getenv("STUDIO_HANDOFF_TRACKER_MODELS", CACHE / "models/handoff-tracking")
    ).expanduser()


def _hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _python():
    configured = os.getenv("STUDIO_HANDOFF_TRACKER_PYTHON")
    if configured:
        return Path(configured).expanduser()
    if importlib.util.find_spec("mediapipe") and importlib.util.find_spec(
        "onnxruntime"
    ):
        return Path(sys.executable)
    return CACHE / "runtimes/handoff-tracking/bin/python"


def tracking_configuration():
    config = {
        "available": False,
        "revision": REVISION,
        "implementation_sha256": _hash(__file__),
        "models": {k: v[1] for k, v in MODELS.items()},
        "provider": "CPUExecutionProvider",
    }
    try:
        for key, digest in config["models"].items():
            if _hash(model_directory() / key) != digest:
                raise ValueError(f"Unexpected weights for {key}.")
        if not shutil.which("ffprobe"):
            raise ValueError("ffprobe is required.")
        result = subprocess.run(
            [str(_python()), __file__, "--versions"],
            capture_output=True,
            timeout=30,
            check=True,
        )
        config["versions"] = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return dict(config, detail=f"Local handoff tracker unavailable: {error}")
    return dict(config, available=True)


def track_handoff_video(path, *, check_active=None):
    """Return observed tracks, recording a null localization wherever evidence drops out."""
    config = tracking_configuration()
    if not config["available"]:
        raise TrackerUnavailable(config["detail"])
    path = Path(path).resolve(strict=True)
    digest = _hash(path)
    with tempfile.TemporaryDirectory(prefix="studio-hand-tracks-") as scratch:
        dest = Path(scratch) / "tracks.json"
        with (Path(scratch) / "worker.log").open("w+b") as log:
            proc = subprocess.Popen(
                [str(_python()), __file__, str(path), str(dest)], stderr=log
            )
            try:
                while proc.poll() is None:
                    if check_active:
                        check_active()
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        continue
                if proc.returncode:
                    log.seek(0)
                    raise RuntimeError(
                        "Handoff tracking failed: "
                        + log.read().decode(errors="replace")[-1200:]
                    )
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        result = json.loads(dest.read_text())
    if digest != _hash(path):
        raise ValueError("Source bytes changed during handoff tracking.")
    return dict(
        result,
        source_sha256=digest,
        configuration=config,
        revision=REVISION,
        models=config["models"],
    )


def _center(box):
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def _iou(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    common = x * y
    return common / max(
        1e-9, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - common
    )


def _same_cup_box(a, b):
    # A partial cup often produces both a lid-only and a tall body box in different crops.
    # Suppress a nested box only when both detections agree on the rim and horizontal span.
    if _iou(a, b) > 0.32:
        return True
    wa, wb = a[2] - a[0], b[2] - b[0]
    ha, hb = a[3] - a[1], b[3] - b[1]
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return bool(
        overlap >= 0.78 * min(wa * ha, wb * hb)
        and abs(a[1] - b[1]) < 0.50 * min(ha, hb)
        and min(wa, wb) >= 0.55 * max(wa, wb)
    )


def _distance(a, b, aspect):
    return math.hypot(a[0] - b[0], (a[1] - b[1]) / aspect)


class _Trajectory:
    """One-to-one box association in displayed coordinates, with a short motion prediction."""

    def __init__(self):
        self.active = {}
        self.next_id = 1

    def assign(self, detections, frame, aspect):
        pairs = []
        self.active = {k: v for k, v in self.active.items() if frame - v[0] <= 5}
        for idx, det in enumerate(detections):
            box = det["box"]
            for key, (last, old, velocity) in self.active.items():
                age = frame - last
                a = _center(old)
                pred = [a[0] + velocity[0] * age, a[1] + velocity[1] * age]
                scale = max(0.017, old[2] - old[0], (old[3] - old[1]) / aspect)
                distance = _distance(pred, _center(box), aspect) / scale
                area_ratio = (
                    (box[2] - box[0])
                    * (box[3] - box[1])
                    / max(1e-8, (old[2] - old[0]) * (old[3] - old[1]))
                )
                if distance < 0.75 and 0.3 < area_ratio < 3.3:
                    pairs.append(
                        (
                            distance
                            + 0.35 * (1 - _iou(box, old))
                            + 0.1 * abs(math.log(area_ratio)),
                            idx,
                            key,
                        )
                    )
        matches = {}
        for _, idx, key in sorted(pairs):
            if idx not in matches and key not in matches.values():
                matches[idx] = key
        for idx, det in enumerate(detections):
            if idx in matches:
                key = matches[idx]
                last, prev, old_velocity = self.active[key]
                a, b = _center(prev), _center(det["box"])
                velocity = tuple(
                    0.5 * old_velocity[i] + 0.5 * (b[i] - a[i]) / (frame - last)
                    for i in range(2)
                )
            else:
                key = self.next_id
                self.next_id += 1
                velocity = (0, 0)
            det["id"] = key
            self.active[key] = (frame, det["box"], velocity)


def _crop(image, bounds):
    h, w = image.shape[:2]
    a, b, c, d = bounds
    left, top, right, bottom = (
        max(0, int(a * w)),
        max(0, int(b * h)),
        min(w, math.ceil(c * w)),
        min(h, math.ceil(d * h)),
    )
    if right - left < 4 or bottom - top < 4:
        return None
    return image[top:bottom, left:right], (
        left / w,
        top / h,
        (right - left) / w,
        (bottom - top) / h,
    )


def _project(point, roi):
    return [float(roi[0] + point.x * roi[2]), float(roi[1] + point.y * roi[3])]


def _same_hand_mesh(a, b, aspect):
    indices = (0, 5, 9, 13, 17)
    spans = [
        max(_distance(points[0], points[k], aspect) for k in indices)
        for points in (a, b)
    ]
    span = min(spans)
    gaps = sorted(_distance(a[k], b[k], aspect) for k in indices)
    # Multiple crops can yield shifted wrists on the same hand. Check the cluster of
    # knuckles and palm orientation so two wrists at the cup edge are not collapsed.
    va = (a[9][0] - a[0][0], (a[9][1] - a[0][1]) / aspect)
    vb = (b[9][0] - b[0][0], (b[9][1] - b[0][1]) / aspect)
    aligned = sum(x * y for x, y in zip(va, vb)) > 0.50 * math.hypot(*va) * math.hypot(
        *vb
    )
    return (
        aligned
        and gaps[2] < max(0.009, 0.48 * span)
        and gaps[-1] < max(0.016, 0.88 * span)
    )


class _Detectors:
    def __init__(self, root):
        import mediapipe as mp
        import numpy as np
        import onnxruntime as ort

        self.mp = mp
        self.np = np
        settings = ort.SessionOptions()
        settings.intra_op_num_threads = 3
        self.net = ort.InferenceSession(
            str(root / "yolox_s.onnx"),
            sess_options=settings,
            providers=["CPUExecutionProvider"],
        )
        grids = []
        strides = []
        for stride in (8, 16, 32):
            side = 640 // stride
            y, x = np.indices((side, side))
            grids.append(np.stack((x, y), axis=-1).reshape(-1, 2))
            strides.extend([stride] * (side**2))
        self.grid = np.concatenate(grids)
        self.strides = np.asarray(strides)[:, None]
        opts = mp.tasks.BaseOptions
        vision = mp.tasks.vision
        self.pose = vision.PoseLandmarker.create_from_options(
            vision.PoseLandmarkerOptions(
                base_options=opts(
                    model_asset_path=str(root / "pose_landmarker_lite.task")
                ),
                min_pose_detection_confidence=0.30,
                min_pose_presence_confidence=0.30,
            )
        )
        self.hand = vision.HandLandmarker.create_from_options(
            vision.HandLandmarkerOptions(
                base_options=opts(model_asset_path=str(root / "hand_landmarker.task")),
                num_hands=2,
                min_hand_detection_confidence=0.28,
                min_hand_presence_confidence=0.28,
            )
        )

    def image(self, array):
        return self.mp.Image(
            image_format=self.mp.ImageFormat.SRGB,
            data=self.np.ascontiguousarray(array[:, :, ::-1]),
        )

    def detect_objects(self, image, classes, roi=(0, 0, 1, 1)):
        import cv2

        np = self.np
        h, w = image.shape[:2]
        ratio = 640 / max(w, h)
        canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
        small = cv2.resize(image, (max(1, int(w * ratio)), max(1, int(h * ratio))))
        canvas[: small.shape[0], : small.shape[1]] = small
        tensor = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        pred = self.net.run(None, {self.net.get_inputs()[0].name: tensor})[0][0]
        centers = (self.grid + pred[:, :2]) * self.strides / ratio
        sizes = np.exp(pred[:, 2:4]) * self.strides / ratio
        boxes = np.concatenate((centers - sizes / 2, sizes), axis=1)
        seen = []
        for category in classes:
            scores = pred[:, 4] * pred[:, 5 + category]
            floor = 0.40 if category == 0 else 0.17
            inds = np.where(scores > floor)[0]
            if not len(inds):
                continue
            for i in cv2.dnn.NMSBoxes(
                boxes[inds].tolist(), scores[inds].tolist(), floor, 0.43
            ):
                j = inds[i]
                left, top, bw, bh = boxes[j]
                xyxy = [
                    max(0, left / w),
                    max(0, top / h),
                    min(1, (left + bw) / w),
                    min(1, (top + bh) / h),
                ]
                if xyxy[2] <= xyxy[0] or xyxy[3] <= xyxy[1]:
                    continue
                box = [
                    float(roi[k % 2] + v * roi[k % 2 + 2]) for k, v in enumerate(xyxy)
                ]
                seen.append(
                    dict(
                        category=category,
                        score=float(scores[j]),
                        box=box,
                        source="detector",
                    )
                )
        return seen

    def pose_hands(self, frame, person):
        left, top, right, bottom = person["box"]
        crop = _crop(
            frame,
            [
                left - (right - left) * 0.10,
                top - (bottom - top) * 0.10,
                right + (right - left) * 0.10,
                bottom + (bottom - top) * 0.10,
            ],
        )
        if not crop:
            return []
        pixels, roi = crop
        poses = self.pose.detect(self.image(pixels)).pose_landmarks
        if not poses:
            return []
        joints = poses[0]
        result = []
        for offset, side in enumerate(("left", "right")):
            wrist = joints[15 + offset]
            elbow = joints[13 + offset]
            if wrist.visibility < 0.10 or elbow.visibility < 0.10:
                continue
            pts = {
                k: _project(joints[idx + offset], roi)
                for k, idx in (
                    ("wrist", 15),
                    ("pinky_tip", 17),
                    ("index_tip", 19),
                    ("thumb_tip", 21),
                )
            }
            result.append(
                dict(
                    id=2 * person["id"] + offset,
                    person_id=person["id"],
                    side=side,
                    wrist=pts["wrist"],
                    elbow=_project(elbow, roi),
                    points=pts,
                    landmarks=[],
                    score=float(wrist.visibility),
                    pose_reliable=wrist.visibility >= 0.30 and elbow.visibility >= 0.35,
                    source="pose",
                )
            )
        return result

    def refine_hands(self, image, wrists, aspect, cups):
        """Associate unique fine detections to body wrists; overlapping crops often see the same hand."""
        mesh = []
        np = self.np
        regions = []
        for row in wrists:
            w = np.array(row["wrist"])
            el = np.array(row["elbow"])
            span = max(0.035, _distance(w, el, aspect) * 0.68)
            center = w + 0.25 * (w - el)
            pad = np.array([span, span * aspect])
            regions.append([*(center - pad), *(center + pad)])
        # Occlusion can move a body model's estimated wrist onto the chest. Look outward
        # from both sides of a hand-sized prop so two overlapping hands can be resolved.
        for cup in cups:
            box = cup["box"]
            cx, cy = _center(box)
            span = max(box[2] - box[0], (box[3] - box[1]) / aspect * 0.60)
            if not 0.015 < span < 0.22 or not any(
                _distance(row["wrist"], (cx, cy), aspect) < 3 * span for row in wrists
            ):
                continue
            for scale in (0.90, 1.35):
                radius = span * scale
                for side in (-1, 1):
                    x = cx + side * 1.2 * radius
                    y = cy + 0.24 * radius
                    regions.append(
                        [
                            x - radius,
                            y - radius * aspect,
                            x + radius,
                            y + radius * aspect,
                        ]
                    )
        for bounds in regions:
            crop = _crop(image, bounds)
            if not crop:
                continue
            pixels, roi = crop
            result = self.hand.detect(self.image(pixels))
            for pts in result.hand_landmarks:
                xy = [_project(landmark, roi) for landmark in pts]
                if not any(_same_hand_mesh(xy, existing, aspect) for existing in mesh):
                    mesh.append(xy)

        costs = []
        for i, pose in enumerate(wrists):
            radius = max(0.028, _distance(pose["wrist"], pose["elbow"], aspect) * 0.85)
            for j, xy in enumerate(mesh):
                gap = _distance(pose["wrist"], xy[0], aspect)
                # A weak body anchor cannot claim a hand visibly belonging to a much
                # closer, reliable wrist, even if detector crops yielded variant meshes.
                competing = any(
                    other is not pose
                    and other["pose_reliable"]
                    and _distance(other["wrist"], xy[0], aspect) < gap * 0.70
                    for other in wrists
                )
                if gap < radius and (pose["pose_reliable"] or not competing):
                    tip = _distance(pose["points"]["index_tip"], xy[8], aspect)
                    costs.append((gap + 0.3 * tip, i, j))
        used_mesh = set()
        used_pose = set()
        for _, i, j in sorted(costs):
            if i in used_pose or j in used_mesh:
                continue
            used_mesh.add(j)
            used_pose.add(i)
            xy = mesh[j]
            row = wrists[i]
            row.update(
                pose_wrist=row["wrist"],
                wrist=xy[0],
                landmarks=xy,
                source="landmarks",
                points={name: xy[k] for k, name in TIP_NAMES.items()},
            )
        wrists = [h for h in wrists if h["source"] == "landmarks" or h["pose_reliable"]]
        for item in wrists:
            xy = np.array(list(item["points"].values()))
            item["box"] = [*xy.min(axis=0).tolist(), *xy.max(axis=0).tolist()]
        return wrists


def _select_cup(rows, aspect):
    """Choose the consistently hand-associated vessel, accounting for static background cups."""
    votes = {}
    for row in rows:
        for cup in row["cup_candidates"]:
            evidence = votes.setdefault(cup["id"], {"scores": [], "near": 0})
            center = _center(cup["box"])
            span = max(
                0.024,
                cup["box"][2] - cup["box"][0],
                (cup["box"][3] - cup["box"][1]) / aspect,
            )
            distance = min(
                (
                    _distance(p, center, aspect)
                    for hand in row["hands"]
                    for p in hand["points"].values()
                ),
                default=1,
            )
            near = max(0, 1 - distance / (1.35 * span))
            evidence["scores"].append(near * cup["score"])
            evidence["near"] += int(near > 0.3)
    ranked = sorted(
        ((sum(v["scores"]), k, v["near"]) for k, v in votes.items()), reverse=True
    )
    if not ranked or ranked[0][2] < 3:
        return None
    if len(ranked) > 1 and ranked[1][0] > 0.88 * ranked[0][0]:
        return None
    return ranked[0][1]


def _rim(box):
    return (box[0] + box[2]) / 2, box[1]


def _cup_sequence(rows, target, aspect):
    """Follow unambiguous detections through a local-ID split. Never fill with invented boxes."""
    sequence = [
        next((c for c in row["cup_candidates"] if c["id"] == target), None)
        for row in rows
    ]
    for order in (range(len(rows)), reversed(range(len(rows)))):
        previous = None
        for n in order:
            cup = sequence[n]
            if cup:
                previous = (n, cup)
                continue
            if previous is None or abs(n - previous[0]) > 3:
                continue
            old = previous[1]["box"]
            width = old[2] - old[0]
            agrees = []
            for candidate in rows[n]["cup_candidates"]:
                new = candidate["box"]
                # Both the rim and its apparent width must remain nearby. This permits
                # changes in visible cup height when a hand occludes its base.
                if (
                    0.58 * width < new[2] - new[0] < 1.7 * width
                    and _distance(_rim(old), _rim(new), aspect) < 0.48 * width
                    and _iou(new, old) > 0.20
                ):
                    agrees.append(candidate)
            if len(agrees) == 1:
                sequence[n] = agrees[0]
                previous = (n, agrees[0])
    for row, cup in zip(rows, sequence):
        row["cup"] = dict(cup, local_detection_id=cup["id"], id=target) if cup else None


def _track(path):
    import cv2

    times = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "frame=best_effort_timestamp_time",
                "-of",
                "json",
                str(path),
            ]
        )
    )["frames"]
    if not 0 < len(times) <= MAX_FRAMES:
        raise ValueError("Native tracking requires 1 to 1,200 displayed frames.")
    seconds = [float(t["best_effort_timestamp_time"]) for t in times]
    if not all(math.isfinite(t) for t in seconds) or any(
        b <= a for a, b in zip(seconds, seconds[1:])
    ):
        raise ValueError("Native timestamps must be finite and strictly increasing.")
    cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    engine = _Detectors(model_directory())
    people_tracks = _Trajectory()
    cup_tracks = _Trajectory()
    rows = []
    try:
        for n, tm in enumerate(seconds):
            ok, image = cap.read()
            if not ok:
                raise ValueError("Video ended before timestamp table.")
            h, w = image.shape[:2]
            aspect = w / h
            if n == 0:
                dims = (w, h)
            if (w, h) != dims:
                raise ValueError("Display geometry changed during shot.")
            objects = engine.detect_objects(image, [0, 41])
            people = sorted(
                [o for o in objects if o["category"] == 0], key=lambda o: o["box"][0]
            )
            people_tracks.assign(people, n, aspect)
            cups = [o for o in objects if o["category"] == 41]
            hands = []
            for person in people:
                pose = engine.pose_hands(image, person)
                hands.extend(pose)
                if not pose:
                    continue
                # Magnify each person's hand workspace for small cup detections.
                wrists = [hand["wrist"] for hand in pose]
                x = sum(a for a, _ in wrists) / len(wrists)
                y = sum(b for _, b in wrists) / len(wrists)
                side = max(0.14, 0.8 * (person["box"][2] - person["box"][0]))
                crop = _crop(
                    image, [x - side, y - side * aspect, x + side, y + side * aspect]
                )
                if crop:
                    cups.extend(engine.detect_objects(crop[0], [41], crop[1]))
            dedup = []
            for cup in sorted(cups, key=lambda c: -c["score"]):
                if not any(_same_cup_box(cup["box"], old["box"]) for old in dedup):
                    dedup.append(cup)
            hands = engine.refine_hands(image, hands, aspect, dedup)
            cup_tracks.assign(dedup, n, aspect)
            rows.append(
                dict(
                    frame=n,
                    time_seconds=tm - seconds[0],
                    people=people,
                    hands=hands,
                    cup_candidates=dedup,
                )
            )
        if cap.read()[0]:
            raise ValueError("Decoded more frames than timestamp table.")
    finally:
        cap.release()
        engine.hand.close()
        engine.pose.close()
    target = _select_cup(rows, aspect)
    _cup_sequence(rows, target, aspect)
    return dict(
        width=w,
        height=h,
        frame_count=len(rows),
        frames=rows,
        selected_cup_id=target,
        coordinates="Normalized display x,y from top left; box is left,top,right,bottom.",
        cup_selection="Hand proximity across the shot. Missing detections remain null.",
        hand_sources={
            "landmarks": "Body-associated 21-landmark hand estimate.",
            "pose": "Body pose wrist and three coarse fingertip estimates.",
        },
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--versions"]:
        print(json.dumps({p: importlib.metadata.version(p) for p in PACKAGES}))
    else:
        Path(sys.argv[2]).write_text(
            json.dumps(_track(Path(sys.argv[1])), allow_nan=False)
        )
