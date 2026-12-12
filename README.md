# tmux-ai-session-name

Follow coding session titles while preserving explicit tmux window names.

The plugin watches the active pane in each tmux window. It resolves saved
session names from Claude Code, Codex, and clients that expose the generic JSONL
session-directory contract described below.

## Install

With TPM:

```tmux
set -g @plugin 'javAlborz/tmux-ai-session-name'
```

Or source it directly:

```tmux
run-shell ~/.tmux/plugins/tmux-ai-session-name/ai-session-name.tmux
```

## Options

```tmux
set -g @ai-session-name-enabled 'on'
set -g @ai-session-name-interval '5'
set -g @ai-session-name-format '#{session}'
set -g @ai-session-name-max-length '60'
set -g @ai-session-name-restore 'off'
set -g @ai-session-name-restore-unnamed 'off'
set -g @ai-session-name-release-unnamed-after '10'
set -g @ai-session-name-debounce-ticks '2'
set -g @ai-session-name-fallback ''
set -g @ai-session-name-diagnostics 'on'
```

`@ai-session-name-restore` renames a window back when the active pane is no
longer a supported client. It restores both the previous name and the previous
`automatic-rename` state. By default it is off because many people manually
name tmux windows.

`@ai-session-name-restore-unnamed` can rename supported-client windows without
an explicit name to the active pane command. It defaults to off because process
trees can change while a session is active, and aggressive restore can race
explicitly named sessions.

`@ai-session-name-release-unnamed-after` controls how long, in seconds, a
plugin-owned window with a still-running AI process but no resolvable explicit
session name is kept before ownership is released and the previous window name is
restored. It defaults to `10`, so transient misses keep the last resolved agent
session name briefly before releasing stale ownership.

`@ai-session-name-debounce-ticks` controls how many consecutive daemon passes a
weak match must survive before it can rename a window. It defaults to `2`.
Strong matches from explicit process identity and Claude Code names are not
debounced.

The plugin does not change tmux's `allow-rename` option. When it claims a window,
it remembers the current name and `automatic-rename` state, then pauses automatic
naming. When it releases the window, it restores both. A manual `rename-window`
releases ownership and wins across detection failures and conversation changes.
Names set before the plugin's first pass, including `new-window -n`, are also
preserved when tmux has disabled automatic naming locally. Inherited global
`automatic-rename` settings do not imply that a particular window was named.
The current conversation ID continues to update under a manual display name.

Use the usual tmux `prefix+,` to name a window. To let it follow session titles
again, run `set-window-option automatic-rename on` from the tmux command prompt
(`prefix+:`). `/rename` inside Codex changes that conversation's saved title;
an explicit tmux window name takes precedence over it.

Diagnostics record name, ownership and conversation-ID transitions in
`${XDG_STATE_HOME:-~/.local/state}/tmux-ai-session-name/events.jsonl`. Files are
private to the user and rotate at 256 KiB, keeping one previous file (512 KiB
maximum combined). Unchanged polls produce no events. The log contains tmux
server/window/pane IDs and old/new values, without transcripts or process
environments. Set `@ai-session-name-diagnostics off` to disable recording. The
log explains the plugin's decisions; it does not capture Codex UI keystrokes.

Reloading tmux configuration is safe: the plugin owns one indexed self-heal
hook per event and removes append-only hook entries left by older releases.
Its polling loop also skips tmux option writes when the resolved name and
ownership state have not changed.

## Detection

The optional `@ai-session-name-fork-key` binding opens a new window for a branch.
Claude and Pi ask for the branch name in a tmux popup; input is read literally
and an empty name or Ctrl+C cancels. The popup fits narrow and short
terminals, up to its usual 60 columns by 5 rows. Popup and window-launch errors
appear in the tmux status line. Pi requires a real session ID instead of falling back
to resuming the original session. Secure Pi processes advertising
`PI_SAFE_TMUX_RUN` use the host's `~/bin/pi-safe-tmux` bridge and preserve their
security lane. Older secure Pi processes must be restarted to load that bridge.

Claude Code names come first from its small `sessions/<pid>.json` record when
the name is marked as user-assigned. The foreground process, process start,
session UUID, pane and ancestry must match; nested workers cannot supply the
name. The resolver honors `CLAUDE_CONFIG_DIR` and rereads this bounded metadata
on each pass, so `/rename` and `/resume` do not retain cached names or require
transcript scans. Invalid, ambiguous or non-user metadata cannot fall back to
an older name. Older clients without native naming metadata still use verified
`/rename` confirmations in project JSONL files, then `--name`/`-n` arguments.
Arguments retain their original NUL boundaries. Auto-generated pane titles and
explicit manual tmux window names keep their existing treatment.

On Linux, Codex identity comes first from the primary foreground process's open
rollout headers. Auxiliary threads are excluded. When an in-process fork retains
ancestor writers, an explicit chain with one leaf identifies the current
session; unrelated open sessions remain ambiguous. This live check runs before
cached names or launch arguments, which can become stale after a session switch.

Codex display names use the current database's `name` column. Older schemas
retain the `title` fallback only when it differs from `first_user_message` or
that message is empty. Current Codex can generate titles automatically, and
its saved-name metadata does not distinguish those from `/rename`. The plugin
therefore treats these as display titles, not proof of a manual choice. A user
who wants a window label to survive `/new`, `/resume` or `/fork` should name the
tmux window. An unnamed live session still has a usable identity.
Launch UUIDs, shell snapshots, resume aliases and opt-in process log history
remain compatibility fallbacks for naming when live identity is unavailable.
Every compatibility candidate is checked against available source metadata;
Guardian review and other auxiliary threads cannot supply names. Directory and
process-start guesses stay unresolved if multiple named user threads match.

For a foreground Codex process without an open rollout (including observed
paginated-history resumes), the plugin can match its terminal title against a
saved user-thread `name` in the same project's database metadata. This display-only
fallback tolerates activity markers, follows title changes without caching,
and requires the normal weak-match debounce. Forks may share the same name:
displaying that name supplies no conversation ID. Unknown titles, auxiliary-only
matches and ambiguous open rollouts stay unresolved.

The fork binding refreshes Codex identity when pressed. A unique verified live
session forks directly. Otherwise, including background-server clients without
an open rollout, a new window opens `codex fork --all`: select the source session
in Codex's picker or cancel to leave it untouched. Saved window IDs, launch IDs
and display names never select a fork automatically. Both paths preserve an
explicit `CODEX_HOME` from the detected client. Codex is renamed inside the
branch with `/rename`; Claude uses its native session picker before branching.

Claude Code windows deliberately export no fork identity, so
`@ai-session-name-thread-id` stays unset for them. Native session metadata is
used only for display names; Claude branching continues through its own picker.
Legacy transcript matches and transient tool-process IDs also never authorize
a branch: shared names do not identify a unique conversation.

The generic provider detects an environment variable whose name ends in
`SESSION_DIR` on the pane process or one of its descendants. Stock Pi is also
supported through its default `~/.pi/agent/sessions/<encoded-cwd>` layout when
no session-directory variable is exported. The provider examines JSONL files
in the resolved directory and reads only:

- `id` and `cwd` from the initial `type: "session"` record
- the latest non-empty `name` from a `type: "session_info"` record

An open session-file descriptor is treated as a strong process-to-session
match. Otherwise, an explicit session name must match the pane-local terminal
title. The provider never guesses from the newest file by working directory,
because several live sessions commonly share both the directory and session
store. The generic provider requires `jq`.

## Test

```sh
tests/run.sh
```

The suite uses isolated tmux servers and covers provider metadata, live session
identity, automatic-name restoration, global application-rename policy, manual
override ownership before and after claiming a window, failed detections,
conversation switches, diagnostic bounds, fork dispatch, and popup input. It
never forks a real agent session.

### Status adapters

Read `#{@ai-pane-status}` to observe the effective flags for each pane
without selecting it. Version 1 uses `1:PID:SECONDS:WWU`. The PID is
`pane_pid`, the timestamp is Unix time rounded down to five seconds,
and the last three bits mean waiting, working and unread in that order.
The flags include title and dialog corrections and can overlap. Treat
unknown versions, mismatched PIDs, future timestamps and samples more
than 20 seconds old as unknown. These observations cannot identify a
conversation or authorize input. Reading them does not acknowledge output.


The shared renderer exposes `Status.accept_event(row, event, payload)` to reject
stale lifecycle events and `Status.reconcile(row, event, payload)` to repair
pane state before window aggregation. Both run under the per-server state lock.
Adapters can extend `Status.fields` with their pane options; keep `pane_title`
last so embedded tabs remain part of the title. Lifecycle events receive the
JSON hook payload.

When a Codex hook calls `status/ai-waiting-set.sh` from the full plugin checkout,
its native `PermissionRequest` can precede automatic approval. The spinner
continues until the terminal title or visible approval dialog asks for input.
The renderer recognizes the session's rollout filename without reading its
contents. Other clients keep their normal waiting events. Consumers of the
generic archive can opt in for a known client's permission hook by setting
`AI_STATUS_PERMISSION_UI=1` on that hook command, or by implementing
`Status.permission_uses_dialog(payload)` in their adapter.

On Linux, the renderer clears abandoned working/waiting state when tmux reports
a dead pane with no remaining process, or a known foreground shell has no child
processes. It verifies shell executable, arguments, process identity and children
across all shell threads. Commands, scripts, suspended/background jobs and
unreadable or unsupported process information retain hook-based status. Unread
completion markers and terminal/window names are preserved. An exited agent's
unchanged title cannot restart its indicator during a later shell command; a
new lifecycle event or changed title releases that suppression.

## Installation-specific integration

On CrossCourt installations, the optional `~/.tmux/claude-attached.py` helper
also resolves Claude background attachments. It accepts only a binding proven
through the worker's terminal output and revalidates the foreground client and
its socket connections before returning a user-assigned name. The launch
argument is not a current-session identity after switching inside `claude
attach`. No cached Claude identity is used for branching: prefix+B opens the
native fork picker and preserves an explicit `CLAUDE_CONFIG_DIR`.

## Shared distribution and Pi status

The `tmux-ai-session-generic` release artifact contains the same naming engine
and JSONL provider as this plugin, plus the shared status renderer and Pi
extension. Its provider dispatcher includes only generic session metadata and
Pi detection. Product-specific providers and branching remain available in the
full plugin. No downstream source rewriting is needed.

Build an artifact from a clean release commit:

```sh
python3 scripts/build-release.py --out dist
```

Publish the archive and `SHA256SUMS` together. Consumers pin the archive hash;
`manifest.json` also records the upstream commit and every installed file hash.
The archive can be mirrored without changing its bytes. Runtime requirements
are tmux 3.3+, Python 3.6+, Bash, jq, flock, and standard Linux utilities.

Extract under a shared, read-only directory such as `/opt/tmux-ai-session/0.1.1`.
All executable paths are relative to that installation. Run its controller
after user configuration loads, passing the user's socket explicitly:

```sh
python3 /opt/tmux-ai-session/0.1.1/shared/integration.py activate --socket /path/to/socket
```

The controller adds a marker to existing window formats and installs indexed
hooks. It preserves themes, local styles and key bindings. `deactivate` removes
the owned marker/hooks and stops workers without terminating sessions. Set
`@ai-session-name-format '#{session}'` for unprefixed window names. Naming options
and manual override behaviour are shared with the full plugin.

Load `pi/tmux-session-status.ts` as a Pi extension. By default it sends lifecycle
events directly to the adjacent status renderer. Set `PI_TMUX_STATUS_FILE` to
use file delivery inside a sandbox; this mode never calls tmux or host helpers.
The host adapter must validate and translate the bounded snapshot containing
`id`, `name`, `state`, and `revision`. States are `idle`, `working`, `waiting`,
`done`, and `closed`. Dialogs retain waiting status until all nested dialogs
finish. Noninteractive Pi sessions publish nothing.

Trusted host launchers can pass a helper callback as the extension's second
argument, preserving a narrower host capability without duplicating lifecycle
logic. The callback accepts `ai-unread-clear`, `ai-waiting-set`, and
`ai-unread-set`; it cannot be selected by a model or dialog answer.

Additional release checks:

```sh
npm ci --ignore-scripts
npm run test:pi
python3 tests/shared-distribution.py
```

These checks exercise both Pi transports, packaged naming/manual overrides,
reproducible archives, and shared installation under a path containing spaces.
