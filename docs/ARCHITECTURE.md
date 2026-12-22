# Architecture

- `bazarr-postprocess/gst_enqueue.sh` runs inside Bazarr as a self-contained
  Bash + stdlib-Python producer. Do not add network calls or dependencies there;
  keep its queue JSON compatible with `gst_worker/queue.py`.
- `worker.py` composes the process through `RuntimeContext`; the HTTP adapter
  mutates the queue only through `ConsoleActions`.
- Queue transitions and retry/quota decisions live in `gst_worker/queue.py` and
  `gst_worker/queue_policy.py`. Keep policy pure and filesystem moves in
  `JobQueue`.
- Translation work files, checkpoints, and publication belong to
  `gst_worker/translation.py` behind `TranslationAttempt`; a checkpoint is only
  resumable when partial output exists.
- `static/` is a dependency-free native ES-module console that calls only the
  worker's own API.
