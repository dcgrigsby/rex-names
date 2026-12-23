# rex-names

Keeps [Rex](https://www.superlogical.com/rex) tidy when you work with coding agents. Instead of `humming-summit`, `Window f2fae553` and `shell`, you see the project and the job.

- **Sessions** are named after their project and kept in alphabetical order by a small daemon. Agents don't have to do anything.
- **Tabs and panes** are named by the agent for what it is working on, with one command: `rex-title "Fix receipt import"`.

It needs macOS and [uv](https://docs.astral.sh/uv/). It was tested with Rex 1.0.1, Claude Code and Codex.

## Install

```sh
uv tool install git+https://github.com/dcgrigsby/rex-names
rex-names install
```

If `rex-names` isn't found, run `uv tool update-shell`, open a new terminal and try again.

Then add this to the instructions your agents always load, such as `~/.claude/CLAUDE.md` or `~/.codex/AGENTS.md`:

```markdown
**First, in Rex** (`REX_BLOCK` or `REX_SERVER` is set): if you are the agent the user is talking to, run `rex-title "Short job name"` before anything else, even for a quick question. Run it again whenever the work changes. It names your pane and tab. Skip it if the user chose those names. Leave session names and order alone: a daemon keeps them.
```

Put it at the top. Agents tend to skip it when it's further down, or in a file they have to open.

## What it does

Every three seconds, the daemon looks for sessions that still have a name Rex made up. Once an agent is open in one, it names the session after the agent's Git project, or its folder if there is no project.

It leaves the name alone if:

- you chose it
- the project already has a session
- agents from different projects share the session

A session keeps its name if you later use it for another project. The daemon always sorts sessions, so it will undo an order you set by hand.

`rex-title` finds the agent's own pane, even when Codex runs commands in a shared background server. If it can't be sure, it renames nothing and says what to do. It doesn't rename a tab that other panes share.

It recognizes Claude Code, Codex, OpenCode, Antigravity, Cursor's CLI, DeepSeek Harness and Pi. To add another, add its program name to `AGENTS` in `rex_names.py`.

### Agents launched by other agents

If your agents open others in Rex panes, start those pane labels with `agent: `. They are then ignored when naming sessions and tabs. Set `REX_TITLE_OFF=1` in their environment to stop them from running `rex-title`.

## Limits

- Rex's made-up names are recognized by the words Rex 1.0.1 uses. If a newer Rex adds words, sessions with those names are left alone until the words are added to `rex_names.py`. If you happen to choose two of its words yourself, such as `silent-river`, the daemon will treat the name as made up.
- If you rename a session at the same instant as the daemon, the daemon's name can win.

## Update or remove

```sh
uv tool upgrade rex-names && rex-names install
```

```sh
rex-names uninstall && uv tool uninstall rex-names
```

Also delete the lines you added to your agents' instructions. The daemon's log is `~/Library/Logs/rex-names.log`.

## Develop

```sh
uv run python -m unittest discover tests
```

The tests use a pretend Rex, so they don't touch your sessions.

## License and disclaimer

[MIT](LICENSE). It comes with no warranty, so use it at your own risk.

This is an independent, unofficial project. It isn't affiliated with or endorsed by the makers of Rex or of any agent it works with, and their names belong to them.
