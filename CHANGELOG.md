# 2026-12-17
- Fixed translated jobs being marked failed when Bazarr was slow or unreachable
  during the rescan after a translation. The rescan now waits up to 180 seconds,
  and a failure is logged as a warning because the subtitle is already written.
- Renamed the project to Gstarr. The image, container, Compose service, and
  default state directory are now `ghcr.io/kingzleshe/gstarr`, `gstarr`, and
  `/opt/docker/gstarr`. Queue files, `GST_*` variables, and the enqueue script
  are unchanged. Backups created under the old name cannot be imported. See
  "Upgrading from the old name" in the README before updating.

# 2026-12-11
- Changed the default model to `gemini-3.8-flash` and the default fallback
  model to `gemini-3.5-flash-lite`, since `gemini-4-hydrogen` often returns
  `503` under high demand. New defaults also use thinking level `low` and
  streamed responses. Saved settings keep their chosen values.
- Left temperature, top P, and top K empty by default so the model's own
  defaults apply.
- Removed the thinking budget setting; it only applied to Gemini 2.5 models.
  A saved `gst_thinking_budget` is ignored and dropped on the next save.

# 2026-12-10
- Changed the default model to `gemini-4-hydrogen`, the Gemini 4 model on the
  free tier, and the default fallback model to `gemini-3.8-flash`. Saved
  settings keep their chosen models; a fallback set to `None` stays disabled.
- Refreshed the bundled model list used when the Gemini model API is
  unreachable, dropping shut-down 1.5 and 2.0 models.

# 2026-09-07
- Centralized queue lifecycle transitions, recovery, retry metadata, quota
  admission, and error-file cleanup in the queue module; the worker supplies
  the translation execution callback.
- Unified translator checkpoint and partial-output handling for execution and
  queue progress snapshots. Added lifecycle and producer-protocol coverage.
- Added log level and text filters, live refresh, follow-latest, collapsible
  error details, filtered download, and explicit current-log clearing.
- Centralized logging in `gst_worker/logs.py` with UTC timestamps, bounded
  reads, rotation, and structured log API responses.
- Removed obsolete single-language helpers and worker re-exports; tests now import
  domain modules directly. Removed legacy batch-profile migration and log API
  `lines` / local-timestamp compatibility. Explicit batch sizes are preserved.
- Removed array-form `targets.json` support; use the object format containing
  `source_languages` and `target_languages`.
- Added subtitle and language context, elapsed time, and readable retry times
  to worker job logs.

# 2026-08-17
- Classified Gemini daily quota and provider-unavailable failures instead of
  treating every `gst` exit 130 as a subtitle-content retry.
- Added deferred queue retries for `503` responses and a persisted 24-hour
  circuit breaker for daily quota exhaustion.
- Changed translation batches to two levels, `500` and `300`, while retaining
  `gemini-flash-latest` as the default model.

# 2026-07-23
- Fixed the dependency constraint test so compatible Dependabot 3.x update PRs
  do not fail CI when the minimum version changes.

# 2026-07-21
- Migrated dependency management from `requirements.txt` and pip to
  `pyproject.toml`, uv, and a reproducible `uv.lock`.
- Upgraded gemini-srt-translator to 3.6.1.
- Added a manual upstream dependency update script.
- Added daily Dependabot dependency update pull requests.
- Added CI checks for the locked environment, test suite, Python compilation,
  and the upstream `gst` CLI.

# 2026-07-01
- Upgraded gemini-srt-translator to 3.5.9 for improved upstream FFmpeg handling
  and correct interrupted-translation exit codes.

# 2026-06-24
- Upgraded gemini-srt-translator to 3.5.8 for upstream package upgrade fixes.

# 2026-06-23
- Added the Docker sidecar worker and Bazarr post-processing enqueue script.
- Added the web console for status, wanted items, local scans, queue, settings,
  logs, backups, and connection tests.
- Added multi-source and multi-target language support using Bazarr's language
  API.
- Added scheduled backups every 7 days with 30-day retention.
- Added secret masking and connection tests for Bazarr, Gemini, and TMDB.
- Added the Gemini model selector and gemini-srt-translator CLI settings.
- Added gemini-srt-translator 3.5.7 token report support.
- Added recommended translation tuning defaults and a configurable 10-minute
  queue settle window.
- Added optional TMDB translation context and Bazarr scan refreshes.
- Added the optional FFmpeg Docker build flag; FFmpeg is disabled by default
  because Bazarr performs subtitle extraction.
- Added project documentation, MIT license, contribution guide, and security
  notes.
- Split backend helpers into modules for config, subtitle paths, queue, Bazarr
  API, TMDB descriptions, translation execution, backups, and HTTP handling.
- Removed the unused Token Stats setting from the web console and translation
  command.
- Fixed the Docker web port mapping to consistently use `6789:6789`.
