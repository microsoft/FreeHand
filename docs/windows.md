# Freehand on Windows (Preview)

Freehand runs natively on Windows 10 (1809 or later) and Windows 11. It can also run in Linux under WSL2, which
behaves exactly like Linux; this page is about the native version.

## What you need

[Git for Windows](https://git-scm.com/download/win) (`winget install --id Git.Git -e`). The model's one tool runs
bash commands, and on Windows they run in the Git Bash that Git for Windows installs. Freehand finds it next to
`git` or in the usual installation folders; set `FREEHAND_BASH` to the full path of a `bash.exe` to use another one.
`freehand doctor` shows which bash it found. WSL's `bash.exe` launcher is not used: it would run commands inside a
Linux distribution, where the Windows paths of the session do not exist.

## Build from your checkout

Native Windows support is in this checkout, not in the 0.1.6 files already published on PyPI. The CLI and web
interface use the same `freehand-ai` package and version as macOS and Linux. Until a release includes these
changes, use a checkout containing `install.ps1`, Git for Windows and [uv](https://docs.astral.sh/uv/).

- **CLI or web:** In PowerShell from the checkout root run `.\install.ps1`. This builds the checkout locally
  using Python 3.12. Run `freehand doctor` to check Git Bash and `freehand login` to sign in. Change to your
  project folder and run `freehand` or `freehand web`. If a new terminal cannot find `freehand`, run
  `uv tool update-shell` and reopen the terminal. In mintty, use `winpty freehand` for the interactive UI.
- **Desktop (x64):** Install Node 22.12 or newer. From the checkout root run `uv sync --locked`, `cd desktop`,
  `npm ci`, then `npm run dist`. Your local, unsigned `dist/Freehand-Beta-Setup-VERSION.exe` includes the CLI.
  Windows may display a SmartScreen warning. Do not redistribute local builds as official software.
- **Git Bash not found:** Open a new terminal after installing Git for Windows. For a custom location, set
  `$env:FREEHAND_BASH = 'D:\Tools\Git\bin\bash.exe'` before running Freehand there. A desktop app opened from
  the Start menu uses your Windows user environment, not settings made in one terminal. Restart it after changes.
  You can still read past conversations without Bash.

## What differs from macOS and Linux

- **Commands run in Git Bash, not in a Linux system.** `git`, `grep`, `sed`, `curl`, pipes and redirection work as
  elsewhere. Paths are written `/c/Users/you/project` (or `C:/Users/you/project`). There is no package manager, and
  `make`, `tmux` and the like are present only if you installed them. Programs such as `python`, `node` and `npm` are
  the Windows ones. `chmod` and symbolic links do little.
- **`python3` may not be Python.** Python's Windows installer provides `python` and `py`; `python3` is then a stub
  that points to the Microsoft Store and fails. The model reads that failure and uses `python`, at the price of a
  wasted command; Python from the Microsoft Store provides `python3` as well.
- **Piped input and command output use UTF-8.** A program that writes in a system code page (such as GBK) can
  display non-ASCII characters as `�`. Git Bash's own tools, Git, Node and Python with
  `PYTHONUTF8=1` write UTF-8.
- **Keep the data folder private.** Freehand normally stores sign-in data and sessions in `%USERPROFILE%\.freehand`.
  Windows uses folder permissions, not Unix `0600` modes. If you set `FREEHAND_HOME`, use a folder private to your
  account and check its Security tab before signing in. Freehand does not restrict an existing folder's access list.
- **The terminal in the web interface and the desktop app** opens PowerShell (or `%ComSpec%`); set `SHELL` to a
  program's path to open something else, Git Bash included.
- **Hooks** run in Git Bash, so a hook written for macOS or Linux works unchanged.
- **Editor integration over ACP** (`freehand acp`) is not available natively yet; use WSL2 for it.
- **Persistent MCP servers** are started for each call instead of being kept running between calls.
- **Updates:** Windows locks a running `freehand.exe`. Run `freehand update` for the PowerShell command for your
  installer, then close running sessions before upgrading. For a checkout, pull the changes and repeat
  `.\install.ps1`. If you built Desktop locally, rebuild it. Desktop offers manual downloads only when there is
  a matching official Windows installer; it does not replace a running installation.

## Stopping a command

A command and everything it started are ended together when you stop a turn or when the command's time runs out,
as on macOS and Linux. A program the model deliberately left running in the background (`nohup ... &`) keeps
running after the session ends.
