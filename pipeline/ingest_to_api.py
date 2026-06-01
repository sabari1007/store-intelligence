#!/usr/bin/env python3
"""
ingest_to_api.py — Reads events.jsonl and POSTs to /events/ingest in batches of 500.
Used after detect.py to feed the API.
"""
import argparse
import json
import requests
import sys
import time

BATCH_SIZE = 500

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", default="data/events.jsonl")
    parser.add_argument("--api-url", default="http://localhost:8000")
    args = parser.parse_args()

    with open(args.events) as f:
        events = [json.loads(l) for l in f if l.strip()]

    print(f"[INFO] Ingesting {len(events)} events in batches of {BATCH_SIZE}...")

    ok = 0
    errors = 0
    for i in range(0, len(events), BATCH_SIZE):
        batch = events[i:i+BATCH_SIZE]
        try:
            resp = requests.post(
                f"{args.api_url}/events/ingest",
                json={"events": batch},
                timeout=30
            )
            if resp.status_code == 200:
                result = resp.json()
                ok += result.get("accepted", 0)
                errors += result.get("rejected", 0)
            else:
                print(f"[WARN] Batch {i//BATCH_SIZE+1}: HTTP {resp.status_code}: {resp.text[:200]}")
                errors += len(batch)
        except Exception as e:
            print(f"[ERROR] Batch {i//BATCH_SIZE+1}: {e}")
            errors += len(batch)
        time.sleep(0.05)

    print(f"[INFO] Ingest complete: {ok} accepted, {errors} errors")


if __name__ == "__main__":
    main()
