"""Professional coding tools for the Ultron agent.

Project discovery, file search, line-numbered reads, small edits / unified
patches, test/build commands and Git. Read-only inspection runs directly.
Writes, patches, command execution and mutating Git actions are prepared with
``{"confirm": ...}`` and execute only after the user approves them through the
brain's pending-action flow.

Paths use the same home / /tmp jail and credential-path filter as the other
macOS agent tools.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ultron.server.mac_agent_tools import (
    HOME,
    _confirm,
    _is_secret,
    _safe_path,
    _untrusted,
)

PROJECT_MARKERS = (
    ".git", "pyproject.toml", "package.json", "Package.swift", "Cargo.toml",
    "go.mod", "pom.xml", "build.gradle", "Makefile", "requirements.txt",
)
_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", "dist", "build",
    "target", "vendor", ".idea", ".vscode", ".uv-cache", ".tox",
}
_SECRET_FILE_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519"}

_ACTIVE_ROOT: Path | None = None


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
    _fn("code_projects", "Find local coding projects (Git repos and common project files) under Desktop/Documents/Projects/dev. Read-only.", {"max_results": _I}, []),
    _fn("code_project", "Select a coding project, detect its stack and return root files, Git status and suggested test commands. Read-only; sets the active workspace for later code tools.", {"path": _S}, ["path"]),
    _fn("code_find_files", "Find files in the active project by filename/glob (e.g. *.py, test_*). Read-only.", {"pattern": _S, "path": _S}, ["pattern"]),
    _fn("code_search", "Regex-search text in the active project with file:line results. Skips secrets, binaries, build and dependency folders. Read-only.", {"pattern": _S, "path": _S, "case_sensitive": _B, "max_results": _I}, ["pattern"]),
    _fn("code_read", "Read a file with line numbers, optionally a line range. Use before editing. Read-only.", {"path": _S, "start_line": _I, "end_line": _I}, ["path"]),
    _fn("code_write", "Create or overwrite a project file. Needs user approval.", {"path": _S, "content": _S}, ["path", "content"]),
    _fn("code_edit", "Replace one exact snippet of RAW file text (not line numbers/JSON). Returns an error before approval if the snippet is not found. Needs user approval.", {"path": _S, "old_text": _S, "new_text": _S}, ["path", "old_text", "new_text"]),
    _fn("code_replace_lines", "Replace an inclusive line range (1-based) with new raw text. Use when you know line numbers from code_read. Needs user approval.", {"path": _S, "start_line": _I, "end_line": _I, "new_text": _S}, ["path", "start_line", "end_line", "new_text"]),
    _fn("code_apply_patch", "Apply a unified diff (git diff format) in the active project. Needs user approval.", {"patch": _S, "cwd": _S}, ["patch"]),
    _fn("code_run", "Run a test, build, lint or other project command in the active project. Needs user approval; the exact command is shown first.", {"command": _S, "cwd": _S}, ["command"]),
    _fn("code_git", "Inspect or change Git state. Read actions: status, diff, log, branches. Mutating actions: add, commit, branch_create, switch (all need approval). No push.", {"action": _S, "path": _S, "file": _S, "message": _S, "name": _S}, ["action"]),
]
NAMES = {t["function"]["name"] for t in TOOLS}




def activate_from_text(text: str) -> str | None:
    """If the user's message names an existing project path, activate it.

    This makes coding requests start in the right workspace even when a small
    local model forgets to call code_project first.
    """
    global _ACTIVE_ROOT
    for match in re.findall(r"(?<![\w:])/(?:[^\s\"\'`]+)|~/(?:[^\s\"\'`]+)", str(text or "")):
        raw = match.strip(".,;:()[]{}<>")
        try:
            p = Path(os.path.expanduser(raw))
            if not p.is_absolute() or not p.exists():
                continue
            if p.is_file():
                p = p.parent
            root = _project_root(p)
            if any((root / marker).exists() for marker in PROJECT_MARKERS):
                _ACTIVE_ROOT = root
                return str(root)
        except Exception:
            continue
    return None


def _env_root() -> Path | None:
    raw = os.environ.get("ULTRON_CODE_ROOT", "").strip()
    if not raw:
        return None
    try:
        return _safe_path(raw)
    except Exception:
        return None


def _resolve(raw: str | None) -> Path:
    text = str(raw or "").strip()
    if not text:
        if _ACTIVE_ROOT is not None:
            return _ACTIVE_ROOT
        env = _env_root()
        if env is not None:
            return env
        return HOME
    p = Path(os.path.expanduser(text))
    if not p.is_absolute():
        base = _ACTIVE_ROOT or _env_root() or HOME
        p = base / p
    return _safe_path(str(p))


def _active_or_env() -> Path | None:
    return _ACTIVE_ROOT or _env_root()


def _working_root(args: dict[str, Any]) -> Path:
    raw = args.get("cwd") or args.get("path")
    p = _resolve(raw)
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        raise ValueError(f"{p} is not a directory.")
    _maybe_activate(p)
    return p


def _project_root(dir_path: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "-C", str(dir_path), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            try:
                root = _safe_path(result.stdout.strip())
                if root.is_dir():
                    return root
            except ValueError:
                pass
    except Exception:
        pass
    return dir_path


def _maybe_activate(path: Path) -> None:
    """Remember a project when a code tool touches a file inside it."""
    global _ACTIVE_ROOT
    base = path.parent if path.is_file() else path
    try:
        root = _project_root(base)
    except Exception:
        return
    if any((root / marker).exists() for marker in PROJECT_MARKERS):
        _ACTIVE_ROOT = root


def _git(root: Path, *args: str, input_text: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/usr/bin/git", "-C", str(root), *args],
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _is_git(root: Path) -> bool:
    try:
        r = _git(root, "rev-parse", "--is-inside-work-tree", timeout=10)
        return r.returncode == 0 and r.stdout.strip() == "true"
    except Exception:
        return False


def _untrusted_text(source: str, result: subprocess.CompletedProcess[str], limit: int = 20000) -> dict[str, Any]:
    text = (result.stdout or "") + (("\n" + result.stderr) if result.stderr else "")
    return _untrusted(source, {"exit_code": result.returncode, "output": text.strip()[:limit]})


def _discover_projects(args: dict[str, Any]) -> Any:
    limit = max(1, min(int(args.get("max_results") or 60), 150))
    bases: list[Path] = []
    for name in ("Desktop", "Documents", "Projects", "dev", "PycharmProjects", "Downloads"):
        p = HOME / name
        if p.is_dir():
            bases.append(p)
    env = _env_root()
    if env is not None and env.is_dir():
        bases.insert(0, env)
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for base in bases:
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            p = Path(dirpath)
            try:
                depth = len(p.relative_to(base).parts)
            except ValueError:
                depth = 9
            if depth > 4:
                dirnames[:] = []
                continue
            if any((p / marker).exists() for marker in PROJECT_MARKERS):
                key = str(p)
                if key not in seen:
                    seen.add(key)
                    markers = [m for m in PROJECT_MARKERS if (p / m).exists()]
                    stack = _stack(p)
                    found.append({
                        "name": p.name,
                        "path": key,
                        "markers": ", ".join(markers),
                        "stack": ", ".join(stack) or "unknown",
                    })
                    if len(found) >= limit:
                        break
        if len(found) >= limit:
            break
    found.sort(key=lambda x: x["path"].lower())
    return _untrusted("local project list", {"projects": found})


def _stack(root: Path) -> list[str]:
    stack: list[str] = []
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists() or (root / ".venv").is_dir():
        stack.append("python")
    if (root / "package.json").exists():
        stack.append("node")
    if (root / "Package.swift").exists():
        stack.append("swift")
    if (root / "Cargo.toml").exists():
        stack.append("rust")
    if (root / "go.mod").exists():
        stack.append("go")
    if (root / "pom.xml").exists() or (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        stack.append("java")
    if (root / "Makefile").exists():
        stack.append("make")
    return stack


def _test_hints(root: Path) -> list[str]:
    hints: list[str] = []
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists() or list(root.glob("*.py")):
        if (root / ".venv/bin/python").exists():
            hints.append(".venv/bin/python -m pytest -q")
        else:
            hints.append("python3 -m pytest -q")
        if (root / "uv.lock").exists():
            hints.append("uv run pytest -q")
        if list(root.glob("test_*.py")):
            hints.append("python3 -m unittest discover -q")
    if (root / "package.json").exists():
        hints.append("npm test")
    if (root / "Package.swift").exists():
        hints.append("swift test")
    if (root / "Cargo.toml").exists():
        hints.append("cargo test")
    if (root / "go.mod").exists():
        hints.append("go test ./...")
    return hints


def _top_entries(root: Path, limit: int = 80) -> list[str]:
    entries: list[str] = []
    for child in sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:limit]:
        if child.name.startswith(".") or _is_secret(child):
            continue
        entries.append(("dir  " if child.is_dir() else "file ") + child.name)
    return entries


def _select_project(args: dict[str, Any]) -> Any:
    global _ACTIVE_ROOT
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required. Use code_projects to find projects first."
    p = _resolve(raw)
    if not p.exists():
        return f"{p} does not exist."
    if p.is_file():
        p = p.parent
    root = _project_root(p)
    _ACTIVE_ROOT = root
    data: dict[str, Any] = {
        "root": str(root),
        "markers": [marker for marker in PROJECT_MARKERS if (root / marker).exists()],
        "stack": _stack(root),
        "test_hints": _test_hints(root),
        "top_level": _top_entries(root),
    }
    if _is_git(root):
        status = _git(root, "status", "--short", "--branch", timeout=15)
        data["git_status"] = ((status.stdout or "") + (status.stderr or "")).strip()[:4000]
        branch = _git(root, "branch", "--show-current", timeout=10)
        data["branch"] = branch.stdout.strip()
    return _untrusted(f"project {root}", data)


def _find_files(args: dict[str, Any]) -> Any:
    root = _working_root(args)
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return "pattern is required (for example *.py)."
    matches: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            f = Path(dirpath) / name
            if _is_secret(f):
                continue
            rel = f.relative_to(root).as_posix()
            if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel, pattern):
                matches.append(rel)
                if len(matches) >= 200:
                    break
        if len(matches) >= 200:
            break
    matches.sort()
    return _untrusted("project file list", {"root": str(root), "files": matches, "truncated": len(matches) >= 200})


def _search(args: dict[str, Any]) -> Any:
    root = _working_root(args)
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return "pattern is required."
    try:
        regex = re.compile(pattern, 0 if args.get("case_sensitive") else re.I)
    except re.error as exc:
        return f"Invalid regex: {exc}"
    limit = max(1, min(int(args.get("max_results") or 80), 200))
    matches: list[dict[str, Any]] = []
    truncated = False
    if root.is_file():
        files = [root]
        base = root.parent
    else:
        files = []
        base = root
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            for name in filenames:
                f = Path(dirpath) / name
                if _is_secret(f):
                    continue
                files.append(f)
    for f in files:
        try:
            if f.stat().st_size > 1_500_000:
                continue
            data = f.read_bytes()
            if b"\x00" in data[:4096]:
                continue
            text = data.decode("utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                matches.append({
                    "file": f.relative_to(base).as_posix() if base in f.parents else f.name,
                    "line": lineno,
                    "text": line.strip()[:400],
                })
                if len(matches) >= limit:
                    truncated = True
                    break
        if truncated:
            break
    return _untrusted(f"search results in {root}", {"pattern": pattern, "matches": matches, "truncated": truncated})


def _read(args: dict[str, Any]) -> Any:
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required."
    p = _resolve(raw)
    if not p.is_file():
        return f"{p} is not a file."
    _maybe_activate(p)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"Could not read {p}: {exc}"
    lines = text.splitlines()
    total = len(lines)
    start = max(1, int(args.get("start_line") or 1))
    end = min(total, int(args.get("end_line") or (start + 199)))
    end = min(end, start + 399)
    selected = [f"{i}: {lines[i - 1][:500]}" for i in range(start, end + 1)]
    raw_content = "\n".join(lines[start - 1 : end])
    return _untrusted(f"file {p}", {
        "path": str(p),
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "content": raw_content,
        "lines": selected,
        "truncated": end < total,
    })


def _write(args: dict[str, Any]) -> Any:
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required."
    p = _resolve(raw)
    _maybe_activate(p)
    content = str(args.get("content") or "")
    return _confirm(
        f"I'm about to write {p} ({len(content)} characters). Say yes to write it, or cancel.",
        "write",
        {"path": str(p), "content": content},
    )


def _edit(args: dict[str, Any]) -> Any:
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required."
    p = _resolve(raw)
    old = str(args.get("old_text") or "")
    new = str(args.get("new_text") or "")
    if not old:
        return "old_text must not be empty."
    if not p.is_file():
        return f"{p} is not a file."
    _maybe_activate(p)
    current = p.read_text(encoding="utf-8", errors="replace")
    if old not in current:
        return (
            "old_text was not found in the file; nothing was prepared. Use code_read and pass the exact "
            "raw content (not line numbers or JSON), or use code_replace_lines with line numbers."
        )
    return _confirm(
        f"I'm about to edit {p}: replace {old[:100]!r} with {new[:100]!r}. Say yes to edit it, or cancel.",
        "edit",
        {"path": str(p), "old_text": old, "new_text": new},
    )


def _replace_lines(args: dict[str, Any]) -> Any:
    raw = args.get("path")
    if not str(raw or "").strip():
        return "path is required."
    p = _resolve(raw)
    if not p.is_file():
        return f"{p} is not a file."
    _maybe_activate(p)
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    start = int(args.get("start_line") or 0)
    end = int(args.get("end_line") or 0)
    if start < 1 or end < start or end > len(lines):
        return f"Invalid line range {start}-{end}; file has {len(lines)} lines."
    new = str(args.get("new_text") or "")
    old_preview = "\n".join(lines[start - 1 : end])[:400]
    return _confirm(
        f"I'm about to replace lines {start}-{end} of {p}:\n{old_preview}\nWith:\n{new[:400]}\nSay yes to edit it, or cancel.",
        "replace_lines",
        {"path": str(p), "start_line": start, "end_line": end, "new_text": new},
    )


def _apply_patch(args: dict[str, Any]) -> Any:
    patch = str(args.get("patch") or "")
    if not patch.strip():
        return "patch is required."
    root = _working_root(args)
    return _confirm(
        f"I'm about to apply this patch in {root}:\n{patch[:900]}{'...' if len(patch) > 900 else ''}\nSay yes to apply it, or cancel.",
        "apply_patch",
        {"patch": patch, "cwd": str(root)},
    )


def _run(args: dict[str, Any]) -> Any:
    command = str(args.get("command") or "").strip()
    if not command:
        return "command is required."
    root = _working_root(args)
    return _confirm(
        f"I'm about to run this command in {root}:\n{command}\nSay yes to run it, or cancel.",
        "run",
        {"command": command, "cwd": str(root)},
    )


def _git_result(root: Path, args: dict[str, Any]) -> Any:
    action = str(args.get("action") or "").lower().strip()
    if not _is_git(root):
        return f"{root} is not a Git repository."
    if action == "status":
        r = _git(root, "status", "--short", "--branch")
    elif action == "diff":
        file = str(args.get("file") or "").strip()
        cmd = ["diff", "--"] + ([file] if file else [])
        r = _git(root, *cmd)
    elif action == "log":
        r = _git(root, "log", "--oneline", "-n", "20")
    elif action == "branches":
        r = _git(root, "branch", "--all", "--list", "-v")
    else:
        return _git_prepare(root, args)
    return _untrusted_text(f"git {action} in {root}", r)


def _git_prepare(root: Path, args: dict[str, Any]) -> Any:
    action = str(args.get("action") or "").lower().strip()
    if not _is_git(root):
        return f"{root} is not a Git repository."
    if action == "add":
        file = str(args.get("file") or "").strip()
        if not file:
            return "file is required for git add."
        return _confirm(f"I'm about to stage {file} in {root}. Say yes to stage it, or cancel.", "git_add", {"cwd": str(root), "file": file})
    if action == "commit":
        message = str(args.get("message") or "").strip()
        if not message:
            return "message is required for git commit."
        return _confirm(
            f"I'm about to create a Git commit in {root} with message:\n{message}\nSay yes to commit, or cancel.",
            "git_commit", {"cwd": str(root), "message": message},
        )
    if action == "branch_create":
        name = str(args.get("name") or "").strip()
        if not name:
            return "name is required for branch_create."
        return _confirm(f"I'm about to create and switch to branch {name} in {root}. Say yes to create it, or cancel.", "git_branch_create", {"cwd": str(root), "name": name})
    if action == "switch":
        name = str(args.get("name") or "").strip()
        if not name:
            return "name is required for switch."
        return _confirm(f"I'm about to switch to branch {name} in {root}. Say yes to switch, or cancel.", "git_switch", {"cwd": str(root), "name": name})
    return f"Unknown git action {action}. Use status, diff, log, branches, add, commit, branch_create or switch."


def run(name: str, args: dict[str, Any], said: str = "") -> Any:
    if name == "code_projects":
        return _discover_projects(args)
    if name == "code_project":
        return _select_project(args)
    if name == "code_find_files":
        return _find_files(args)
    if name == "code_search":
        return _search(args)
    if name == "code_read":
        return _read(args)
    if name == "code_write":
        return _write(args)
    if name == "code_edit":
        return _edit(args)
    if name == "code_replace_lines":
        return _replace_lines(args)
    if name == "code_apply_patch":
        return _apply_patch(args)
    if name == "code_run":
        return _run(args)
    if name == "code_git":
        root = _working_root(args)
        return _git_result(root, args)
    return f"Unknown coding tool {name}"


def _git_execute(action: str, args: dict[str, Any]) -> str:
    root = Path(args["cwd"])
    if action == "git_add":
        r = _git(root, "add", "--", str(args["file"]))
    elif action == "git_commit":
        r = _git(root, "commit", "-m", str(args["message"]))
    elif action == "git_branch_create":
        r = _git(root, "switch", "-c", str(args["name"]))
    elif action == "git_switch":
        r = _git(root, "switch", str(args["name"]))
    else:
        return f"Unknown git action {action}"
    text = ((r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")).strip()
    return f"Git {action} exit code {r.returncode}.\n{text[:12000] or '(no output)'}"


def execute(action: str, args: dict[str, Any]) -> str:
    if action == "write":
        p = Path(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args["content"]), encoding="utf-8")
        return f"Wrote {p}."
    if action == "edit":
        p = Path(args["path"])
        text = p.read_text(encoding="utf-8")
        old = str(args["old_text"])
        if old not in text:
            return f"{old[:100]!r} was not found in {p}; nothing changed."
        p.write_text(text.replace(old, str(args["new_text"]), 1), encoding="utf-8")
        return f"Edited {p}."
    if action == "replace_lines":
        p = Path(args["path"])
        lines = p.read_text(encoding="utf-8").splitlines()
        start = int(args["start_line"])
        end = int(args["end_line"])
        replacement = str(args["new_text"]).splitlines()
        lines[start - 1 : end] = replacement
        p.write_text("\n".join(lines) + ("\n" if p.read_text(encoding="utf-8").endswith("\n") else ""), encoding="utf-8")
        return f"Replaced lines {start}-{end} in {p}."
    if action == "apply_patch":
        root = Path(args["cwd"])
        patch = str(args["patch"])
        if _is_git(root):
            r = _git(root, "apply", "--whitespace=nowarn", "-", input_text=patch, timeout=60)
        else:
            patch_bin = "/usr/bin/patch" if Path("/usr/bin/patch").exists() else (shutil.which("patch") or "patch")
            r = subprocess.run(
                [patch_bin, "-p1", "--batch", "--forward"],
                cwd=root, input=patch, capture_output=True, text=True, timeout=60, check=False,
            )
        text = ((r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")).strip()
        return f"Patch exit code {r.returncode}.\n{text[:12000] or '(no output)'}"
    if action == "run":
        try:
            r = subprocess.run(
                str(args["command"]),
                shell=True,
                cwd=args.get("cwd") or str(_active_or_env() or HOME),
                capture_output=True,
                text=True,
                timeout=240,
            )
        except subprocess.TimeoutExpired:
            return "The command timed out after 240 seconds."
        text = ((r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")).strip()
        return f"Exit code {r.returncode}.\n{text[:20000] or '(no output)'}"
    if action in ("git_add", "git_commit", "git_branch_create", "git_switch"):
        return _git_execute(action, args)
    return f"Unknown coding action {action}"
