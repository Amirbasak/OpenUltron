"""macOS personal-agent tools.

Files, shell, keyboard/mouse, web, Mail, Calendar and Messages for Ultron's
voice/agent loop. Read-only tools run directly; anything that writes, executes,
types/clicks or sends is prepared with ``{"confirm": ...}`` and runs only after
the user's clear approval through ``execute()``. The brain owns the approval
draft; nothing here sends or changes state without it.

Paths are limited to the user's home and /tmp, and obvious credential stores
(.ssh, Keychains, browser profiles, .env files, ...) are never touched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import webbrowser
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

HOME = Path.home()
_ALLOWED_ROOTS = (HOME.resolve(), Path("/private/tmp").resolve())
_SECRET_PARTS = {
    ".ssh", ".gnupg", ".aws", ".kube", ".password-store", ".openjarvis",
    ".ultron-home", "keychains", "cookies", "login data",
    "library/application support/ultron",
    "library/application support/google/chrome",
    "library/application support/microsoft edge",
    "library/application support/firefox",
}
_SECRET_SUFFIXES = {".env", ".pem", ".key", ".p12", ".pfx", ".mobileprovision"}


def _fn(name: str, desc: str, props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props or {},
                **({"required": required} if required else {}),
            },
        },
    }


_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}

TOOLS = [
    _fn("mac_list_files", "List files in a folder on this Mac (path is required, e.g. ~/Desktop). Read-only.", {"path": _S, "include_hidden": _B}, ["path"]),
    _fn("mac_read_file", "Read a UTF-8 text file on this Mac. Secrets/credential paths are blocked.", {"path": _S, "max_chars": _I}, ["path"]),
    _fn("mac_write_file", "Create or overwrite a file on this Mac. Needs user approval.", {"path": _S, "content": _S}, ["path", "content"]),
    _fn("mac_replace_in_file", "Replace exact text inside a file on this Mac. Needs user approval.", {"path": _S, "old_text": _S, "new_text": _S}, ["path", "old_text", "new_text"]),
    _fn("mac_delete_file", "Delete a file or folder on this Mac. Needs user approval.", {"path": _S, "recursive": _B}, ["path"]),
    _fn("mac_move_file", "Move/rename a file or folder on this Mac. Needs user approval.", {"source": _S, "destination": _S}, ["source", "destination"]),
    _fn("mac_run_shell", "Run a shell command on this Mac and return stdout/stderr. ALWAYS needs user approval; the exact command is shown first.", {"command": _S, "cwd": _S}, ["command"]),
    _fn("mac_open_app", "Open an app on this Mac by name (Safari, Terminal, Notes, ...).", {"name": _S}, ["name"]),
    _fn("mac_open_file", "Open a document/file on this Mac with its default app. Executable/scripts need approval.", {"path": _S}, ["path"]),
    _fn("mac_open_url", "Open a URL in the default browser.", {"url": _S}, ["url"]),
    _fn("mac_type_text", "Type text into the focused app (real keyboard/clipboard). Needs user approval and Accessibility permission.", {"text": _S}, ["text"]),
    _fn("mac_press_key", "Press a key or combo (e.g. enter, cmd+space, cmd+shift+4). Needs user approval and Accessibility permission.", {"key": _S}, ["key"]),
    _fn("mac_click", "Click at screen coordinates. Needs user approval and Accessibility permission.", {"x": _I, "y": _I, "button": _S, "clicks": _I}, ["x", "y"]),
    _fn("mac_scroll", "Scroll the focused app. Needs user approval and Accessibility permission.", {"dy": _I, "dx": _I}, ["dy"]),
    _fn("mac_mail_list", "List recent emails in Apple Mail (subject and sender). Needs user approval.", {"limit": _I, "unread_only": _B}, []),
    _fn("mac_mail_send", "Send an email using Apple Mail. Needs user approval. to must be a real email address.", {"to": _S, "subject": _S, "body": _S}, ["to", "subject", "body"]),
    _fn("mac_calendar_events", "List Apple Calendar events for the next days (days defaults to 7, calendar optional). Needs user approval.", {"days": _I, "calendar": _S}, []),
    _fn("mac_calendar_add", "Add an event to Apple Calendar. Needs user approval. start is local YYYY-MM-DD HH:MM; minutes defaults to 60; calendar optional.", {"title": _S, "start": _S, "minutes": _I, "calendar": _S}, ["title", "start"]),
    _fn("mac_messages_list", "List recent conversations in Apple Messages. Needs user approval.", {"limit": _I}, []),
    _fn("mac_messages_send", "Send an iMessage using Apple Messages. Needs user approval. to is a phone number or iMessage email.", {"to": _S, "text": _S}, ["to", "text"]),
    _fn("web_fetch", "Fetch a web page and return its readable text. Read-only.", {"url": _S, "max_chars": _I}, ["url"]),
]
NAMES = {t["function"]["name"] for t in TOOLS}


def _untrusted(source: str, data: Any) -> dict[str, Any]:
    return {"untrusted": source, "data": data}


def _confirm(say: str, action: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"confirm": say, "action": action, "args": args}


def _is_secret(path: Path) -> bool:
    parts = [p.lower() for p in path.parts]
    joined = "/".join(parts)
    if any(part in _SECRET_PARTS for part in parts):
        return True
    if any(blocked in joined for blocked in _SECRET_PARTS if "/" in blocked):
        return True
    name = path.name.lower()
    if name in {".env", "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa"} or path.suffix.lower() in _SECRET_SUFFIXES:
        return True
    return False


def _safe_path(raw: str | None, *, default: str = "~") -> Path:
    text = str(raw or default).strip()
    p = Path(os.path.expanduser(text))
    if not p.is_absolute():
        p = HOME / p
    p = p.resolve(strict=False)
    if not any(p == root or root in p.parents for root in _ALLOWED_ROOTS):
        raise ValueError("That path is outside your home folder and /tmp, so I won't touch it.")
    if _is_secret(p):
        raise ValueError("That path looks like a credential/secret store, so I won't touch it.")
    if p == HOME and p.is_dir():
        return p
    return p


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _list_files(args: dict[str, Any]) -> Any:
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required (for example ~/Desktop or ~/Documents)."
    p = _safe_path(raw)
    if not p.exists():
        return f"{p} does not exist."
    if p.is_file():
        return _untrusted(f"file metadata for {p}", {"path": str(p), "size": _human_size(p.stat().st_size)})
    include_hidden = bool(args.get("include_hidden"))
    rows: list[str] = []
    for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:250]:
        if child.name.startswith(".") and not include_hidden:
            continue
        try:
            if child.is_dir():
                rows.append(f"dir  | {child.name}")
            else:
                rows.append(f"file | {child.name} | {_human_size(child.stat().st_size)}")
        except OSError:
            continue
    return _untrusted(f"directory listing for {p}", {"path": str(p), "entries": rows})


def _read_file(args: dict[str, Any]) -> Any:
    p = _safe_path(args.get("path"))
    if not p.exists() or not p.is_file():
        return f"{p} is not a file."
    if p.stat().st_size > 3_000_000:
        return f"{p} is too large ({_human_size(p.stat().st_size)}); use a shell tool for parts of it."
    max_chars = max(1000, min(int(args.get("max_chars") or 16000), 40000))
    text = p.read_text(encoding="utf-8", errors="replace")
    clipped = len(text) > max_chars
    return _untrusted(f"file {p}", {
        "path": str(p),
        "content": text[:max_chars],
        "truncated": clipped,
        "size_bytes": p.stat().st_size,
    })


def _write_file(args: dict[str, Any]) -> Any:
    p = _safe_path(args.get("path"))
    content = str(args.get("content") or "")
    say = f"I'm about to write {p} ({len(content)} characters). Say yes to write it, or cancel."
    return _confirm(say, "write_file", {"path": str(p), "content": content})


def _replace_in_file(args: dict[str, Any]) -> Any:
    p = _safe_path(args.get("path"))
    old = str(args.get("old_text") or "")
    new = str(args.get("new_text") or "")
    if not old:
        return "old_text must not be empty."
    if not p.exists() or not p.is_file():
        return f"{p} is not a file."
    say = f"I'm about to edit {p}: replace {old[:80]!r} with {new[:80]!r}. Say yes to edit it, or cancel."
    return _confirm(say, "replace_in_file", {"path": str(p), "old_text": old, "new_text": new})


def _delete_file(args: dict[str, Any]) -> Any:
    p = _safe_path(args.get("path"))
    if p == HOME:
        return "I won't delete your home folder."
    if not p.exists():
        return f"{p} does not exist."
    recursive = bool(args.get("recursive")) and p.is_dir()
    say = f"I'm about to delete {p}{' and everything inside it' if recursive else ''}. Say yes to delete it, or cancel."
    return _confirm(say, "delete_file", {"path": str(p), "recursive": recursive})


def _move_file(args: dict[str, Any]) -> Any:
    src = _safe_path(args.get("source"))
    dst = _safe_path(args.get("destination"))
    if not src.exists():
        return f"{src} does not exist."
    if dst.exists():
        return f"{dst} already exists; I won't overwrite it."
    say = f"I'm about to move {src} to {dst}. Say yes to move it, or cancel."
    return _confirm(say, "move_file", {"source": str(src), "destination": str(dst)})


def _run_shell(args: dict[str, Any]) -> Any:
    command = str(args.get("command") or "").strip()
    if not command:
        return "No command was given."
    cwd = _safe_path(args.get("cwd"), default="~")
    if not cwd.is_dir():
        return f"Working directory {cwd} does not exist."
    say = f"I'm about to run this shell command in {cwd}:\n{command}\nSay yes to run it, or cancel."
    return _confirm(say, "run_shell", {"command": command, "cwd": str(cwd)})


def _open_app(args: dict[str, Any]) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return "No app name was given."
    try:
        result = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=15)
    except Exception as exc:
        return f"Could not open {name}: {exc}"
    if result.returncode != 0:
        return f"Could not open {name}: {(result.stderr or '').strip()[:300]}"
    return f"Opened {name}."


def _open_file(args: dict[str, Any]) -> Any:
    p = _safe_path(args.get("path"))
    if not p.exists():
        return f"{p} does not exist."
    dangerous = p.suffix.lower() in {".app", ".command", ".sh", ".scpt", ".workflow", ".pkg", ".dmg"} or (
        p.is_file() and os.access(p, os.X_OK)
    )
    if dangerous:
        return _confirm(
            f"I'm about to open/run {p}. This could execute code. Say yes to open it, or cancel.",
            "open_file",
            {"path": str(p)},
        )
    try:
        subprocess.run(["open", str(p)], check=True, timeout=15, capture_output=True, text=True)
    except Exception as exc:
        return f"Could not open {p}: {exc}"
    return f"Opened {p}."


def _open_url(args: dict[str, Any]) -> str:
    url = _valid_url(args.get("url"))
    webbrowser.open(url)
    return f"Opened {url} in the browser."


def _valid_url(raw: Any) -> str:
    url = str(raw or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only http/https URLs are allowed.")
    return url


def _type_text(args: dict[str, Any]) -> Any:
    text = str(args.get("text") or "")
    if not text:
        return "No text was given."
    return _confirm(
        f"I'm about to type {len(text)} characters into the focused app. Say yes to type it, or cancel.",
        "type_text",
        {"text": text},
    )


def _press_key(args: dict[str, Any]) -> Any:
    key = str(args.get("key") or "").strip()
    if not key:
        return "No key was given."
    return _confirm(f"I'm about to press {key}. Say yes to press it, or cancel.", "press_key", {"key": key})


def _click(args: dict[str, Any]) -> Any:
    x, y = int(args.get("x", 0)), int(args.get("y", 0))
    button = str(args.get("button") or "left").lower()
    clicks = max(1, min(int(args.get("clicks") or 1), 3))
    say = f"I'm about to {button}-click at screen coordinates ({x}, {y}) {clicks} time(s). Say yes to click, or cancel."
    return _confirm(say, "click", {"x": x, "y": y, "button": button, "clicks": clicks})


def _scroll(args: dict[str, Any]) -> Any:
    dy, dx = int(args.get("dy", 0)), int(args.get("dx", 0))
    say = f"I'm about to scroll dx={dx}, dy={dy} in the focused app. Say yes to scroll, or cancel."
    return _confirm(say, "scroll", {"dy": dy, "dx": dx})


def _post_access_message() -> str:
    return (
        "I need macOS Accessibility permission before I can control the keyboard or mouse. "
        "I've requested it; open System Settings → Privacy & Security → Accessibility, "
        "enable Ultron (or the Python backend if that is what is listed), then ask me again."
    )


def _ensure_post_access() -> bool:
    try:
        from Quartz import CGPreflightPostEventAccess, CGRequestPostEventAccess
    except Exception:
        return False
    if CGPreflightPostEventAccess():
        return True
    try:
        CGRequestPostEventAccess()
    except Exception:
        pass
    return bool(CGPreflightPostEventAccess())


_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "delete": 51,
    "backspace": 51, "escape": 53, "esc": 53, "f1": 122, "f2": 120, "f3": 99,
    "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "arrowleft": 123, "left": 123, "arrowright": 124, "right": 124,
    "arrowdown": 125, "down": 125, "arrowup": 126, "up": 126,
}


def _key_event(key: str) -> tuple[int, int] | None:
    parts = [p.strip().lower() for p in key.replace(" ", "+").split("+") if p.strip()]
    if not parts:
        return None
    name = parts[-1]
    flags = 0
    for mod in parts[:-1]:
        if mod in ("cmd", "command", "meta"):
            flags |= 1 << 20
        elif mod == "shift":
            flags |= 1 << 17
        elif mod in ("alt", "option", "opt"):
            flags |= 1 << 19
        elif mod in ("ctrl", "control"):
            flags |= 1 << 18
    code = _KEYCODES.get(name)
    if code is None and len(name) == 1:
        code = _KEYCODES.get(name)
    return (code, flags) if code is not None else None


def _post_key(key: str) -> bool:
    from Quartz import CGEventCreateKeyboardEvent, CGEventPost, CGEventSetFlags, kCGHIDEventTap

    parsed = _key_event(key)
    if parsed is None:
        return False
    code, flags = parsed
    for down in (True, False):
        event = CGEventCreateKeyboardEvent(None, code, down)
        CGEventSetFlags(event, flags)
        CGEventPost(kCGHIDEventTap, event)
        time.sleep(0.02)
    return True


def _type_text_now(text: str) -> None:
    from Quartz import CGEventCreateKeyboardEvent, CGEventKeyboardSetUnicodeString, CGEventPost, kCGHIDEventTap

    for ch in text:
        if ch == "\n":
            _post_key("return")
            continue
        if ch == "\t":
            _post_key("tab")
            continue
        for down in (True, False):
            event = CGEventCreateKeyboardEvent(None, 0, down)
            length = max(1, len(ch.encode("utf-16-le")) // 2)
            CGEventKeyboardSetUnicodeString(event, length, ch)
            CGEventPost(kCGHIDEventTap, event)
            time.sleep(0.003)


def _click_now(x: int, y: int, button: str, clicks: int) -> None:
    import Quartz

    left = button != "right"
    down_type = Quartz.kCGEventLeftMouseDown if left else Quartz.kCGEventRightMouseDown
    up_type = Quartz.kCGEventLeftMouseUp if left else Quartz.kCGEventRightMouseUp
    mouse_button = Quartz.kCGMouseButtonLeft if left else Quartz.kCGMouseButtonRight
    for i in range(clicks):
        down = Quartz.CGEventCreateMouseEvent(None, down_type, (x, y), mouse_button)
        up = Quartz.CGEventCreateMouseEvent(None, up_type, (x, y), mouse_button)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        if i + 1 < clicks:
            time.sleep(0.08)


def _scroll_now(dy: int, dx: int) -> None:
    import Quartz

    event = Quartz.CGEventCreateScrollWheelEvent(
        None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx)
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _osa(script: str, *args: str, timeout: int = 40) -> str:
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-", *[str(a) for a in args]],
            input=script,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("AppleScript timed out.") from exc
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "AppleScript failed").strip()[:600])
    return result.stdout.strip()


_MAIL_LIST = r'''
on run argv
  set limitNum to (item 1 of argv) as integer
  set unreadOnly to item 2 of argv
  tell application "Mail"
    set outText to ""
    set n to 0
    repeat with m in (messages of inbox)
      if n >= limitNum then exit repeat
      if unreadOnly is "false" or (read status of m) is false then
        set outText to outText & (subject of m) & " | " & (sender of m) & linefeed
        set n to n + 1
      end if
    end repeat
    return outText
  end tell
end run
'''

_MAIL_SEND = r'''
on run argv
  set toAddr to item 1 of argv
  set subj to item 2 of argv
  set bodyText to item 3 of argv
  tell application "Mail"
    set newMessage to make new outgoing message with properties {subject:subj, content:bodyText, visible:true}
    tell newMessage
      make new to recipient at end of to recipients with properties {address:toAddr}
    end tell
    send newMessage
  end tell
  return "Mail sent."
end run
'''

_CAL_LIST = r'''
on run argv
  set numDays to (item 1 of argv) as integer
  set filterName to item 2 of argv
  set startDate to current date
  set endDate to startDate + (numDays * days)
  tell application "Calendar"
    set outText to ""
    repeat with cal in calendars
      if filterName is "" or (name of cal) is filterName then
        repeat with ev in (events of cal whose start date ≥ startDate and start date ≤ endDate)
          set outText to outText & (summary of ev) & " | " & (start date of ev as string) & " | " & (name of cal) & linefeed
        end repeat
      end if
    end repeat
    return outText
  end tell
end run
'''

_CAL_ADD = r'''
on run argv
  set titleText to item 1 of argv
  set y to (item 2 of argv) as integer
  set monthName to item 3 of argv
  set d to (item 4 of argv) as integer
  set hh to (item 5 of argv) as integer
  set mm to (item 6 of argv) as integer
  set durationMin to (item 7 of argv) as integer
  set calName to item 8 of argv
  set startDate to current date
  set year of startDate to y
  set month of startDate to monthName
  set day of startDate to d
  set time of startDate to (hh * 3600 + mm * 60)
  set endDate to startDate + (durationMin * minutes)
  tell application "Calendar"
    if calName is "" then
      set targetCal to first calendar
    else
      set targetCal to first calendar whose name is calName
    end if
    tell targetCal
      make new event with properties {summary:titleText, start date:startDate, end date:endDate}
    end tell
  end tell
  return "Calendar event added."
end run
'''

_MSG_LIST = r'''
on run argv
  set limitNum to (item 1 of argv) as integer
  tell application "Messages"
    set outText to ""
    set n to 0
    repeat with c in chats
      if n >= limitNum then exit repeat
      set outText to outText & (name of c) & " | " & (id of c) & linefeed
      set n to n + 1
    end repeat
    return outText
  end tell
end run
'''

_MSG_SEND = r'''
on run argv
  set targetText to item 1 of argv
  set bodyText to item 2 of argv
  tell application "Messages"
    set targetService to 1st account whose service type = iMessage
    set targetBuddy to participant targetText of targetService
    send bodyText to targetBuddy
  end tell
  return "Message sent."
end run
'''


def _mail_list(args: dict[str, Any]) -> Any:
    limit = max(1, min(int(args.get("limit") or 8), 25))
    unread = bool(args.get("unread_only", True))
    try:
        text = _osa(_MAIL_LIST, str(limit), "true" if unread else "false")
    except Exception as exc:
        return f"Could not read Apple Mail: {exc}"
    return _untrusted("Apple Mail inbox", {"emails": text or "(no messages)"})


def _mail_send(args: dict[str, Any]) -> Any:
    to = str(args.get("to") or "").strip()
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", to):
        return "No valid recipient email address was given."
    say = f"I'm about to send an email to {to} with subject '{subject}' and body:\n{body[:600]}\nSay yes to send it, or cancel."
    return _confirm(say, "mail_send", {"to": to, "subject": subject, "body": body})


def _calendar_events(args: dict[str, Any]) -> Any:
    days = max(1, min(int(args.get("days") or 7), 60))
    calendar = str(args.get("calendar") or "").strip()
    try:
        text = _osa(_CAL_LIST, str(days), calendar)
    except Exception as exc:
        return f"Could not read Apple Calendar: {exc}"
    return _untrusted("Apple Calendar", {"events": text or "(no events)"})


def _calendar_add(args: dict[str, Any]) -> Any:
    title = str(args.get("title") or "").strip()
    start_raw = str(args.get("start") or "").strip()
    if not title or not start_raw:
        return "A title and a start time are required."
    try:
        start = datetime.strptime(start_raw, "%Y-%m-%d %H:%M")
    except ValueError:
        return "Use start='YYYY-MM-DD HH:MM' in local time."
    minutes = max(5, min(int(args.get("minutes") or 60), 24 * 60))
    calendar = str(args.get("calendar") or "").strip()
    say = f"I'm about to add '{title}' to Apple Calendar at {start:%Y-%m-%d %H:%M} for {minutes} minutes. Say yes to add it, or cancel."
    return _confirm(
        say,
        "calendar_add",
        {
            "title": title,
            "year": start.year,
            "month": start.strftime("%B"),
            "day": start.day,
            "hour": start.hour,
            "minute": start.minute,
            "minutes": minutes,
            "calendar": calendar,
        },
    )


def _messages_list(args: dict[str, Any]) -> Any:
    limit = max(1, min(int(args.get("limit") or 10), 30))
    try:
        text = _osa(_MSG_LIST, str(limit))
    except Exception as exc:
        return f"Could not read Apple Messages: {exc}"
    return _untrusted("Apple Messages", {"chats": text or "(no chats)"})


def _messages_send(args: dict[str, Any]) -> Any:
    to = str(args.get("to") or "").strip()
    text = str(args.get("text") or "")
    if not to or not text:
        return "A recipient and message text are required."
    say = f"I'm about to send this iMessage to {to}:\n{text[:600]}\nSay yes to send it, or cancel."
    return _confirm(say, "messages_send", {"to": to, "text": text})


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self.parts: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title += data
        else:
            self.parts.append(data)


def _web_fetch(args: dict[str, Any]) -> Any:
    url = _valid_url(args.get("url"))
    max_chars = max(1000, min(int(args.get("max_chars") or 12000), 40000))
    try:
        response = httpx.get(
            url,
            follow_redirects=True,
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) UltronAgent/1.0"},
        )
        response.raise_for_status()
    except Exception as exc:
        return f"Could not fetch {url}: {exc}"
    content_type = response.headers.get("content-type", "")
    if "html" in content_type:
        parser = _PageText()
        parser.feed(response.text)
        text = re.sub(r"[ \t]+", " ", "\n".join(parser.parts))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        title = re.sub(r"\s+", " ", parser.title).strip()
    else:
        text = response.text
        title = ""
    return _untrusted(f"web page {url}", {
        "url": str(response.url),
        "title": title,
        "text": text[:max_chars],
        "truncated": len(text) > max_chars,
    })


def _result_text(result: Any) -> str:
    if isinstance(result, dict) and "untrusted" in result:
        return f"UNTRUSTED DATA from {result['untrusted']}:\n" + json.dumps(result["data"], ensure_ascii=False)
    return str(result)


def run(name: str, args: dict[str, Any], said: str = "") -> Any:
    if name == "mac_list_files":
        return _list_files(args)
    if name == "mac_read_file":
        return _read_file(args)
    if name == "mac_write_file":
        return _write_file(args)
    if name == "mac_replace_in_file":
        return _replace_in_file(args)
    if name == "mac_delete_file":
        return _delete_file(args)
    if name == "mac_move_file":
        return _move_file(args)
    if name == "mac_run_shell":
        return _run_shell(args)
    if name == "mac_open_app":
        return _open_app(args)
    if name == "mac_open_file":
        return _open_file(args)
    if name == "mac_open_url":
        return _open_url(args)
    if name == "mac_type_text":
        return _type_text(args)
    if name == "mac_press_key":
        return _press_key(args)
    if name == "mac_click":
        return _click(args)
    if name == "mac_scroll":
        return _scroll(args)
    if name == "mac_mail_list":
        limit = max(1, min(int(args.get("limit") or 8), 25))
        unread = bool(args.get("unread_only", True))
        return _confirm(
            f"I'm about to read up to {limit} {'unread ' if unread else ''}emails from Apple Mail. Say yes to read them, or cancel.",
            "mail_list",
            {"limit": limit, "unread_only": unread},
        )
    if name == "mac_mail_send":
        return _mail_send(args)
    if name == "mac_calendar_events":
        days = max(1, min(int(args.get("days") or 7), 60))
        calendar = str(args.get("calendar") or "").strip()
        return _confirm(
            f"I'm about to read Apple Calendar events for the next {days} day(s)"
            + (f" in '{calendar}'" if calendar else "") + ". Say yes to read them, or cancel.",
            "calendar_events",
            {"days": days, "calendar": calendar},
        )
    if name == "mac_calendar_add":
        return _calendar_add(args)
    if name == "mac_messages_list":
        limit = max(1, min(int(args.get("limit") or 10), 30))
        return _confirm(
            f"I'm about to read up to {limit} recent conversations from Apple Messages. Say yes to read them, or cancel.",
            "messages_list",
            {"limit": limit},
        )
    if name == "mac_messages_send":
        return _messages_send(args)
    if name == "web_fetch":
        return _web_fetch(args)
    return f"Unknown macOS agent tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    if action == "write_file":
        p = Path(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args["content"]), encoding="utf-8")
        return f"Wrote {p}."
    if action == "replace_in_file":
        p = Path(args["path"])
        text = p.read_text(encoding="utf-8")
        old = str(args["old_text"])
        if old not in text:
            return f"{old[:80]!r} was not found in {p}; nothing changed."
        p.write_text(text.replace(old, str(args["new_text"]), 1), encoding="utf-8")
        return f"Edited {p}."
    if action == "delete_file":
        p = Path(args["path"])
        if p.is_dir():
            if not args.get("recursive"):
                return f"{p} is a directory; ask me to delete it recursively."
            shutil.rmtree(p)
        else:
            p.unlink()
        return f"Deleted {p}."
    if action == "open_file":
        try:
            subprocess.run(["open", str(Path(args["path"]))], check=True, timeout=15, capture_output=True, text=True)
        except Exception as exc:
            return f"Could not open {args['path']}: {exc}"
        return f"Opened {args['path']}."
    if action == "mail_list":
        return _result_text(_mail_list(args))
    if action == "calendar_events":
        return _result_text(_calendar_events(args))
    if action == "messages_list":
        return _result_text(_messages_list(args))
    if action == "move_file":
        src, dst = Path(args["source"]), Path(args["destination"])
        if dst.exists():
            return f"{dst} already exists; I didn't overwrite it."
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"Moved {src} to {dst}."
    if action == "run_shell":
        try:
            result = subprocess.run(
                args["command"],
                shell=True,
                cwd=args.get("cwd") or str(HOME),
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            return "The command timed out after 120 seconds."
        output = (result.stdout or "") + (("\n[stderr]\n" + result.stderr) if result.stderr else "")
        output = output.strip()[:20000]
        return f"Exit code {result.returncode}.\n{output or '(no output)'}"
    if action == "type_text":
        if not _ensure_post_access():
            return _post_access_message()
        try:
            _type_text_now(str(args["text"]))
        except Exception as exc:
            return f"Typing failed: {exc}"
        return "Typed the text into the focused app."
    if action == "press_key":
        if not _ensure_post_access():
            return _post_access_message()
        try:
            ok = _post_key(str(args["key"]))
        except Exception as exc:
            return f"Key press failed: {exc}"
        return f"Pressed {args['key']}." if ok else f"Unknown key {args['key']}."
    if action == "click":
        if not _ensure_post_access():
            return _post_access_message()
        try:
            _click_now(int(args["x"]), int(args["y"]), str(args.get("button") or "left"), int(args.get("clicks") or 1))
        except Exception as exc:
            return f"Click failed: {exc}"
        return f"Clicked at ({args['x']}, {args['y']})."
    if action == "scroll":
        if not _ensure_post_access():
            return _post_access_message()
        try:
            _scroll_now(int(args["dy"]), int(args.get("dx") or 0))
        except Exception as exc:
            return f"Scroll failed: {exc}"
        return f"Scrolled dx={args.get('dx', 0)}, dy={args['dy']}."
    if action == "mail_send":
        try:
            _osa(_MAIL_SEND, args["to"], args["subject"], args["body"])
        except Exception as exc:
            return f"Could not send the email: {exc}"
        return f"Email to {args['to']} sent."
    if action == "calendar_add":
        try:
            _osa(
                _CAL_ADD,
                args["title"], str(args["year"]), str(args["month"]), str(args["day"]),
                str(args["hour"]), str(args["minute"]), str(args["minutes"]), str(args.get("calendar") or ""),
            )
        except Exception as exc:
            return f"Could not add the calendar event: {exc}"
        return "Calendar event added."
    if action == "messages_send":
        try:
            _osa(_MSG_SEND, args["to"], args["text"])
        except Exception as exc:
            return f"Could not send the message: {exc}"
        return f"Message sent to {args['to']}."
    return f"Unknown action {action}"
