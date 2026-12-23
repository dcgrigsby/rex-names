"""Keep Rex sessions, tabs and panes named for the work agents are doing.

rex-names  a daemon that names sessions after their projects and sorts them
rex-title  a command an agent runs to name its own pane and tab
"""
import argparse
from contextlib import closing
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

# Programs that count as agents. A name also matches its helpers, such as codex-code-mode-host.
AGENTS = ("claude", "codex", "opencode", "agy", "cursor-agent", "dsh", "pi")
# Panes labeled like this belong to agents that another agent launched.
HELPER = "agent: "
EVERY = 3  # seconds between looks
SERVICE = "com.dcgrigsby.rex-names"
PLIST = Path.home() / f"Library/LaunchAgents/{SERVICE}.plist"
LOG = Path.home() / "Library/Logs/rex-names.log"
PROBLEMS = (LookupError, OSError, RuntimeError, TypeError, ValueError, sqlite3.Error,
            subprocess.SubprocessError)


def rex(*args):
    # If Rex was stopped, leave it stopped.
    done = subprocess.run(["rex", "--autostart=false", *args],
                          capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"rex {args[0]} failed")
    return json.loads(done.stdout) if done.stdout.strip() else {}


def list_sessions():
    return rex("session", "ls", "--json")["sessions"] or []


def list_blocks(session):
    return rex("block", "ls", "-s", session, "--json")["blocks"] or []


def processes(session, block):
    return rex("block", "call", "-s", session, "-b", block, "process")


def agent(process):
    """Which agent a process is, if any."""
    for program in map(process.get, ("name", "argv0", "invoked_path", "script")):
        name = os.path.basename(program or "").lstrip("-")
        for known in AGENTS:
            if name == known or name.startswith(known + "-"):
                return known
    return None


# The daemon: session names and order

def default_labels():
    """Read Rex's own default-label flag from the local server's snapshot."""
    log_path = rex("server", "status", "--json")["log_path"]
    if not log_path:
        raise RuntimeError("Rex server did not report a log path for its snapshot")
    database = Path(log_path).with_suffix("") / "snapshot" / "snapshot.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        return dict(conn.execute("SELECT id, label FROM sessions WHERE label_is_default = 1"))


def root(folder):
    """The Git project a folder is in, or else the folder itself."""
    git = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, timeout=10)
    return (git.stdout.strip() if git.returncode == 0 else "") or os.path.realpath(folder)


def agents(session):
    """The agents open in a session, as (window ID, root folder)."""
    found = []
    for block in list_blocks(session):
        if block["label"].startswith(HELPER) or "terminal" not in block.get("flavor", ""):
            continue
        front = processes(session, block["block_id"]).get("foreground") or {}
        if front.get("cwd") and agent(front):
            found.append((block.get("window_id"), root(front["cwd"])))
    return found


def projects(session):
    """The root folders of the agents open in a session."""
    return {folder for _, folder in agents(session)}


def belongs(session, project):
    """Whether a session is for a project: by its agents, or by its terminals if it has none."""
    working = projects(session)
    if working:
        return project in working
    for block in list_blocks(session):
        if "terminal" in block.get("flavor", ""):
            front = processes(session, block["block_id"]).get("foreground") or {}
            if front.get("cwd") and root(front["cwd"]) == project:
                return True
    return False


def still(session, label):
    """Whether a session is open and still has this name."""
    return any(s["session_id"] == session and s["label"] == label for s in list_sessions())


emptied = set()  # Sessions whose tabs were all moved, until they are closed.


def close_empty(session, label):
    """Close a session we emptied. Killing one ends its programs, so check right before."""
    if not list_blocks(session) and still(session, label):
        rex("session", "kill", session)
    emptied.discard(session)


def merge(session, label, target):
    """Move a session's tabs to another session, show them there, and close the empty one."""
    view = rex("session", "inspect", session, "--json")
    active = view.get("active_window_id")
    # Rex records an owner once an app has shown a pane. Only those apps need to follow it.
    owners = {b["owner"] for b in list_blocks(session)
              if b.get("window_id") == active and b.get("owner")}
    # Tabs with agents go last. If a move fails, one is still here to prompt the next try.
    busy = {window for window, _ in agents(session)}
    windows = sorted((w["window_id"] for w in view["windows"] or []), key=lambda w: w in busy)
    for window in windows:
        if not still(session, label):
            raise LookupError("it was renamed or closed during the merge")
        rex("window", "move", "-s", session, window, "--to", target,
            *(["--focus"] if window == active else []))
    emptied.add(session)
    for owner in sorted(owners):
        try:
            rex("-C", owner, "do", "session.select", f"session_id={target}",
                f"window_id={active}", "--json")
        except PROBLEMS as error:  # The app is closed, or its Remote Control is off.
            print(f"could not switch the app: {error}", flush=True)
    close_empty(session, label)


reported = {}  # The last problem logged for each session, so it isn't logged every time.


def tidy():
    """Name each session that needs it, then sort them all."""
    sessions = list_sessions()
    snapshot_error = None
    try:
        defaults = default_labels() if sessions else {}
    except PROBLEMS as error:
        defaults = {}
        snapshot_error = error
    for session in sessions:
        old = session["label"]
        if defaults.get(session["session_id"]) != old:
            continue
        try:
            if session["session_id"] in emptied:  # Closing it failed last time.
                close_empty(session["session_id"], old)
                continue
            roots = projects(session["session_id"])
            project = roots.pop() if len(roots) == 1 else ""
            name = os.path.basename(project).lstrip(".")
            if not name:
                continue  # No agent yet, or several projects.
            now = {s["session_id"]: s["label"] for s in list_sessions()}
            if now.get(session["session_id"]) != old:
                continue  # Closed or renamed while we looked.
            taken = [i for i, label in now.items() if label.casefold() == name.casefold()
                     and i != session["session_id"]]
            if taken:  # The project already has a session, unless it only shares the name.
                target = next((i for i in taken if belongs(i, project)), None)
                if not target:
                    raise LookupError(f"another session is already named {name}")
                merge(session["session_id"], old, target)
                print(f"merged {old} into {now[target]}", flush=True)
                continue
            rex("session", "rename", "--", session["session_id"], name)
            print(f"named {old} {name}", flush=True)
        except PROBLEMS as error:  # One bad session mustn't hold up the others.
            if reported.get(old) != str(error):
                print(f"skipped {old}: {error}", flush=True)
                reported[old] = str(error)
    for index in range(len(sessions)):
        now = list_sessions()  # Someone else may be changing things too.
        want = sorted(now, key=lambda s: s["label"].casefold())
        if now == want:
            break
        if index < len(now) and now[index] != want[index]:
            rex("session", "move", want[index]["session_id"], "--index", str(index + 1))
    if snapshot_error:
        raise snapshot_error


def run():
    last = None
    while True:
        try:
            tidy()
            trouble = None
        except PROBLEMS as error:  # Rex is closed or restarting. Try again.
            trouble = f"{type(error).__name__}: {error}"
        if trouble != last:
            print(trouble or "working again", flush=True)
            last = trouble
        time.sleep(EVERY)


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def stop_service():
    launchctl("bootout", f"gui/{os.getuid()}/{SERVICE}")
    for _ in range(50):  # It takes a moment to go.
        if launchctl("print", f"gui/{os.getuid()}/{SERVICE}").returncode:
            return
        time.sleep(0.1)


def install():
    program, rex_path = shutil.which("rex-names"), shutil.which("rex")
    if sys.platform != "darwin":
        sys.exit("rex-names: the daemon needs macOS")
    if not program or not rex_path:
        sys.exit(f"rex-names: can't find {'rex' if program else 'rex-names'} on your PATH")
    path = [os.path.dirname(rex_path), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": SERVICE,
        "ProgramArguments": [program, "run"],
        "EnvironmentVariables": {"PATH": ":".join(path)},
        "ProcessType": "Background",
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }))
    stop_service()
    started = launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
    if started.returncode:
        PLIST.unlink()
        sys.exit(f"rex-names: launchd refused to start it: {started.stderr.strip()}")
    print(f"rex-names is running, and will start when you log in. Log: {LOG}")


def uninstall():
    stop_service()
    PLIST.unlink(missing_ok=True)
    print("rex-names is stopped and won't start again")


def main():
    parser = argparse.ArgumentParser(
        prog="rex-names", description="Names Rex sessions after their projects and keeps "
                                      "them in alphabetical order.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for action, about in ((install, "start the daemon now and at every login"),
                          (uninstall, "stop the daemon and remove it from login"),
                          (run, "run the daemon here, until you stop it")):
        commands.add_parser(action.__name__, help=about).set_defaults(action=action)
    try:
        parser.parse_args().action()
    except KeyboardInterrupt:
        pass


# The command: an agent's own pane and tab

def ancestors():
    """This process and its parents, as {pid: program}, nearest first."""
    table = {}
    try:
        listing = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="],
                                 capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}  # A sandbox, such as Codex's, can forbid ps.
    for row in listing.splitlines():
        pid, parent, *rest = row.split(None, 2)
        table[int(pid)] = int(parent), rest[0] if rest else ""
    chain, pid = {}, os.getpid()
    while pid in table and pid not in chain:
        chain[pid] = table[pid][1]
        pid = table[pid][0]
    return chain


def conversation_folder():
    """Where this conversation was opened, or None. Codex may run commands elsewhere."""
    thread = os.environ.get("CODEX_THREAD_ID")
    if not thread:
        return os.getcwd()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if re.fullmatch(r"[0-9a-f-]{36}", thread):
        for path in (home / "sessions").glob(f"*/*/*/rollout-*{thread}*.jsonl"):
            try:
                with path.open() as file:
                    return json.loads(file.readline())["payload"]["cwd"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None


def all_blocks():
    found = []
    for session in list_sessions():
        try:
            listed = list_blocks(session["session_id"])
        except RuntimeError:
            if session["session_id"] in {s["session_id"] for s in list_sessions()}:
                raise  # Your pane might be in it, so don't pick from the rest.
            continue  # It closed since the listing.
        found += [dict(b, session=session["label"], session_id=session["session_id"])
                  for b in listed]
    return found


def own_pane():
    """The pane this conversation is in.

    REX_BLOCK can't be trusted: Codex and others run commands in a shared background
    server, which keeps the value of whichever pane first started it. So look for the
    pane whose processes include our parents. Failing that, we are under such a server,
    so look for the one pane showing the same agent in this conversation's folder.
    """
    chain, windows, unread = ancestors(), [], False
    for block in all_blocks():
        try:
            info = processes(block["session_id"], block["block_id"])
        except (RuntimeError, subprocess.TimeoutExpired):
            unread = unread or "terminal" in block.get("flavor", "")
            continue
        front = info.get("foreground") or {}
        family = [front, info.get("child") or {}, *(info.get("ancestors") or [])]
        if any(p.get("pid") in chain for p in family):
            return block
        if agent(front) and not block["label"].startswith(HELPER):
            windows.append((block, agent(front), front.get("cwd")))
    server = next(filter(None, (agent({"name": program}) for program in chain.values())), None)
    if not server and os.environ.get("CODEX_THREAD_ID"):
        server = "codex"
    folder = conversation_folder()
    here = [block for block, name, cwd in windows if name == server and cwd and folder
            and os.path.realpath(cwd) == os.path.realpath(folder)]
    if len(here) == 1 and not unread:
        return here[0]
    listing = "".join(f"\n  {b['block_id']}  {name} in {cwd}, session {b['session']}"
                      for b, name, cwd in windows)
    sys.exit("rex-title: can't tell which pane is yours, so nothing was renamed. Find the one "
             "showing this conversation with `rex capture -b BLOCK --trim | tail -40`, then "
             f"pass --pane BLOCK.{listing}")


def title():
    parser = argparse.ArgumentParser(
        prog="rex-title", description="Names your Rex pane for your job, and your tab too "
                                      "unless other panes share it.")
    parser.add_argument("job", help="a few words, such as 'Fix receipt import'")
    parser.add_argument("--pane", metavar="BLOCK", help="your pane's full ID, if it can't be found")
    args = parser.parse_args()
    job = " ".join(args.job.split())
    if not job:
        parser.error("the title is empty")
    if not (args.pane or os.environ.get("REX_BLOCK") or os.environ.get("REX_SERVER")):
        return print("rex-title: not in Rex, nothing to name")
    if os.environ.get("REX_TITLE_OFF"):
        return print("rex-title: turned off here by REX_TITLE_OFF")
    try:
        if args.pane:
            mine = next((b for b in all_blocks() if b["block_id"] == args.pane), None)
            if not mine:
                sys.exit(f"rex-title: no pane {args.pane}. Use a full ID from "
                         "`rex block ls -s SESSION --json`")
        else:
            mine = own_pane()
        if mine["label"].startswith(HELPER):
            return print("rex-title: another agent named this pane, so it stays as it is")
        session, window = mine["session_id"], mine.get("window_id")
        rex("block", "rename", "-s", session, "--", mine["block_id"], job)
        shared = [b for b in list_blocks(session) if b.get("window_id") == window
                  and b["block_id"] != mine["block_id"] and not b["label"].startswith(HELPER)]
        if shared or not window:
            return print(f"rex-title: named your pane {job}. Other panes share the tab, "
                         "so its name stays")
        rex("window", "rename", "-s", session, "--", window, job)
        print(f"rex-title: named your pane and tab {job}")
    except PROBLEMS as error:
        sys.exit(f"rex-title: could not finish: {error}")


if __name__ == "__main__":
    main()
