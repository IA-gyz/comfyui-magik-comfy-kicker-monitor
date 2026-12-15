# Magik Comfy Kicker Monitor

Extract this folder into ComfyUI/custom_nodes/ and restart ComfyUI.
This pack registers **no workflow nodes**; it installs a passive monitor into the
ComfyUI server at startup (no extra listening port, no polling).

It wraps `PromptExecutor` and the server's message delivery to record every prompt's
lifecycle (`execution_start`, `executed`, `execution_cached`, success/error/interrupted,
queue counts) in an in-memory ledger, and collects the output files each run produced.
Output files are captured during execution with a Python audit hook that watches
write-opens and renames (text, image, video, audio and `.safetensors` extensions);
temp-directory previews are excluded. Monitoring failures are logged and never
interrupt execution.

- `GET /comfy-kicker/monitor?since=<seq>[&session=<id>][&summary=1]` — JSON snapshot:
  active runs with elapsed time, completed runs (up to 9999, kept newest) with output
  file names and paths, finished-batch count, queue and pending counts. `since`
  returns only newer changes; a changed `session` id signals a server restart.
  Since 1.1 the snapshot also carries, per run: `error` (node id/type and a 400-char
  exception summary for failed/interrupted runs), `cached` (cached-node count),
  `nodes_done`/`nodes_total` (graph progress), `file_sizes` and `file_urls`
  (ComfyUI `/view` URLs for files under the output directory). All are additive;
  older clients ignore them.
- `POST /comfy-kicker/clear-queue` — drops the pending queue (currently running jobs
  are kept) and returns `{"removed": N, "prompt_ids": [...]}` (ids capped at 50);
  responds 501 if the queue implementation does not support counted clearing.
- `POST /comfy-kicker/output-folders` with `{"directories": [...]}` — optional
  event-based folder tracking (watchdog) for save nodes that report no filename
  descriptors; files closed/renamed into those folders are attributed to the matching
  run by its time window.
- All state is in-memory only and lost on restart; nothing is written to disk.
- Idempotent on reload: hooks are installed only once per server process.

Depends on `watchdog` (imported only when folder tracking is configured).
