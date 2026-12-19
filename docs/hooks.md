# Hooks

Hooks are commands of your own that Freehand runs at points in a session: to refuse a command, to keep an audit log,
or to send a notification when a turn ends. They are for the person at the keyboard. The model is not told about
them, and nothing it sees changes, except that a refused command comes back with your reason.

Hooks come only from your own `~/.freehand/config.json`. A repository cannot add one.

## Configuring

Under `hooks`, each event names one hook or a list of them. A hook is a shell command, or an object with the command
and its timeout in seconds:

```json
{"hooks": {
    "pre_bash":  [{"command": "python3 ~/.freehand/hooks/pre_bash_policy.py", "timeout_s": 10}],
    "post_bash": ["cat >> ~/.freehand/hooks/commands.log"],
    "post_turn": ["~/.freehand/hooks/notify.sh"]
}}
```

Each hook runs through the shell, in the session's working folder, and gets one JSON object on stdin followed by a
newline. Hooks for the same event run in the order they are listed.

## Events

| Event | When | What it gets on stdin, besides `event` |
|---|---|---|
| `on_session_start` | a session is opened | `session` (its id), `cwd` |
| `pre_bash` | before each command the model runs | `session`, `cwd`, `command` |
| `post_bash` | after each command | `session`, `cwd`, `command`, `exit_code`, `duration_s` |
| `post_turn` | after each turn, in the terminal and the browser | `session`, `cwd`, `status`, `elapsed_s` |

For example, `pre_bash` gets:

```json
{"event": "pre_bash", "session": "20261207-101500-3f2a1c", "cwd": "/home/me/project", "command": "git push origin main"}
```

## Refusing a command

`pre_bash` is the only event that can change what happens. A non-zero exit refuses the command: it is not run, and
the model gets the hook's stderr (or, if that is empty, its stdout) as the reason, cut to 1,000 characters. Exit 0
lets the command run. With several `pre_bash` hooks, the first refusal wins.

```mermaid
sequenceDiagram
    participant M as Model
    participant F as Freehand
    participant H as pre_bash hook
    participant S as Shell
    M->>F: bash: git push origin main
    F->>H: the event as JSON on stdin
    alt the hook exits non-zero
        H-->>F: reason on stderr
        F-->>M: refused, with the reason
    else the hook exits 0
        F->>S: run the command
        S-->>F: output
        F-->>M: output
    end
```

The other events only observe. Their exit status and output are ignored, and a hook that fails or times out never
fails a turn.

## Timeouts

A hook gets 15 seconds unless `timeout_s` says otherwise (from 1 to 120). A `pre_bash` hook that times out or cannot
be started refuses the command, with that as the reason, so a broken policy hook stops commands instead of letting
them all through. Freehand waits only for the hook command itself: a process it starts in the background keeps
running after it exits.

## Example: a policy of your own

[`hooks/pre_bash_policy.py`](hooks/pre_bash_policy.py) is a short script, standard library only, with a list of
rules at the top. Each rule is a regular expression searched for in the command and the reason the model is given.
The rules it starts with are examples to edit, not a recommended policy:

| Refuses | Reason given |
|---|---|
| `git push` | Pushing is left to the person: commit and stop. |
| cloud metadata addresses (`169.254.169.254`, `metadata.google.internal`) | Cloud metadata addresses are off limits. |
| reading `~/.freehand/auth.json`, where your sign-in is kept | Freehand's sign-in file is not for commands. |
| a recursive `rm` of `/`, `~` or `$HOME` | Removing / or the home folder is refused. |

To use it:

```bash
mkdir -p ~/.freehand/hooks
cp docs/hooks/pre_bash_policy.py ~/.freehand/hooks/
```

Then add it to `~/.freehand/config.json`:

```json
{"hooks": {"pre_bash": ["python3 ~/.freehand/hooks/pre_bash_policy.py"]}}
```

You can try a rule without starting a session:

```bash
echo '{"event": "pre_bash", "command": "git push"}' | python3 ~/.freehand/hooks/pre_bash_policy.py; echo "exit $?"
```

### What a hook like this cannot do

It matches the text of a command, so it is a guardrail against mistakes, not a security boundary. A command can hide
what it does from a pattern: a variable (`p=push; git $p`), `eval`, base64, or a script the model wrote first and
then runs. Patterns can also match where you did not mean them to, for example `echo git push`.

For a repository or task you do not trust, put the boundary around Freehand itself: run it in a container
([container.md](container.md)). See the [security model](security.md).
