#!/usr/bin/env bash
set -euo pipefail

VIDEO_PATH="${1:-}"
SUBTITLE_PATH="${2:-}"
LANGUAGE="${3:-}"
PROVIDER="${4:-}"
QUEUE_DIR="${GST_QUEUE_DIR:-/config/postprocess/queue}"
TARGETS_FILE="${GST_TARGETS_FILE:-/config/postprocess/targets.json}"

mkdir -p "$QUEUE_DIR/pending" "$QUEUE_DIR/processing" "$QUEUE_DIR/done" "$QUEUE_DIR/failed"

provider_lc="$(printf '%s' "$PROVIDER" | tr '[:upper:]' '[:lower:]')"
language_lc="$(printf '%s' "$LANGUAGE" | cut -d: -f1 | tr '[:upper:]' '[:lower:]')"

if [ "$provider_lc" != "embeddedsubtitles" ]; then
  echo "skip: provider=$PROVIDER"
  exit 0
fi

export VIDEO_PATH SUBTITLE_PATH LANGUAGE PROVIDER QUEUE_DIR TARGETS_FILE
# The media IDs go to Python as arguments: their position depends on the Bazarr version.
python3 - "${@:5}" <<'PY'
import json
import os
import pathlib
import hashlib
import re
import sys
import time

# Bazarr 1.6+ runs the command without a shell and drops placeholders that are
# empty, so a movie (no series ID) arrives as "<radarr id>" alone and a trailing
# "2>&1" arrives as a literal argument. Older Bazarr passed "" "<radarr id>".
media_args = list(sys.argv[1:])
while media_args and re.fullmatch(r"\d*>>?&?\d*", media_args[-1]):
    media_args.pop()
if len(media_args) >= 2:
    series_id, media_id = media_args[0], media_args[1]
elif media_args:
    series_id, media_id = "", media_args[0]
else:
    series_id, media_id = "", ""
media_type = "series" if series_id else "movie"

queue = pathlib.Path(os.environ["QUEUE_DIR"])
try:
    pause = json.loads((queue / "provider-pause.json").read_text(encoding="utf-8"))
    if pause.get("reason") == "daily-quota" and float(pause.get("retry_at") or 0) > time.time():
        print("skip: daily Gemini quota exhausted; queue admission paused")
        raise SystemExit(0)
except (OSError, TypeError, ValueError):
    pass

targets_file = pathlib.Path(os.environ["TARGETS_FILE"])
subtitle_path = os.environ["SUBTITLE_PATH"]
source_code = os.environ["LANGUAGE"].split(":", 1)[0].strip().lower()

if targets_file.exists():
    config = json.loads(targets_file.read_text(encoding="utf-8"))
else:
    config = {
        "source_languages": [{"code": "en", "language": "English", "enabled": True}],
        "target_languages": [{"code": "zh", "language": "Simplified Chinese", "enabled": True}],
    }

if not isinstance(config, dict):
    raise SystemExit("targets.json must contain source_languages and target_languages in an object")
sources = config.get("source_languages") or [{"code": "en", "language": "English", "enabled": True}]
targets = config.get("target_languages") or [{"code": "zh", "language": "Simplified Chinese", "enabled": True}]

def enabled(items):
    for item in items:
        if not isinstance(item, dict) or item.get("enabled", True) is False:
            continue
        code = str(item.get("code") or item.get("code2") or "").strip()
        language = str(item.get("language") or item.get("name") or "").strip()
        if code and language:
            yield {"code": code, "language": language}

source = None
for candidate in enabled(sources):
    if candidate["code"].lower() == source_code:
        source = candidate
        break

if source is None:
    print(f"skip: source_language={os.environ['LANGUAGE']}")
    raise SystemExit(0)

def output_path_for(code):
    if not subtitle_path.lower().endswith(".srt"):
        return f"{subtitle_path}.{code}.srt"
    prefix = subtitle_path[:-4]
    parts = prefix.split(".")
    for idx in range(len(parts) - 1, -1, -1):
        if parts[idx].lower() == source["code"].lower():
            parts[idx] = code
            return ".".join(parts) + ".srt"
    return f"{prefix}.{code}.srt"

created = []
for target in enabled(targets):
    code = target["code"]
    language = target["language"]
    if code.lower() == source["code"].lower():
        continue
    output_path = output_path_for(code)
    if pathlib.Path(output_path).exists():
        continue
    job_id = hashlib.sha1(f"{subtitle_path}|{output_path}|{code}".encode("utf-8")).hexdigest()
    pending = queue / "pending" / f"{job_id}.json"
    processing = queue / "processing" / f"{job_id}.json"
    if pending.exists() or processing.exists() or (queue / "deferred" / pending.name).exists():
        continue
    tmp = pending.with_name(f".{job_id}.tmp")
    job = {
        "job_id": job_id,
        "created_at": int(time.time()),
        "video_path": os.environ["VIDEO_PATH"],
        "subtitle_path": subtitle_path,
        "output_path": output_path,
        "language": os.environ["LANGUAGE"],
        "source_code": source["code"],
        "source_language": source["language"],
        "target_code": code,
        "target_language": language,
        "provider": os.environ["PROVIDER"],
        "series_id": series_id,
        "media_id": media_id,
        "media_type": media_type,
    }
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pending)
    created.append(job_id)

if created:
    print("queued: " + ",".join(created))
else:
    print("skip: no target jobs created")
PY
