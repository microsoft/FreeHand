# Freehand desktop

A window around `freehand web`. The Electron shell has no agent logic: released builds include the CLI, while a
development checkout prefers its own `.venv` CLI, then an installed `freehand`. It asks for the background server
(`freehand web --background`, which starts one when there
is none) and shows its page. Sessions, settings and credentials are the ones the terminal uses (`~/.freehand`), so
a session started in one can be continued in the other.

On Windows, closing the window hides it in the system tray and keeps the service running. **Quit Freehand completely**
from the tray or Settings → About (also Ctrl+Q) saves drafts and stops the service and app when no tasks or integrated
terminals are running. On other platforms, quitting the app leaves running turns running, and opening it again shows
them where they are. The server is found through `~/.freehand/web.json` (address and token, readable by your
account only), ends by itself after ten minutes with nothing running and no window open, and is replaced by the
next start when Freehand was updated, unless something is running in it.

```
desktop app (Electron)  ──asks──▶  freehand web --background  ──▶  http://127.0.0.1:<port>/?token=…
        │                                   │
        └──────── shows the page ◀──────────┘   src/freehand/web/ (the same page a browser gets)
```

The app starts in **No project** when no folder was selected before. Each new session then gets a persistent
working directory under `~/.freehand/workspaces/`; reopening a session keeps its files. Select a project or
**No project** in the sidebar to switch. The selection is remembered across app restarts.

Local Markdown file links in replies open in the default application. The adjacent `⋯` or right-click menu
provides **Show in Finder**, **Open in Preview** (PDFs and images on macOS), **Download**, and **Copy path**.
These actions use the shared local server API, so they also work in `freehand web`; no new desktop bridge is needed.

## Supported platforms

Desktop release builds target **macOS (Apple Silicon and Intel)**, **Linux x64** (AppImage, deb and rpm) and
**Windows x64** (Preview).
RPM packages are intended for Fedora users; the build matrix does not test every Linux distribution.
The Windows installer, `Freehand-Setup-VERSION.exe`, is unsigned and part of preview releases only. To build one for
local use, run `bun install --frozen-lockfile` and `bun run dist` in `desktop/` on Windows; its name starts with `Freehand-Beta-Setup-`.
Sessions on Windows need [Git for Windows](https://git-scm.com/download/win); see [docs/windows.md](../docs/windows.md).
The CLI and web interface support macOS, Linux (including under WSL2) and Windows; WSL2 desktop GUI builds are not a
release target. The published 0.1.1 macOS previews are ad-hoc signed, not Developer ID signed/notarized;
install them manually. See the update and release requirements below.

## Install the RPM on Fedora

Download the `freehand-desktop-VERSION.x86_64.rpm` asset from
[GitHub Releases](https://github.com/microsoft/FreeHand/releases) when available, replacing `VERSION` below with
that release's version. Install it with dnf so dependencies and installed files are managed by the system:

```sh
sudo dnf install ./freehand-desktop-VERSION.x86_64.rpm
rpm -q freehand-desktop                  # show the installed version
sudo dnf remove freehand-desktop         # uninstall the app
```

Launch **Freehand** from your desktop's application menu. The package includes the CLI; no separate Python or Node
installation is needed. A newer downloaded RPM can be installed with the same `dnf install ./...rpm` command.
These are standalone release assets, not a configured dnf repository. Uninstalling the package does not delete your
sessions and credentials in `~/.freehand`.

## Run from source

Needs Bun, Node 22.12 or later and `freehand` installed (`freehand --version` works in a terminal).

```bash
cd desktop
bun install --frozen-lockfile
bun start          # FREEHAND_BIN=/path/to/freehand bun start   uses a particular build
bun run smoke      # loads the page in a hidden window, prints one JSON line about it, quits
```

`bun start` reads UI files from this checkout's `src/freehand/web/`, including when the background service is busy
and still running an older build. Reopen or reload the window after UI edits. Authentication and API requests still
go to the shared service, so running turns and terminals keep working. Packaged apps use their bundled UI snapshot;
Python/backend edits take effect when the service can restart after its running work finishes.

`bun run smoke` uses an empty temporary Freehand home and stops its own background service. Set
`FREEHAND_DESKTOP_SHOT` to a file path to save a picture of the window before quitting.

## Build the app

```bash
bun run app        # desktop/dist/mac-arm64/Freehand.app (or the unpacked app for your system); no installer
```

`bun run app` is a development build: macOS uses an ad-hoc signature with hardened runtime disabled so Electron's
frameworks can load without a Developer ID team. Do not distribute this build as a signed release.
A reply that finishes while the app is in the background is announced by Freehand's own card in the top right
corner (`notice.js`, `notice.html`), not a system notification: macOS delivers none to a build without an Apple
team signature. A click on the card opens its session. These cards are on by default. Turn them off under
**Settings → General → Notifications → When a reply is ready** without disabling the Dock or taskbar count.

## Build installers

Build on the target OS/architecture so the bundled CLI matches Electron. Linux builds also need `rpmbuild` and xz:
install `rpm xz-utils` with apt on Ubuntu, or `rpm-build xz` with dnf on Fedora. The release workflow installs these
build tools on its Ubuntu x64 runner. It bundles uv-managed Python 3.12 rather than the runner's system Python
and checks the bundled CLI on Debian 12 (glibc 2.36) before creating installers. This check covers the CLI,
not Electron or the desktop environment. To reproduce the build locally on Linux, export `UV_MANAGED_PYTHON=1`
and `UV_PYTHON=3.12` before syncing the environment and building.

```bash
bun run dist       # macOS dmg/zip, Linux AppImage/deb/rpm or Windows x64 NSIS, in desktop/dist/
```

The macOS disk image opens as a window with the slogan above `Freehand.app` and the `Applications` link. The slogan
is the background picture, `build/dmg-background.tiff`, and Finder gives the window the picture's size. The picture
is a dot file in the volume, so `dmg.contents` also gives it a place below the window: a Finder that shows hidden
files would otherwise lay it out beside the application. The volume has no icon of its own for the same reason.
The two icons sit high enough to stay in view when Finder adds its tab, path and status bars to the window.

`build/icon.png` is the logo's square icon, edge to edge, for Linux and Windows. `build/icon-mac.png` is the same
icon at 824 of 1024 pixels with a soft shadow, the margin every macOS icon has: without it the Dock's icon looks
larger than its neighbours. Both are generated from `src/freehand/web/favicon.svg`, and the disk image's background
from the welcome page's lettering, `src/freehand/web/welcome-tagline.svg`;
regenerate them from the repository root with `uv run --no-project desktop/scripts/render-icons.py`.

For signed distribution, supply your Developer ID and notarization credentials and run the explicit release
workflow described below. Locally built installers default to the preview channel and manual macOS updates;
merely building an installer does not establish a working public update feed.

## What the app adds to the page

`preload.js` gives the page a small `window.freehandDesktop`:

- `pickFolder()`: the system's folder dialog, for "Open another folder…" (in a browser that asks for a path
  instead). The folder is where the app starts next time.
- `lastFolder()` and `rememberFolder(folder)`: read and save the selected project, with `null` for **No project**.
- `onCommand(listener)`: the application menu. File has New Session (`⌘N`), Open Folder… (`⌘O`) and Go Anywhere
  (`⌘K`, the same switcher as the page); Settings… (`⌘,`) is in the app menu on macOS and in File elsewhere.
- `attention()`: when a turn ends in the background, the macOS Dock and Windows taskbar show a count on the app
  icon (up to `99+` on Windows). On Linux the taskbar entry flashes. Returning to the window clears the reminder.

On macOS the window has no title bar: its buttons sit over the sidebar and the top edge of the page drags the
window. The window's size and place are remembered. Links open in the default browser; the window never navigates
away from the local page.

## Self-contained workbench builds

Release packages include a frozen Python CLI under `Resources/freehand/`; end users do not need Python, uv,
Node or a separately installed `freehand`. `FREEHAND_BIN` still overrides it for development. Building from source
requires uv, Bun, Node and the target OS/architecture:

```sh
cd desktop
bun install --frozen-lockfile
bun run app                 # bundle CLI, then unpacked Electron app
bun run dist                # bundle CLI, then installers
```

`bundle:cli` (`scripts/bundle-cli.js`, the same on every platform) uses PyInstaller and collects only package
code/resources, never a user's home or credentials.
`bun run app` supplies development-only signing flags via `scripts/dev-app.js`. `bun run dist` does not use them:
release installers keep hardened runtime and notarization enabled. Do not distribute a development build as a release.

### Release and update channels

The manual **Desktop release** workflow builds native macOS arm64/x64, Linux x64 and Windows x64 artifacts. On Windows
it installs the app, starts it, reinstalls it and removes it. An installer that fails this check cannot be published.
Signed macOS builds fail closed without `MAC_CSC_LINK`, `MAC_CSC_KEY_PASSWORD`, `APPLE_API_KEY_CONTENT`,
`APPLE_API_KEY_ID`, and `APPLE_API_ISSUER` secrets. The key goes into a private file, not logs. The workflow verifies
code signing and notarization before accepting signed artifacts. `allow_unsigned=true` is an explicit exception for
**preview** builds only; stable builds cannot use it.

`channel` is embedded in the installed application:

- **preview** (default): discovers public GitHub releases including prereleases, even when their version is plain
  `0.2.0` rather than `0.2.0-beta.1`. Discovery considers the latest 100 releases and compares Semantic Versions.
- **stable**: uses GitHub's latest stable release and excludes both GitHub prereleases and prerelease version strings.

Neither channel installs an older or equal version. A channel is selected at build time, not inferred from the version
suffix. There is no periodic background polling or download without confirmation. Downloading alone does not
opt into installation on ordinary app quit.

Publishing is an explicit workflow input and creates **one draft** after the shared CI checks and all native
builds succeed. The publishing job checks file hashes/sizes, combines both macOS architectures into `latest-mac.yml`,
keeps AppImage, deb and RPM entries in `latest-linux.yml`, and uploads installers, ZIPs, blockmaps, metadata and desktop
checksums together. It refuses to overwrite an existing release or a tag on another commit. Review the draft, keep its
prerelease flag consistent with `channel`, and test it before publishing. See [releasing](../docs/releasing.md).
The official repository is fixed in `updates.js` and `scripts/release-updates.js`; forks must change these as well as
`package.json` before distributing their own installers.

### Checking and installing updates

Installed builds check shortly after startup. **Settings → About → Automatic updates** is on by default.
Turn it off to keep notifications without background downloads or automatic installation. **Check for updates**
also works on demand.
Development and smoke builds do not check at startup.
Background downloads require the matching asset from the official release and verify its byte count and SHA-256
against the GitHub release API before use. This detects damaged downloads, not a compromised publisher; it is not
code signing. Windows security policy and Linux authorization can still block installation.

- Windows x64 runs the per-user NSIS preview installer on idle quit. Linux x64 keeps the installed format:
  AppImage is replaced at its current path, deb uses apt-get and Fedora RPM uses dnf. The latter two require
  pkexec and administrator approval. Other Linux builds use manual downloads.
- Ad-hoc signed Mac previews download the matching DMG. Choose **Show in Finder**, quit Freehand and install
  manually. After **Later**, **Check for updates** can reveal the verified disk image again.
- Signed Mac applications keep the separate, confirmed ZIP update path. Both releases must be marked signed.
  Native signature validation completes before the local service is stopped. Do not change signing identity.
- Background installation never initiates a quit. A running task or integrated terminal, an incomplete download,
  failed draft save or refused shutdown defers installation. Hiding to the Windows tray is not a quit. The next
  startup checks for a current release before reusing any verified cached file.
- Manual checks retain the existing confirmation dialogs and official download links. Unsupported packages
  never select another architecture. For a failed installation, use the matching official installer.

**Bootstrapping old previews:** 0.1.0/0.1.1 already shipped with the old updater. Install the first release containing
this update-chain fix manually; changing the workflow cannot repair code in those installed copies. Developer ID
credentials and a signed-to-signed upgrade test on clean target machines are still required before claiming that
macOS automatic updates have shipped successfully. The offline checks do not substitute for that test.

The app offers startup retry, a development CLI picker, data-folder access, and **Help → Service Health & Recovery**.
The server stores drafts/preferences independently of the HTTP port. Desktop changes also have a private local
write-ahead backup until the service acknowledges them. Service restart preserves saved conversations and drafts,
refuses to interrupt model turns, and closes integrated terminals. The recovery copy is in Electron's user-data
folder; ordinary session/credential data remains under `FREEHAND_HOME` (normally `~/.freehand`).

See [the workbench guide](../docs/workbench.md) for all panels and their safety/compatibility boundaries.
