#!/bin/bash
# run.sh — Process all 5 CCTV clips and produce events.jsonl
# Usage: bash run.sh [/path/to/clips/folder]
#
# Clips should be named: CAM 1.mp4 ... CAM 5.mp4
# All events are written to data/events.jsonl

set -e
CLIPS_DIR="${1:-./clips}"
OUT="data/events.jsonl"
STORE_DATE="2026-04-10"

# Map: filename -> camera_id -> approx clip start time (store opens 10:00, clips cover ~10:00-22:00)
# Since actual clip start is unknown, we use store open time as base.
declare -A CLIP_START=(
  ["CAM 1.mp4"]="2026-04-10T10:00:00Z"
  ["CAM 2.mp4"]="2026-04-10T10:00:00Z"
  ["CAM 3.mp4"]="2026-04-10T10:00:00Z"
  ["CAM 4.mp4"]="2026-04-10T10:00:00Z"
  ["CAM 5.mp4"]="2026-04-10T10:00:00Z"
)
declare -A CLIP_CAM=(
  ["CAM 1.mp4"]="CAM_1"
  ["CAM 2.mp4"]="CAM_2"
  ["CAM 3.mp4"]="CAM_3"
  ["CAM 4.mp4"]="CAM_4"
  ["CAM 5.mp4"]="CAM_5"
)

# Clear output
> "$OUT"

for FNAME in "CAM 1.mp4" "CAM 2.mp4" "CAM 3.mp4" "CAM 4.mp4" "CAM 5.mp4"; do
  CLIP_PATH="$CLIPS_DIR/$FNAME"
  CAM="${CLIP_CAM[$FNAME]}"
  START="${CLIP_START[$FNAME]}"
  if [ -f "$CLIP_PATH" ]; then
    echo "Processing $FNAME as $CAM from $START..."
    python pipeline/detect.py \
      --clip "$CLIP_PATH" \
      --camera "$CAM" \
      --clip-start "$START" \
      --out "$OUT" \
      --model yolov8n.pt \
      --every 5
  else
    echo "[WARN] Clip not found: $CLIP_PATH — skipping"
  fi
done

echo ""
echo "Done. Events written to $OUT"
echo "Total events: $(wc -l < $OUT)"

# Now ingest into the API
echo "Ingesting events into API..."
python pipeline/ingest_to_api.py --events "$OUT" --api-url "http://localhost:8000"
