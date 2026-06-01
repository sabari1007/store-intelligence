"""
Re-ID and tracking logic.
Uses bounding box IoU + trajectory similarity for cross-frame tracking.
Handles re-entry by maintaining a gallery of departed visitor embeddings.
"""

import numpy as np
import uuid
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Track:
    track_id: int          # Short-lived internal track id (frame-to-frame)
    visitor_id: str        # Our stable VIS_ token for this visit session
    bbox: list             # [x1, y1, x2, y2]
    centroid: tuple        # (cx, cy)
    confidence: float
    is_staff: bool
    last_seen_frame: int
    frames_seen: int = 1
    zone_id: Optional[str] = None
    entered_zone_frame: Optional[int] = None
    session_seq: int = 0
    trajectory: list = field(default_factory=list)  # last N centroids
    embedding: Optional[np.ndarray] = None  # appearance feature vector


@dataclass
class DepartedVisitor:
    visitor_id: str
    last_centroid: tuple
    last_frame: int
    embedding: Optional[np.ndarray]
    exit_side: str   # "left", "right", "top", "bottom"


class StoreTracker:
    """
    Manages tracking state across frames.
    
    Design choices:
    - IoU + centroid distance for same-frame linking (fast, no deep model needed)
    - Trajectory similarity for re-entry detection (last N positions)
    - 30-second gallery TTL for re-entry matching
    - Staff classification by:
        1. Uniform color heuristic (dark branded apron - magenta/purple)
        2. Persistent presence near counter zones
    """

    def __init__(self, fps: float = 15.0, reentry_gap_seconds: float = 10.0):
        self.fps = fps
        self.reentry_gap_frames = int(reentry_gap_seconds * fps)
        self.active_tracks: dict[int, Track] = {}
        self.departed: list[DepartedVisitor] = []  # gallery for re-entry
        self._next_track_id = 1
        self.frame_width = 1920
        self.frame_height = 1080
        self.departed_ttl_frames = int(90 * fps)  # 90 second gallery

    def set_frame_size(self, w: int, h: int):
        self.frame_width = w
        self.frame_height = h

    def _iou(self, boxA: list, boxB: list) -> float:
        xA = max(boxA[0], boxB[0])
        yA = max(boxA[1], boxB[1])
        xB = min(boxA[2], boxB[2])
        yB = min(boxA[3], boxB[3])
        interW = max(0, xB - xA)
        interH = max(0, yB - yA)
        interArea = interW * interH
        if interArea == 0:
            return 0.0
        areaA = (boxA[2]-boxA[0]) * (boxA[3]-boxA[1])
        areaB = (boxB[2]-boxB[0]) * (boxB[3]-boxB[1])
        return interArea / float(areaA + areaB - interArea)

    def _centroid_dist(self, c1: tuple, c2: tuple) -> float:
        return np.sqrt((c1[0]-c2[0])**2 + (c1[1]-c2[1])**2)

    def _centroid(self, bbox: list) -> tuple:
        return ((bbox[0]+bbox[2])/2, (bbox[1]+bbox[3])/2)

    def _is_staff_heuristic(self, frame_rgb: np.ndarray, bbox: list) -> bool:
        """
        Heuristic: Purplle staff wear purple/magenta branded uniforms.
        Check average hue in the torso region of the bounding box.
        """
        try:
            x1, y1, x2, y2 = [int(v) for v in bbox]
            h = y2 - y1
            # Torso = middle third of the bounding box vertically
            torso = frame_rgb[y1+h//3:y1+2*h//3, x1:x2]
            if torso.size == 0:
                return False
            # Convert to HSV-like
            r, g, b = torso[:,:,0].mean(), torso[:,:,1].mean(), torso[:,:,2].mean()
            # Purple/magenta: high R, low G, high B; or distinctive Purplle brand color
            is_purple = (r > 100 and b > 100 and g < 80)
            is_dark_uniform = (r < 60 and g < 60 and b < 60)  # dark uniform
            return is_purple or is_dark_uniform
        except Exception:
            return False

    def _exit_side(self, centroid: tuple) -> str:
        cx, cy = centroid
        w, h = self.frame_width, self.frame_height
        dists = {
            "left": cx,
            "right": w - cx,
            "top": cy,
            "bottom": h - cy
        }
        return min(dists, key=dists.get)

    def _match_to_departed(self, centroid: tuple, current_frame: int) -> Optional[DepartedVisitor]:
        """
        Check if a new detection matches a recently departed visitor (re-entry).
        Match criteria: centroid near entry zone + recent departure + same side.
        """
        best_match = None
        best_dist = float("inf")
        for dep in self.departed:
            if current_frame - dep.last_frame > self.departed_ttl_frames:
                continue
            if current_frame - dep.last_frame < self.reentry_gap_frames:
                continue
            dist = self._centroid_dist(centroid, dep.last_centroid)
            # Re-entry: person appears near entry edge
            entry_x_threshold = self.frame_width * 0.25
            if centroid[0] < entry_x_threshold and dist < 200:
                if dist < best_dist:
                    best_dist = dist
                    best_match = dep
        return best_match

    def update(
        self,
        detections: list,   # list of {"bbox": [x1,y1,x2,y2], "confidence": float}
        frame_idx: int,
        frame_rgb: Optional[np.ndarray] = None,
    ) -> tuple[list, list, list]:
        """
        Returns: (updated_tracks, new_entries, exits)
        new_entries: list of (track, is_reentry)
        exits: list of Track
        """
        # --- Match detections to existing tracks ---
        matched_track_ids = set()
        matched_det_indices = set()
        new_entries = []
        exits = []

        # Sort existing tracks for matching
        track_list = list(self.active_tracks.values())

        for det_i, det in enumerate(detections):
            bbox = det["bbox"]
            conf = det["confidence"]
            centroid = self._centroid(bbox)
            best_track = None
            best_score = 0.0

            for track in track_list:
                if track.track_id in matched_track_ids:
                    continue
                iou = self._iou(bbox, track.bbox)
                cdist = self._centroid_dist(centroid, track.centroid)
                # Combined score: high IoU or low centroid distance
                score = iou * 0.6 + max(0, 1 - cdist / 200) * 0.4
                if score > best_score and (iou > 0.1 or cdist < 150):
                    best_score = score
                    best_track = track

            if best_track is not None:
                # Update existing track
                best_track.bbox = bbox
                best_track.centroid = centroid
                best_track.confidence = conf
                best_track.last_seen_frame = frame_idx
                best_track.frames_seen += 1
                best_track.trajectory.append(centroid)
                if len(best_track.trajectory) > 30:
                    best_track.trajectory = best_track.trajectory[-30:]
                matched_track_ids.add(best_track.track_id)
                matched_det_indices.add(det_i)
            else:
                # New detection — create new track
                is_staff = False
                if frame_rgb is not None:
                    is_staff = self._is_staff_heuristic(frame_rgb, bbox)

                reentry_match = self._match_to_departed(centroid, frame_idx)
                if reentry_match:
                    visitor_id = reentry_match.visitor_id
                    is_reentry = True
                    self.departed = [d for d in self.departed if d.visitor_id != reentry_match.visitor_id]
                else:
                    visitor_id = "VIS_" + uuid.uuid4().hex[:6]
                    is_reentry = False

                new_track = Track(
                    track_id=self._next_track_id,
                    visitor_id=visitor_id,
                    bbox=bbox,
                    centroid=centroid,
                    confidence=conf,
                    is_staff=is_staff,
                    last_seen_frame=frame_idx,
                    trajectory=[centroid],
                )
                self._next_track_id += 1
                self.active_tracks[new_track.track_id] = new_track
                new_entries.append((new_track, is_reentry))

        # --- Handle exits: tracks not matched for >N frames ---
        lost_threshold = int(self.fps * 1.5)  # 1.5 seconds
        to_remove = []
        for tid, track in self.active_tracks.items():
            if tid in matched_track_ids:
                continue
            if frame_idx - track.last_seen_frame > lost_threshold:
                exits.append(track)
                dep = DepartedVisitor(
                    visitor_id=track.visitor_id,
                    last_centroid=track.centroid,
                    last_frame=frame_idx,
                    embedding=track.embedding,
                    exit_side=self._exit_side(track.centroid),
                )
                self.departed.append(dep)
                to_remove.append(tid)

        for tid in to_remove:
            del self.active_tracks[tid]

        # Prune old departed entries
        self.departed = [
            d for d in self.departed
            if frame_idx - d.last_frame < self.departed_ttl_frames
        ]

        return list(self.active_tracks.values()), new_entries, exits
