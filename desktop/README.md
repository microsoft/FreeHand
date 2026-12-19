# Freehand desktop

A window around `freehand web`. The Electron shell has no agent logic: released builds include the CLI, while a
development checkout prefers its own `.venv` CLI, then an installed `freehand`. It asks for the background server
(`freehand web --background`, which starts one when there
is none) and shows its page. Sessions, settings and credentials are the ones the terminal uses (`~/.freehand`), so
a session started in one can be continued in the other.

The server outlives the app: quitting the app, or closing its window, leaves running turns running, and opening it
again shows them where they are. It is found through `~/.freehand/web.json` (address and token, readable by your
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

Desktop builds target **macOS (Apple Silicon and Intel)**, **Linux x64**, and **Windows x64**. The release workflow
builds on native macOS runners, Ubuntu 24.04, and Windows; Linux packaging produces AppImage, deb and x86_64 RPM
files; Windows produces an NSIS installer (`.exe`) and a portable zip. RPM packages are intended for Fedora users;
the build matrix does not test every Linux distribution. Linux ARM64 desktop builds are not covered by the release
matrix. The CLI and web interface support macOS, Linux, and Windows; Linux under WSL2 works for the CLI, but WSL2
desktop GUI builds are not a release target. The published 0.1.1 macOS previews are ad-hoc signed, not Developer ID
signed/notarized; install them manually. See the update and release requirements below.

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

## Install on Windows

Download the `Freehand-Setup-VERSION.exe` or `Freehand-VERSION-win.zip` asset from
[GitHub Releases](https://github.com/microsoft/FreeHand/releases) when available, replacing `VERSION` below with
that release's version.

- **Installer (`.exe`)**: Run the installer; it adds Freehand to the Start Menu and provides an uninstaller.
  The installer does not require Administrator rights (per-machine install is optional).
- **Portable zip**: Extract the zip anywhere and run `Freehand.exe`. No installation is needed; update by
  replacing the extracted folder.

Both packages include the CLI; no separate Python or Node installation is needed. Uninstalling the app or
deleting the extracted folder does not delete your sessions and credentials in `%USERPROFILE%\.freehand`.

## Run from source

Needs Bun 1.3 or later, Node 22.12 or later for Electron, and `freehand` installed (`freehand --version` works).

```bash
cd desktop
bun install
bun start          # FREEHAND_BIN=/path/to/freehand bun start   uses a particular build
bun run smoke      # loads the page in a hidden window, prints one JSON line about it, quits
```

`bun start` reads UI files from this checkout's `src/freehand/web/`, including when the background service is busy
and still running an older build. Reopen or reload the window after UI edits. Authentication and API requests still
go to the shared service, so running turns and terminals keep working. Packaged apps use their bundled UI snapshot;
Python/backend edits take effect when the service can restart after its running work finishes.

`FREEHAND_DESKTOP_SHOT=/path/to/window.png bun run smoke` also saves a picture of the window.

## Build the app

```bash
bun run app        # desktop/dist/mac-arm64/Freehand.app (or the unpacked app for your system); no installer
```

`bun run app` is a development build: macOS uses an ad-hoc signature with hardened runtime disabled so Electron's
frameworks can load without a Developer ID team. Do not distribute this build as a signed release.
A reply that finishes while the app is in the background is announced by Freehand's own card in the top right
corner (`notice.js`, `notice.html`), not a system notification: macOS delivers none to a build without an Apple
team signature. A click on the card opens its session.

## Build installers

Build on the target OS/architecture so the bundled CLI matches Electron. Linux builds also need `rpmbuild` and xz:
install `rpm xz-utils` with apt on Ubuntu, or `rpm-build xz` with dnf on Fedora. The release workflow installs these
build tools on its Ubuntu x64 runner. Windows builds produce an NSIS installer (`.exe`) and a portable zip (`.zip`);
no additional system tools are required on Windows.

```bash
bun run dist       # dmg and zip on macOS, AppImage, deb and rpm on Linux, NSIS installer and zip on Windows, in desktop/dist/
```

`build/icon.png` is the logo's square icon, edge to edge, for Linux and Windows. `build/icon-mac.png` is the same
icon at 824 of 1024 pixels with a soft shadow, the margin every macOS icon has: without it the Dock's icon looks
larger than its neighbours. Both are generated from `src/freehand/web/favicon.svg`;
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
- `attention()`: called when a turn ends while the window is not in front; the Dock icon gets a dot (the taskbar
  entry flashes on Windows and Linux) until the window is looked at again.

On macOS the window has no title bar: its buttons sit over the sidebar and the top edge of the page drags the
window. The window's size and place are remembered. Links open in the default browser; the window never navigates
away from the local page.

## Self-contained workbench builds

Release packages include a frozen Python CLI under `Resources/freehand/`; end users do not need Python, uv,
Node or a separately installed `freehand`. `FREEHAND_BIN` still overrides it for development. Building from source
requires uv, Node and the target OS/architecture:

```sh
cd desktop
bun install
bun run app                 # bundle CLI, then unpacked Electron app
bun run dist                # bundle CLI, then installers
```

`bundle:cli` uses PyInstaller and collects only package code/resources, never a user's home or credentials.
`bun run app` supplies development-only signing flags via `scripts/dev-app.js`. `bun run dist` does not use them:
release installers keep hardened runtime and notarization enabled. Do not distribute a development build as a release.

### Release and update channels

The manual **Desktop release** workflow builds native macOS arm64/x64, Linux, and Windows artifacts. Signed macOS builds
fail closed without `MAC_CSC_LINK`, `MAC_CSC_KEY_PASSWORD`, `APPLE_API_KEY_CONTENT`, `APPLE_API_KEY_ID`, and
`APPLE_API_ISSUER` secrets. The key is materialized in a restricted temporary file, not printed. The workflow verifies
code signing and notarization before accepting signed artifacts. `allow_unsigned=true` is an explicit exception for
**preview** builds only; stable builds cannot use it.

`channel` is embedded in the installed application:

- **preview** (default): discovers public GitHub releases including prereleases, even when their version is plain
  `0.2.0` rather than `0.2.0-beta.1`. Discovery considers the latest 100 releases and compares Semantic Versions.
- **stable**: uses GitHub's latest stable release and excludes both GitHub prereleases and prerelease version strings.

Neither channel installs an older or equal version. A channel is selected at build time, not inferred from the version
suffix. There is no periodic background polling or download without confirmation. Downloading alone does not
opt into installation on ordinary app quit.

Publishing is an explicit workflow input and creates **one draft** after the shared CI checks and all three native
builds succeed. The publishing job checks file hashes/sizes, combines both macOS architectures into `latest-mac.yml`,
keeps AppImage, deb and RPM entries in `latest-linux.yml`, lists the Windows NSIS installer in `latest.yml` and copies the portable zip as a separate asset, and uploads installers, ZIPs, blockmaps, metadata and desktop checksums together. It refuses to overwrite an existing release
or a tag on another commit. Review the draft, keep its prerelease flag consistent with `channel`, and test it before
publishing. See [releasing](../docs/releasing.md).
The official repository is fixed in `updates.js` and `scripts/release-updates.js`; forks must change these as well as
`package.json` before distributing their own installers.

### Checking and installing updates

Use **Settings → Help → Check for updates** in an installed release. Installed builds also check once shortly after
startup; development windows do not check.

- Signed Mac applications use the ZIP for Apple Silicon or Intel (including Apple Silicon running under Rosetta).
  The current app and the target must be marked signed. Native macOS validation is completed **before** the local
  service is stopped; it is not disabled or bypassed. Updates must retain the same signing identity.
- Ad-hoc signed Mac previews offer the matching official DMG download instead of promising an in-place update.
  Missing/unsupported packages link to the release page, never a package for another architecture.
- Installed Linux x64 AppImage/deb builds use their matching native updater. Unpacked builds use manual downloads.
- RPM builds offer the matching RPM download for manual installation with dnf; they do not switch package formats.
- Windows NSIS installer builds use the native NSIS updater (in-place update). Portable zip builds offer the
  matching zip download for manual replacement.
- Downloading and restarting each require a separate confirmation. **Later** keeps the downloaded update ready for
  another check during the current app session, without another download. Across app restarts, electron-updater's
  cache is reused and verified after checking the feed again; the app never silently installs a cached update.
- Running tasks or integrated terminals block installation. Draft saving and service shutdown must succeed first;
  errors leave the app open. An installer rejection after shutdown attempts to reconnect the local service, with
  **Service Health & Recovery** available if that fails. Discovery failures are not reported as “up to date”.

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
