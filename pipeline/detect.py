#!/usr/bin/env python3
"""
detect.py — Main detection + tracking pipeline.

Usage:
    python detect.py --clip CAM_1.mp4 --camera CAM_1 --clip-start "2026-04-10T10:00:00Z" --out events.jsonl

For batch processing all 5 clips:
    bash run.sh

Design decisions (see CHOICES.md):
- YOLOv8n for person detection: fast enough for batch processing, good accuracy on 1080p
- Custom IoU+centroid tracker instead of ByteTrack: no extra deps, sufficient for retail density
- Zone assignment via horizontal/vertical region rules derived from store_layout.json
- Staff detection via uniform color heuristic (purple/dark tones = Purplle staff)
- Re-entry: 90-second gallery of departed visitors, matched on centroid proximity at entry edge
"""

import argparse
import json
import sys
import os
import cv2
import numpy as np
from datetime import datetime, timezone
from pathlib import Path

# Allow imports from pipeline/
sys.path.insert(0, str(Path(__file__).parent))
from tracker import StoreTracker, Track
from emit import make_event, write_events, STORE_ID

try:
    from ultralytics import YOLO
    YOLO_AVAILABLE = True
except ImportError:
    YOLO_AVAILABLE = False
    print("[WARN] ultralytics not available — falling back to OpenCV HOG detector")


# ---------------------------------------------------------------------------
# Zone geometry: maps camera + horizontal position to zone_id
# Derived from store_layout.json floor plan
# CAM_1: left wall brands
# CAM_2: centre-left + fragrance/nail
# CAM_3: entry/exit + makeup unit + FOH
# CAM_4: billing counter + accessories + PMU
# CAM_5: right wall brands (backlit)
# ---------------------------------------------------------------------------

CAMERA_ZONE_MAP = {
    "CAM_1": [
        (0.00, 0.25, "EB_KOREAN"),
        (0.25, 0.50, "FACE_SHOP"),
        (0.50, 0.75, "GOOD_VIBES"),
        (0.75, 1.00, "DERMDOC"),
    ],
    "CAM_2": [
        (0.00, 0.20, "MINIMALIST"),
        (0.20, 0.40, "AQUALOGICA"),
        (0.40, 0.60, "FRAGRANCE"),
        (0.60, 0.80, "NAIL_UNIT"),
        (0.80, 1.00, "LAKME_SKIN"),
    ],
    "CAM_3": [
        (0.00, 0.30, "ENTRY_EXIT"),
        (0.30, 0.70, "FOH"),
        (0.70, 1.00, "MAKEUP_UNIT"),
    ],
    "CAM_4": [
        (0.00, 0.30, "ACCESSORIES"),
        (0.30, 0.75, "CASH_COUNTER"),
        (0.75, 1.00, "PMU"),
    ],
    "CAM_5": [
        (0.00, 0.14, "MAYBELLINE"),
        (0.14, 0.28, "FACES_CANADA"),
        (0.28, 0.42, "LAKME"),
        (0.42, 0.56, "COLORBAR_SUGAR"),
        (0.56, 0.70, "SWISS_BEAUTY"),
        (0.70, 0.80, "RENEE_NYBAE"),
        (0.80, 0.90, "ALPS_GOODNESS"),
        (0.90, 1.00, "STREAX"),
    ],
}

BILLING_ZONES = {"CASH_COUNTER"}
ENTRY_ZONES = {"ENTRY_EXIT"}


def get_zone(camera_id: str, cx_norm: float) -> str:
    """Map normalised x-position [0,1] to zone_id for a given camera."""
    for x0, x1, zone in CAMERA_ZONE_MAP.get(camera_id, []):
        if x0 <= cx_norm < x1:
            return zone
    return "FOH"


def is_entry_direction(prev_cx: float, curr_cx: float, frame_width: int, camera_id: str) -> bool:
    """
    For CAM_3 (entry camera): person moving from left edge (exterior) to right (interior) = ENTRY.
    Entry threshold: x < 30% of frame width.
    """
    if camera_id != "CAM_3":
        return False
    entry_threshold = frame_width * 0.30
    return curr_cx < entry_threshold


def is_exit_direction(cx: float, frame_width: int, camera_id: str) -> bool:
    """Person at entry edge and last position was interior."""
    if camera_id != "CAM_3":
        return False
    entry_threshold = frame_width * 0.30
    return cx < entry_threshold


class HOGDetector:
    """Fallback detector using OpenCV HOG pedestrian detector."""
    def __init__(self):
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())

    def detect(self, frame: np.ndarray) -> list:
        frame_small = cv2.resize(frame, (frame.shape[1]//2, frame.shape[0]//2))
        rects, weights = self.hog.detectMultiScale(
            frame_small, winStride=(8, 8), padding=(4, 4), scale=1.05
        )
        detections = []
        for i, (x, y, w, h) in enumerate(rects):
            conf = float(weights[i][0]) if len(weights) > 0 else 0.5
            detections.append({
                "bbox": [x*2, y*2, (x+w)*2, (y+h)*2],
                "confidence": min(conf, 1.0)
            })
        return detections


class YOLODetector:
    def __init__(self, model_name: str = "yolov8n.pt"):
        self.model = YOLO(model_name)
        print(f"[INFO] Loaded YOLO model: {model_name}")

    def detect(self, frame: np.ndarray) -> list:
        results = self.model(frame, classes=[0], verbose=False)  # class 0 = person
        detections = []
        for r in results:
            for box in r.boxes:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                conf = float(box.conf[0])
                if conf > 0.25:
                    detections.append({
                        "bbox": [x1, y1, x2, y2],
                        "confidence": conf
                    })
        return detections


def process_clip(
    clip_path: str,
    camera_id: str,
    clip_start_dt: datetime,
    output_path: str,
    model_name: str = "yolov8n.pt",
    process_every_n_frames: int = 5,
    verbose: bool = True,
):
    """
    Process a single CCTV clip and emit structured events to output_path (JSONL).
    """
    cap = cv2.VideoCapture(clip_path)
    if not cap.isOpened():
        print(f"[ERROR] Cannot open {clip_path}")
        return

    fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    if verbose:
        print(f"[INFO] {clip_path}: {total_frames} frames @ {fps}fps, {frame_w}x{frame_h}")

    # Choose detector
    if YOLO_AVAILABLE:
        detector = YOLODetector(model_name)
    else:
        detector = HOGDetector()

    tracker = StoreTracker(fps=fps)
    tracker.set_frame_size(frame_w, frame_h)

    # State for zone dwell and billing queue
    zone_entry_frame: dict[str, int] = {}       # visitor_id -> frame they entered current zone
    zone_dwell_emitted: dict[str, int] = {}      # visitor_id -> last frame dwell emitted
    visitor_in_billing: set[str] = set()
    billing_queue_depth: int = 0
    last_billing_frame: dict[str, int] = {}      # visitor_id -> frame entered billing
    visitor_session_seq: dict[str, int] = {}     # visitor_id -> next seq num
    visitor_current_zone: dict[str, str] = {}    # visitor_id -> current zone_id

    all_events = []
    frame_idx = 0

    def next_seq(visitor_id: str) -> int:
        n = visitor_session_seq.get(visitor_id, 0)
        visitor_session_seq[visitor_id] = n + 1
        return n

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        if frame_idx % process_every_n_frames != 0:
            frame_idx += 1
            continue

        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        detections = detector.detect(frame_rgb)

        active_tracks, new_entries, exits = tracker.update(detections, frame_idx, frame_rgb)

        # --- New entries ---
        for track, is_reentry in new_entries:
            cx_norm = track.centroid[0] / frame_w
            zone = get_zone(camera_id, cx_norm)

            if is_reentry:
                ev = make_event(
                    camera_id=camera_id,
                    visitor_id=track.visitor_id,
                    event_type="REENTRY",
                    clip_start_dt=clip_start_dt,
                    frame_idx=frame_idx,
                    fps=fps,
                    zone_id=zone,
                    is_staff=track.is_staff,
                    confidence=track.confidence,
                    session_seq=next_seq(track.visitor_id),
                )
                all_events.append(ev)
            else:
                # Only emit ENTRY on the entry camera
                if camera_id == "CAM_3" or zone == "ENTRY_EXIT":
                    ev = make_event(
                        camera_id=camera_id,
                        visitor_id=track.visitor_id,
                        event_type="ENTRY",
                        clip_start_dt=clip_start_dt,
                        frame_idx=frame_idx,
                        fps=fps,
                        zone_id=None,
                        is_staff=track.is_staff,
                        confidence=track.confidence,
                        session_seq=next_seq(track.visitor_id),
                    )
                    all_events.append(ev)

            visitor_current_zone[track.visitor_id] = zone
            zone_entry_frame[track.visitor_id] = frame_idx
            ev_zone = make_event(
                camera_id=camera_id,
                visitor_id=track.visitor_id,
                event_type="ZONE_ENTER",
                clip_start_dt=clip_start_dt,
                frame_idx=frame_idx,
                fps=fps,
                zone_id=zone,
                is_staff=track.is_staff,
                confidence=track.confidence,
                sku_zone=zone,
                session_seq=next_seq(track.visitor_id),
            )
            all_events.append(ev_zone)

            # Billing queue
            if zone in BILLING_ZONES and not track.is_staff:
                billing_queue_depth += 1
                visitor_in_billing.add(track.visitor_id)
                last_billing_frame[track.visitor_id] = frame_idx
                if billing_queue_depth > 1:
                    ev_q = make_event(
                        camera_id=camera_id,
                        visitor_id=track.visitor_id,
                        event_type="BILLING_QUEUE_JOIN",
                        clip_start_dt=clip_start_dt,
                        frame_idx=frame_idx,
                        fps=fps,
                        zone_id=zone,
                        is_staff=False,
                        confidence=track.confidence,
                        queue_depth=billing_queue_depth,
                        session_seq=next_seq(track.visitor_id),
                    )
                    all_events.append(ev_q)

        # --- Zone dwell: emit every 30 seconds of continuous stay ---
        dwell_interval_frames = int(fps * 30)
        for track in active_tracks:
            vid = track.visitor_id
            if vid in zone_entry_frame:
                frames_in_zone = frame_idx - zone_entry_frame[vid]
                if frames_in_zone >= dwell_interval_frames:
                    last_dwell = zone_dwell_emitted.get(vid, zone_entry_frame[vid])
                    if frame_idx - last_dwell >= dwell_interval_frames:
                        zone = visitor_current_zone.get(vid, "FOH")
                        dwell_ms = int((frames_in_zone / fps) * 1000)
                        ev_dwell = make_event(
                            camera_id=camera_id,
                            visitor_id=vid,
                            event_type="ZONE_DWELL",
                            clip_start_dt=clip_start_dt,
                            frame_idx=frame_idx,
                            fps=fps,
                            zone_id=zone,
                            dwell_ms=dwell_ms,
                            is_staff=track.is_staff,
                            confidence=track.confidence,
                            sku_zone=zone,
                            session_seq=next_seq(vid),
                        )
                        all_events.append(ev_dwell)
                        zone_dwell_emitted[vid] = frame_idx

        # --- Zone transitions for still-active tracks ---
        for track in active_tracks:
            vid = track.visitor_id
            cx_norm = track.centroid[0] / frame_w
            new_zone = get_zone(camera_id, cx_norm)
            old_zone = visitor_current_zone.get(vid)

            if old_zone is not None and new_zone != old_zone:
                # Emit ZONE_EXIT for old zone
                frames_in_zone = frame_idx - zone_entry_frame.get(vid, frame_idx)
                dwell_ms = int((frames_in_zone / fps) * 1000)
                ev_exit = make_event(
                    camera_id=camera_id,
                    visitor_id=vid,
                    event_type="ZONE_EXIT",
                    clip_start_dt=clip_start_dt,
                    frame_idx=frame_idx,
                    fps=fps,
                    zone_id=old_zone,
                    dwell_ms=dwell_ms,
                    is_staff=track.is_staff,
                    confidence=track.confidence,
                    sku_zone=old_zone,
                    session_seq=next_seq(vid),
                )
                all_events.append(ev_exit)

                # Handle billing abandonment
                if old_zone in BILLING_ZONES and vid in visitor_in_billing:
                    billing_queue_depth = max(0, billing_queue_depth - 1)
                    visitor_in_billing.discard(vid)
                    # Check if purchase followed (simplistic: if exit within 5 min and was in billing > 30s)
                    time_in_billing = frames_in_zone / fps
                    if time_in_billing < 30:  # Left billing in < 30s without purchasing = abandon
                        ev_abandon = make_event(
                            camera_id=camera_id,
                            visitor_id=vid,
                            event_type="BILLING_QUEUE_ABANDON",
                            clip_start_dt=clip_start_dt,
                            frame_idx=frame_idx,
                            fps=fps,
                            zone_id=old_zone,
                            is_staff=False,
                            confidence=track.confidence,
                            session_seq=next_seq(vid),
                        )
                        all_events.append(ev_abandon)

                # Emit ZONE_ENTER for new zone
                ev_enter = make_event(
                    camera_id=camera_id,
                    visitor_id=vid,
                    event_type="ZONE_ENTER",
                    clip_start_dt=clip_start_dt,
                    frame_idx=frame_idx,
                    fps=fps,
                    zone_id=new_zone,
                    is_staff=track.is_staff,
                    confidence=track.confidence,
                    sku_zone=new_zone,
                    session_seq=next_seq(vid),
                )
                all_events.append(ev_enter)
                visitor_current_zone[vid] = new_zone
                zone_entry_frame[vid] = frame_idx

                # New billing entry
                if new_zone in BILLING_ZONES and not track.is_staff:
                    billing_queue_depth += 1
                    visitor_in_billing.add(vid)
                    if billing_queue_depth > 1:
                        ev_q = make_event(
                            camera_id=camera_id,
                            visitor_id=vid,
                            event_type="BILLING_QUEUE_JOIN",
                            clip_start_dt=clip_start_dt,
                            frame_idx=frame_idx,
                            fps=fps,
                            zone_id=new_zone,
                            is_staff=False,
                            confidence=track.confidence,
                            queue_depth=billing_queue_depth,
                            session_seq=next_seq(vid),
                        )
                        all_events.append(ev_q)

        # --- Exits ---
        for track in exits:
            vid = track.visitor_id
            old_zone = visitor_current_zone.get(vid)

            # ZONE_EXIT if was in a zone
            if old_zone:
                frames_in_zone = frame_idx - zone_entry_frame.get(vid, frame_idx)
                dwell_ms = int((frames_in_zone / fps) * 1000)
                ev_zone_exit = make_event(
                    camera_id=camera_id,
                    visitor_id=vid,
                    event_type="ZONE_EXIT",
                    clip_start_dt=clip_start_dt,
                    frame_idx=frame_idx,
                    fps=fps,
                    zone_id=old_zone,
                    dwell_ms=dwell_ms,
                    is_staff=track.is_staff,
                    confidence=track.confidence,
                    sku_zone=old_zone,
                    session_seq=next_seq(vid),
                )
                all_events.append(ev_zone_exit)

            # Emit EXIT only on entry camera or when leaving through entry zone
            if camera_id == "CAM_3":
                ev_exit = make_event(
                    camera_id=camera_id,
                    visitor_id=vid,
                    event_type="EXIT",
                    clip_start_dt=clip_start_dt,
                    frame_idx=frame_idx,
                    fps=fps,
                    zone_id=None,
                    is_staff=track.is_staff,
                    confidence=track.confidence,
                    session_seq=next_seq(vid),
                )
                all_events.append(ev_exit)

            # Clean up billing state
            if vid in visitor_in_billing:
                billing_queue_depth = max(0, billing_queue_depth - 1)
                visitor_in_billing.discard(vid)

            # Clean up state dicts
            for d in [visitor_current_zone, zone_entry_frame, zone_dwell_emitted, visitor_session_seq]:
                d.pop(vid, None)

        frame_idx += 1

        if verbose and frame_idx % 300 == 0:
            pct = 100 * frame_idx / max(total_frames, 1)
            print(f"[INFO] Frame {frame_idx}/{total_frames} ({pct:.1f}%) — {len(active_tracks)} active tracks, {len(all_events)} events")

    cap.release()

    write_events(all_events, output_path)
    if verbose:
        print(f"[INFO] Done: {len(all_events)} events written to {output_path}")

    return all_events


def main():
    parser = argparse.ArgumentParser(description="CCTV detection pipeline")
    parser.add_argument("--clip", required=True, help="Path to video clip")
    parser.add_argument("--camera", required=True, help="Camera ID (CAM_1 ... CAM_5)")
    parser.add_argument("--clip-start", required=True, help="ISO-8601 UTC start time of clip")
    parser.add_argument("--out", default="events.jsonl", help="Output JSONL path")
    parser.add_argument("--model", default="yolov8n.pt", help="YOLO model name")
    parser.add_argument("--every", type=int, default=5, help="Process every N frames")
    args = parser.parse_args()

    clip_start_dt = datetime.fromisoformat(args.clip_start.replace("Z", "+00:00"))
    process_clip(
        clip_path=args.clip,
        camera_id=args.camera,
        clip_start_dt=clip_start_dt,
        output_path=args.out,
        model_name=args.model,
        process_every_n_frames=args.every,
    )


if __name__ == "__main__":
    main()
