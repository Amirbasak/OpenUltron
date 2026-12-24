# macOS setup notes

This checkout is running on macOS with a dedicated Ultron home at
`../.ultron-home` (set through `OPENJARVIS_HOME`), so it does not modify the
existing `~/.openjarvis` installation.

## Launchers

- `Start Ultron.command` — starts Ollama if needed, then the Ultron API and
  the Vite HUD (`http://127.0.0.1:5173/ultron`).
- `Stop Ultron.command` — stops the API daemon and the Vite frontend.

Both scripts export `OPENJARVIS_HOME`, `UV_CACHE_DIR`, and `UV_NO_SYNC=1`.

## Local source patches (needed on macOS)

1. `src/ultron/server/ultron_brain.py`
   - `desktop_control_enabled()` now returns `False` on non-Windows. The
     Windows-only `desktop_control` module executes `ctypes.windll` at import
     time and crashed every chat request on macOS.
   - `_local()` passes `"reasoning_effort": "none"` to Ollama. The default
     `qwen3.5:2b` is a thinking model; without this the token budget can be
     spent on hidden reasoning and the visible content comes back empty.

2. `../.ultron-home/config.toml` (outside this repo)
   - `speech.backend = "faster-whisper"`, `speech.model = "small"`,
     `speech.compute_type = "int8"`.
   - `security.profile = "personal"`.

## Optional pieces not installed

- The `voice` extra (Kokoro/Torch, ≈2 GB) was skipped to keep installation
  faster. Ultron's HUD voice uses Edge TTS (`ultron-desktop`), which is
  installed and tested. Install `voice` later with
  `UV_CACHE_DIR=.uv-cache uv sync --extra voice` if you want local Kokoro TTS.
- The desktop orb/tray and Windows PC-control tools are Windows-only; on macOS
  use the browser HUD. Wake-word/voice-id features that depend on the desktop
  orb are not available here.
- OmniRoute/cloud brain is not configured; chat falls back to the local Ollama
  model `qwen3.5:2b`.

If you update this checkout with `git pull`, re-apply the two patches above
unless upstream has already fixed them. Avoid `ultron self-update` for now, as
it may overwrite the local patches.
