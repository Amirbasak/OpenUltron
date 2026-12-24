# Ultron for macOS

This folder contains the native macOS shell for OpenUltron.

It is a SwiftUI + WKWebView app that starts a bundled Python backend and loads the
existing React HUD from that local backend. The browser and Vite dev server are not
part of this flow.

## Layout

- `UltronApp/Sources/UltronApp.swift` — SwiftUI app, window and menu
- `UltronApp/Sources/BackendManager.swift` — picks a free localhost port, starts/stops
  the bundled backend, waits for `/health`, and prepares Application Support
- `UltronApp/Sources/WebView.swift` — WKWebView wrapper with local media preferences
- `UltronApp/Resources/Info.plist` — bundle metadata and microphone permission text
- `Scripts/build_app.sh` — builds the HUD, compiles the shell, and assembles
  `build/Ultron.app`

## Build

```bash
cd OpenUltron
./apps/macos/Scripts/build_app.sh
```

Output: `build/Ultron.app`.

Install (a user-level Applications folder, no admin password needed):

```bash
mkdir -p ~/Applications
ditto build/Ultron.app ~/Applications/Ultron.app
open ~/Applications/Ultron.app
```

## Runtime data

The app uses:

- `~/Library/Application Support/Ultron/config.toml`
- `~/Library/Application Support/Ultron/ultron-look.json`
- `~/Library/Application Support/Ultron/server.log`

The backend is served on a free ephemeral localhost port. The app passes the port to
the helper through `ULTRON_VISION_SERVER` and `ULTRON_HUD_PORT`.

## Bundled pieces

- `Contents/Resources/backend/src` — the OpenUltron backend source
- `Contents/Resources/backend/.venv` — Python dependencies
- `Contents/Resources/Helpers/HandMouse.app` — camera/vision/mouse helper
- `Contents/Resources/config.toml` and `look.json` — first-run defaults

The venv has its editable `.pth` pointing back to the workspace removed at build
time. The backend source is loaded through `PYTHONPATH` instead, so the app does not
need access to the Desktop project folder at runtime.

Python bytecode writes are disabled with `-B` / `PYTHONDONTWRITEBYTECODE=1`, keeping
the signed app bundle unchanged while it runs.

## Permissions

- **Microphone** — Ultron (voice input in the HUD)
- **Camera** + **Accessibility** — the embedded `Helpers/HandMouse.app`, which is a
  separate app bundle and keeps its own TCC entries

Because the shell is ad-hoc signed, rebuilding changes its signature and can reset
the microphone grant. The helper's signature is untouched by an outer rebuild, so its
camera/accessibility grants should survive.

## Current runtime dependency

The bundled venv currently points at the installed Python runtime (Anaconda). The
backend code and dependencies are inside the app, but for a fully portable app the
Python runtime itself would need to be bundled or replaced with a frozen build.
Ollama, the local models, and the speech cache also remain shared user-level services.

## Agent mode

The Ultron HUD is also the agent surface: speak or type a goal, and the local
model runs a tool-calling loop. It can:

- list/read/edit/move/delete files under your home or /tmp (credential paths blocked)
- run shell commands
- open apps/files/URLs and control the keyboard, mouse and scroll wheel
- read and send Apple Mail, read/add Apple Calendar events, read/send Apple Messages
- use the browser tools and fetch web pages

Private reads (Mail, Messages, Calendar) and sensitive actions — anything that
writes/runs, controls the keyboard/mouse, sends mail/messages, changes Calendar
or submits/pays in the browser — are prepared first and execute only after the
user's explicit yes (English or Persian). After an approved action the agent
continues on its own with the result.

macOS permissions used by these tools:

- **Accessibility** — keyboard/mouse control (requested on first control action)
- **Automation** — Mail, Calendar, Messages (prompted by macOS on first use)
- **Full Disk Access** is not required for the agent; Files & Folders prompts may
  appear the first time a protected folder is opened

## Coding tools

For code work the agent can inspect and change real projects:

- discover/select projects (`code_projects`, `code_project`)
- find files and regex-search (`code_find_files`, `code_search`)
- read line-numbered source (`code_read`)
- create/edit files or apply a unified diff (`code_write`, `code_edit`, `code_apply_patch`)
- run tests/build/lint (`code_run`)
- inspect/change Git (`code_git`: status, diff, log, branches, add, commit, branch_create, switch)

Reads/searches run directly; edits, patches, commands and mutating Git actions wait
for approval. The coding workflow prompt asks the model to inspect before editing,
keep changes minimal, run tests and review the diff. The active project is selected
with `code_project` (or `ULTRON_CODE_ROOT`).
