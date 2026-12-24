"""Camera vision bridge between the native HandMouse helper and the Ultron HUD.

The helper (HandMouse.app launched with ``--ultron``) reports what it sees over
loopback HTTP. The HUD polls this module for the current hand state, discrete
gesture events and a shared "camera on" switch. Everything stays on 127.0.0.1.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

_LOCK = threading.Lock()
_NOTABLE = {"wave", "thumbs_up", "thumbs_down", "fist"}
_HUD_LIVENESS_SECONDS = 15.0
_HELPER_LIVENESS_SECONDS = 2.5

_state: Dict[str, Any] = {
    "enabled": False,
    "hand_detected": False,
    "gesture": "none",
    "motion": 0.0,
    "page_swipe": 0,
    "updated_at": 0.0,
    "last_hud_poll": 0.0,
    "last_error": "",
    "pose": {},
}
_events: Deque[Dict[str, Any]] = deque(maxlen=100)
_seq = 0
_last_gesture = "none"


def _app_path() -> Optional[Path]:
    candidates: List[Path] = []
    configured = os.environ.get("ULTRON_VISION_APP")
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.append(Path.home() / "Desktop" / "HandMouse.app")
    candidates.append(Path(__file__).resolve().parents[4] / "HandMouse" / "build" / "HandMouse.app")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _kill_existing_helper() -> None:
    """Stop a previous helper instance so the new one can own the camera."""
    try:
        subprocess.run(
            ["pkill", "-x", "HandMouse"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=3,
        )
        # Wait briefly so `open` starts a fresh instance with our arguments
        # instead of activating a still-dying one.
        for _ in range(25):
            check = subprocess.run(
                ["pgrep", "-x", "HandMouse"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=3,
            )
            if check.returncode != 0:
                break
            import time as _time

            _time.sleep(0.1)
    except Exception:
        pass


def _launch_helper(base_url: str) -> str:
    path = _app_path()
    if path is None:
        return "HandMouse.app پیدا نشد. اول اپ HandMouse را بساز یا روی دسکتاپ کپی کن."
    try:
        subprocess.Popen(
            [
                "open",
                "-g",
                "-n",
                "-a",
                str(path),
                "--args",
                "--ultron",
                "--server",
                base_url.rstrip("/"),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:  # pragma: no cover - platform/launch failure
        return f"اجرای HandMouse ممکن نشد: {exc}"
    return ""


def record(body: Dict[str, Any]) -> Dict[str, Any]:
    global _seq, _last_gesture
    with _LOCK:
        now = time.time()
        gesture = str(body.get("gesture", "none"))[:32] or "none"
        page_swipe = int(body.get("page_swipe", 0) or 0)
        _state["hand_detected"] = bool(body.get("hand_detected"))
        _state["gesture"] = gesture
        _state["motion"] = min(1.0, max(0.0, float(body.get("motion", 0.0) or 0.0)))
        _state["page_swipe"] = page_swipe
        pose = body.get("pose")
        _state["pose"] = pose if isinstance(pose, dict) else {}
        _state["updated_at"] = now

        if gesture != _last_gesture:
            if gesture in _NOTABLE:
                _seq += 1
                _events.append(
                    {
                        "seq": _seq,
                        "gesture": gesture,
                        "page_swipe": 0,
                        "at": now,
                    }
                )
            _last_gesture = gesture
        if page_swipe:
            _seq += 1
            _events.append(
                {
                    "seq": _seq,
                    "gesture": gesture,
                    "page_swipe": page_swipe,
                    "at": now,
                }
            )
        return {"ok": True, "seq": _seq}


def _state_payload(since_seq: int) -> Dict[str, Any]:
    now = time.time()
    fresh = now - float(_state["updated_at"]) < _HELPER_LIVENESS_SECONDS
    running = bool(_state["enabled"]) and fresh
    hand = bool(_state["hand_detected"]) if fresh and _state["enabled"] else False
    gesture = str(_state["gesture"]) if fresh and _state["enabled"] else "none"
    motion = float(_state["motion"]) if fresh and _state["enabled"] else 0.0
    page_swipe = int(_state["page_swipe"]) if (fresh and _state["enabled"]) else 0
    pose = _state["pose"] if (fresh and _state["enabled"]) else {}
    events = [dict(e) for e in _events if int(e["seq"]) > int(since_seq)]
    return {
        "enabled": bool(_state["enabled"]),
        "running": running,
        "hand_detected": hand,
        "gesture": gesture,
        "motion": motion,
        "page_swipe": page_swipe,
        "pose": pose,
        "seq": _seq,
        "events": events,
        "last_error": str(_state["last_error"]),
    }


def state(since_seq: int = 0) -> Dict[str, Any]:
    with _LOCK:
        _state["last_hud_poll"] = time.time()
        return _state_payload(since_seq)


def active() -> bool:
    with _LOCK:
        return bool(_state["enabled"]) and (
            time.time() - float(_state["last_hud_poll"]) < _HUD_LIVENESS_SECONDS
        )


def set_enabled(enabled: bool, base_url: str) -> Dict[str, Any]:
    global _seq, _last_gesture
    launch_error = ""
    should_launch = False

    with _LOCK:
        now = time.time()
        was_enabled = bool(_state["enabled"])
        _state["enabled"] = bool(enabled)
        _state["last_hud_poll"] = now
        if enabled:
            _state["last_error"] = ""
            fresh = now - float(_state["updated_at"]) < _HELPER_LIVENESS_SECONDS
            should_launch = not fresh
            if not was_enabled or should_launch:
                _events.clear()
                _seq = 0
                _last_gesture = "none"
                _state.update(
                    hand_detected=False,
                    gesture="none",
                    motion=0.0,
                    page_swipe=0,
                    pose={},
                    updated_at=0.0,
                )
        else:
            _state["last_error"] = ""
            _events.clear()
            _seq = 0
            _last_gesture = "none"

    if should_launch:
        _kill_existing_helper()
        launch_error = _launch_helper(base_url)

    with _LOCK:
        if launch_error:
            _state["last_error"] = launch_error
            _state["enabled"] = False
        _state["last_hud_poll"] = time.time()
        return _state_payload(0)
