"""Live camera reader, YOLOv8 object/person tracking, snapshot archive, and frame analysis."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path as FilePath

# Ensure Ultralytics writes settings inside a writable backend folder instead of restricted AppData.
_YOLO_DIR = FilePath(__file__).resolve().parent / "data" / "ultralytics"
_YOLO_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("YOLO_CONFIG_DIR", str(_YOLO_DIR))

import cv2
import numpy as np
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from ultralytics import YOLO

from api.ws import ws_manager
from core.redis_client import redis_store

router = APIRouter(prefix="/camera", tags=["camera"])

SOURCE = os.getenv("CAMERA_SOURCE", "0")
BOUNDARY = "frame"

# COCO classes tracked by SENTRA: person + indoor furniture/devices/belongings.
TRACKED_COCO_CLASSES = [0, 24, 28, 39, 56, 57, 60, 62, 63, 67]

# Historical camera snapshots for time-based SENTRA questions.
SNAPSHOT_DIR = FilePath(__file__).resolve().parent / "data" / "snapshots"
SNAPSHOT_INTERVAL_SECONDS = max(
    1, int(os.getenv("SNAPSHOT_INTERVAL_SECONDS", "10"))
)
SNAPSHOT_RETENTION_DAYS = max(
    1, int(os.getenv("SNAPSHOT_RETENTION_DAYS", "7"))
)
_last_snapshot_ts = 0.0
_snapshot_lock = threading.Lock()


def _save_snapshot(frame_bytes: bytes, frame_ts: float) -> None:
    """Save timestamped JPEGs and remove expired snapshots."""
    global _last_snapshot_ts

    with _snapshot_lock:
        if frame_ts - _last_snapshot_ts < SNAPSHOT_INTERVAL_SECONDS:
            return

        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.fromtimestamp(
            frame_ts, tz=timezone.utc
        ).strftime("%Y%m%dT%H%M%S")
        filename = f"CAM-1_{timestamp}_{int(frame_ts * 1000) % 1000:03d}.jpg"
        destination = SNAPSHOT_DIR / filename
        temporary = destination.with_suffix(".tmp")

        try:
            temporary.write_bytes(frame_bytes)
            temporary.replace(destination)
            _last_snapshot_ts = frame_ts
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            return

        cutoff = frame_ts - SNAPSHOT_RETENTION_DAYS * 86400
        for old_file in SNAPSHOT_DIR.glob("CAM-1_*.jpg"):
            try:
                if old_file.stat().st_mtime < cutoff:
                    old_file.unlink(missing_ok=True)
            except OSError:
                continue


class _Reader:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.manual_off = False
        self.frame = None
        self.ts = 0.0
        self.error = None
        self.thread = None

    def start(self, force: bool = False):
        if self.manual_off and not force:
            return
        self.manual_off = False
        if self.thread and self.thread.is_alive():
            return

        self.stop.clear()
        self.thread = threading.Thread(
            target=self._run,
            daemon=True,
        )
        self.thread.start()

    def set_synthetic_frame(self, frame_bytes: bytes) -> float:
        ts = time.time()
        with self.lock:
            self.manual_off = False
            self.frame = frame_bytes
            self.ts = ts
            self.error = None
        _save_snapshot(frame_bytes, ts)
        return ts

    def _run(self):
        src = int(SOURCE) if SOURCE.isdigit() else SOURCE

        while not self.stop.is_set():
            cap = cv2.VideoCapture(src, cv2.CAP_MSMF)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

            if not cap.isOpened():
                self.error = "Cannot open camera source"
                cap.release()
                self.stop.wait(3)
                continue

            self.error = None

            try:
                while not self.stop.is_set():
                    ok, img = cap.read()

                    if not ok:
                        self.error = "Frame read failed"
                        break

                    ok, buf = cv2.imencode(
                        ".jpg",
                        img,
                        [cv2.IMWRITE_JPEG_QUALITY, 75],
                    )

                    if ok:
                        frame_bytes = buf.tobytes()
                        frame_ts = time.time()

                        with self.lock:
                            self.frame = frame_bytes
                            self.ts = frame_ts
                            self.error = None

                        _save_snapshot(frame_bytes, frame_ts)
            finally:
                cap.release()

            self.stop.wait(1)

    def shutdown(self, manual: bool = False):
        if manual:
            self.manual_off = True
        self.stop.set()

        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)
        if manual:
            with self.lock:
                self.frame = None
                self.ts = 0.0
                self.error = None


_reader = _Reader()
shutdown_camera = _reader.shutdown


@router.get("/snapshot")
def get_snapshot(at: float | None = None):
    """Return the closest saved snapshot to a Unix timestamp, or the latest."""
    if not SNAPSHOT_DIR.is_dir():
        raise HTTPException(status_code=404, detail="No historical snapshots are available yet.")

    files = sorted(SNAPSHOT_DIR.glob("CAM-1_*.jpg"))
    if not files:
        raise HTTPException(status_code=404, detail="No historical snapshots are available yet.")

    def file_timestamp(file_path):
        try:
            return file_path.stat().st_mtime
        except OSError:
            return None

    candidates = [(file_path, file_timestamp(file_path)) for file_path in files]
    candidates = [(file_path, ts) for file_path, ts in candidates if ts is not None]

    if not candidates:
        raise HTTPException(status_code=404, detail="No readable historical snapshots are available.")

    if at is None:
        selected, _ = max(candidates, key=lambda item: item[1])
    else:
        selected, selected_ts = min(candidates, key=lambda item: abs(item[1] - at))
        if abs(selected_ts - at) > SNAPSHOT_INTERVAL_SECONDS * 2:
            raise HTTPException(
                status_code=404,
                detail="No snapshot was captured close enough to the requested time.",
            )

    return FileResponse(
        selected,
        media_type="image/jpeg",
        filename=selected.name,
        headers={"X-SENTRA-Snapshot-Time": str(file_timestamp(selected))},
    )


@router.get("/status")
def status():
    _reader.start()

    with _reader.lock:
        manual_off = _reader.manual_off
        age = time.time() - _reader.ts if _reader.ts else None
        error = _reader.error

    if manual_off:
        state = "off"
    elif age is not None and age < 5:
        state = "live"
    elif error:
        state = "offline"
    else:
        state = "connecting"

    source_type = (
        "usb" if SOURCE.isdigit()
        else SOURCE.split(":", 1)[0]
    )

    return {
        "state": state,
        "error": error,
        "source_type": source_type,
        "frame_age_s": age,
    }


@router.post("/start")
def start_camera():
    _reader.start(force=True)
    return status()


@router.post("/stop")
def stop_camera():
    _reader.shutdown(manual=True)
    return status()


@router.get("/stream")
async def stream():
    _reader.start()

    async def gen():
        last = 0.0

        while True:
            await asyncio.sleep(0.04)

            with _reader.lock:
                frame = _reader.frame
                ts = _reader.ts

            if frame is None or time.time() - ts > 10:
                return

            if ts != last:
                last = ts

                header = (
                    f"--{BOUNDARY}\r\n"
                    "Content-Type: image/jpeg\r\n"
                    f"Content-Length: {len(frame)}\r\n\r\n"
                ).encode()

                yield header + frame + b"\r\n"

    return StreamingResponse(
        gen(),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
    )


# Load YOLOv8 model once when imported (checks backend/yolov8n.pt then repo-root yolov8n.pt).
_BACKEND_YOLO = FilePath(__file__).resolve().parent / "yolov8n.pt"
_ROOT_YOLO = FilePath(__file__).resolve().parents[1] / "yolov8n.pt"
_DEFAULT_YOLO = _BACKEND_YOLO if _BACKEND_YOLO.exists() else _ROOT_YOLO
DETECTOR = YOLO(
    os.getenv("YOLO_MODEL", str(_DEFAULT_YOLO) if _DEFAULT_YOLO.exists() else "yolov8n.pt")
)

PERSONS_ALREADY_REPORTED: set[int] = set()
PERSON_LAST_ZONE: dict[int, str] = {}
PERSON_EVENT_LOCK = threading.Lock()
DETECTION_LOCK = threading.Lock()

_LATEST_DETECTIONS: dict = {
    "model": "YOLOv8n + BoT-SORT",
    "detections": [],
    "updated_at": None,
}


def _estimate_zone(box_norm: list[float]) -> tuple[str, float, float]:
    """Map normalized bbox [x, y, w, h] into Digital Twin coordinates (x, z) and zone code."""
    x, y, w, h = box_norm
    cx = max(0.0, min(1.0, x + w / 2.0))
    foot_y = max(0.0, min(1.0, y + h))
    room_x = round((cx - 0.5) * 9.0, 2)
    room_z = round((foot_y - 0.5) * 7.0, 2)

    if -2.0 <= room_x <= 2.0 and 1.5 <= room_z <= 3.8:
        zone = "A"
    elif room_x < 0:
        zone = "B"
    else:
        zone = "C"
    return zone, room_x, room_z


def _track(image):
    tracker_cfg = os.path.join(os.path.dirname(__file__), "sentra_botsort.yaml")
    with DETECTION_LOCK:
        return DETECTOR.track(
            image,
            persist=True,
            tracker=tracker_cfg if os.path.exists(tracker_cfg) else "bytetrack.yaml",
            classes=TRACKED_COCO_CLASSES,
            conf=0.25,
            imgsz=640,
            verbose=False,
            max_det=30,
        )


def _process_image_detections(image: np.ndarray) -> dict:
    results = _track(image)
    output = []
    height, width = image.shape[:2]

    for result in results:
        if result.boxes is None:
            continue

        for box in result.boxes:
            x1, y1, x2, y2 = box.xyxy[0].cpu().tolist()
            cls_idx = int(box.cls[0].item()) if box.cls is not None else 0
            label = str(DETECTOR.names.get(cls_idx, f"class_{cls_idx}"))
            track_id = int(box.id[0].item()) if box.id is not None else None
            conf = round(float(box.conf[0].item()), 4)

            norm_box = [
                max(0.0, min(1.0, x1 / width)),
                max(0.0, min(1.0, y1 / height)),
                max(0.0, min(1.0, (x2 - x1) / width)),
                max(0.0, min(1.0, (y2 - y1) / height)),
            ]
            zone_code, room_x, room_z = _estimate_zone(norm_box)

            output.append({
                "label": label,
                "person_id": track_id if label == "person" else None,
                "track_id": track_id,
                "confidence": conf,
                "box": norm_box,
                "zone_code": zone_code,
                "twin_pos": {"x": room_x, "z": room_z},
            })

    from database import SessionLocal
    from models.event import Event
    from models.room import Room

    new_events_payload = []
    with PERSON_EVENT_LOCK:
        for det in output:
            if det["label"] != "person" or det["person_id"] is None:
                continue
            pid = det["person_id"]
            zone = det["zone_code"]
            if pid not in PERSONS_ALREADY_REPORTED:
                PERSONS_ALREADY_REPORTED.add(pid)
                PERSON_LAST_ZONE[pid] = zone
                new_events_payload.append(
                    ("person_detected", pid, zone, det["confidence"], f"Person {pid} first detected in Zone {zone}")
                )
            elif PERSON_LAST_ZONE.get(pid) != zone:
                prev = PERSON_LAST_ZONE.get(pid)
                PERSON_LAST_ZONE[pid] = zone
                new_events_payload.append(
                    ("zone_transition", pid, zone, det["confidence"], f"Person {pid} moved from Zone {prev} to Zone {zone}")
                )

    if new_events_payload:
        db = SessionLocal()
        try:
            rooms = {r.zone_code: r.room_id for r in db.query(Room).all()}
            for ev_type, pid, zone, conf, desc in new_events_payload:
                db.add(
                    Event(
                        event_type=ev_type,
                        location=f"Zone {zone}",
                        description=desc,
                        person_id=pid,
                        room_id=rooms.get(zone),
                        severity="normal",
                        confidence=conf,
                    )
                )
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    payload = {
        "model": "YOLOv8n + BoT-SORT",
        "detections": output,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _LATEST_DETECTIONS.update(payload)
    redis_store.set_json("camera:latest_detections", payload, ttl_seconds=15)

    from services.perception import evaluate_detection_perception

    perception = evaluate_detection_perception(payload)
    ws_manager.broadcast_sync("detection_update", payload)
    ws_manager.broadcast_sync("environment_update", perception)
    return payload


def get_latest_detections_snapshot() -> dict:
    cached = redis_store.get_json("camera:latest_detections")
    if cached is not None:
        return cached
    return dict(_LATEST_DETECTIONS)


@router.get("/detections")
def detections():
    with _reader.lock:
        frame_bytes = _reader.frame
        frame_ts = _reader.ts

    if frame_bytes is None or time.time() - frame_ts > 10:
        return {
            "model": "YOLOv8n + BoT-SORT",
            "detections": [],
            "error": "No recent camera frame",
        }

    image_array = np.frombuffer(frame_bytes, dtype=np.uint8)
    image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)

    if image is None:
        return {
            "model": "YOLOv8n + BoT-SORT",
            "detections": [],
            "error": "Could not decode camera frame",
        }

    return _process_image_detections(image)


@router.post("/analyze-frame")
async def analyze_uploaded_frame(file: UploadFile = File(...)):
    """Decode an uploaded JPEG/PNG frame, update live buffer, and run real YOLOv8 detection."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded frame is empty.")

    arr = np.frombuffer(raw, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=415, detail="Could not decode image frame.")

    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if ok:
        _reader.set_synthetic_frame(encoded.tobytes())

    return _process_image_detections(image)
