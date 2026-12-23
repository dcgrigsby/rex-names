"""Keep Rex sessions, tabs and panes named for the work agents are doing.

rex-names  a daemon that names sessions after their projects and sorts them
rex-title  a command an agent runs to name its own pane and tab
"""
import argparse
import json
import os
import plistlib
import re
import shutil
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
PROBLEMS = (LookupError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError)

# The words Rex 1.0.1 builds session names from, such as humming-summit. If a newer Rex
# has more, sessions using them keep Rex's name until the words are added here.
FIRST = set("""arid bold calm dawn amber brave crisp dusty eager lunar misty quiet solar still tidal
    wispy cosmic fading floral gentle hidden lively silent sunlit humming morning rolling
    drifting electric floating polished restless twilight""".split())
SECOND = set("""cove dune mesa moor pine reef isle vale atoll basin brook cedar cliff ember fjord
    glade ridge river shoal spire bluff creek delta marsh oasis canyon forest hollow lagoon
    meadow sierra steppe summit tundra valley willow alcove grotto quarry strait harbour
    orchard prairie thicket narrows savanna terrace""".split())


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

def made_up(label):
    first, _, second = label.partition("-")
    return first in FIRST and second in SECOND


def root(folder):
    """The Git project a folder is in, or else the folder itself."""
    git = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, timeout=10)
    return (git.stdout.strip() if git.returncode == 0 else "") or os.path.realpath(folder)


def projects(session):
    """The root folders of the agents open in a session."""
    found = set()
    for block in list_blocks(session):
        if block["label"].startswith(HELPER) or "terminal" not in block.get("flavor", ""):
            continue
        front = processes(session, block["block_id"]).get("foreground") or {}
        if front.get("cwd") and agent(front):
            found.add(root(front["cwd"]))
    return found


reported = {}  # The last problem logged for each session, so it isn't logged every time.


def tidy():
    """Name each session that needs it, then sort them all."""
    sessions = list_sessions()
    for session in sessions:
        old = session["label"]
        if not made_up(old):
            continue
        try:
            roots = projects(session["session_id"])
            name = os.path.basename(roots.pop()).lstrip(".") if len(roots) == 1 else ""
            if not name:
                continue  # No agent yet, or several projects.
            now = {s["session_id"]: s["label"] for s in list_sessions()}
            if now.get(session["session_id"]) != old:
                continue  # Closed or renamed while we looked.
            if name.casefold() in {label.casefold() for label in now.values()}:
                continue  # The project already has a session.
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
