# Project Rules

## Runtime and deployment

- Live service: `ssh root@192.168.1.1`, container `gstarr`, web port `6789`,
  host data `/opt/docker/gstarr`, host queue
  `/opt/docker/bazarr/postprocess/queue` mapped to `/queue`, Bazarr enqueue
  script `/opt/docker/bazarr/postprocess/gst_enqueue.sh`.
- Use SSH only for read-only checks when live state is needed; run SSH outside
  the sandbox when required.
- A code change does not authorize deployment. Do not build images locally or
  on the remote device. Deploy only when explicitly requested, from
  GitHub-built images.
- If explicitly asked to modify running container files, back up affected files
  first and explain that a normal restart preserves the changes while
  recreating the container from an image discards them.
- Reports must distinguish verified repository changes, completed GitHub image
  builds, and running-container updates.

## Verification

- Run the CI commands in `.github/workflows/ci.yml` with `uv`; tests use stdlib
  `unittest`, not pytest.
- Local console preview: `scripts/start-local.ps1 [-Demo] [-NoWorker]`.
- Upstream pin bump: `uv run python scripts/update_upstream.py`.
