"""Check what gets named and what is left alone, with a pretend Rex."""
import io
import itertools
import os
import plistlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import rex_names as names


class Sessions(unittest.TestCase):
    def tidy(self, *sessions, generated=(), during=None, stale=None):
        """Each session is (label, [(program, folder, pane label), ...]). Returns the labels."""
        order = [dict(session_id=str(i), label=label) for i, (label, _) in enumerate(sessions)]
        defaults = {s["session_id"]: s["label"] for s in order if s["label"] in generated}
        if stale:
            defaults.update(stale)

        def rex(*args):
            if args[:2] == ("session", "ls"):
                return {"sessions": [dict(s) for s in order]}
            if args[:2] == ("session", "rename"):
                self.assertEqual(args[2], "--")
                next(s for s in order if s["session_id"] == args[3])["label"] = args[4]
            elif args[:2] == ("session", "move"):
                moved = next(s for s in order if s["session_id"] == args[2])
                order.remove(moved)
                order.insert(int(args[4]) - 1, moved)
            elif args[:2] == ("block", "ls"):
                if during:
                    during(order)
                panes = sessions[int(args[3])][1]
                if panes is None:
                    raise RuntimeError("closed")
                return {"blocks": [dict(block_id=str(i), label=p[2] if len(p) > 2 else "shell",
                                        flavor="x.terminal.shell") for i, p in enumerate(panes)]}
            elif args[:2] == ("block", "call"):
                program, folder, *_ = sessions[int(args[3])][1][int(args[5])]
                return {"foreground": {"name": program, "cwd": folder}}
            return {}

        names.reported.clear()
        with mock.patch.object(names, "rex", side_effect=rex), \
             mock.patch.object(names, "default_labels", return_value=defaults), \
             mock.patch.object(names, "root", side_effect=lambda folder: folder), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as self.out:
            names.tidy()
            names.tidy()
        return [s["label"] for s in order]

    def test_names_and_sorts(self):
        self.assertEqual(self.tidy(("zed", []), ("Beta", []), ("humming-summit", [("codex", "/x/proj")]),
                                   generated=("humming-summit",)),
                         ["Beta", "proj", "zed"])

    def test_quiet_oasis_is_a_generated_name(self):
        self.assertEqual(self.tidy(("quiet-oasis", [("codex", "/x/cassutt-iiim")]),
                                   generated=("quiet-oasis",)),
                         ["cassutt-iiim"])

    def test_any_generated_label_counts(self):
        self.assertEqual(self.tidy(("a new kind of generated name", [("codex", "/x/proj")]),
                                   generated=("a new kind of generated name",)), ["proj"])

    def test_stale_snapshot_cannot_override_current_label(self):
        self.assertEqual(self.tidy(("my-project", [("codex", "/x/proj")]),
                                   stale={"0": "quiet-oasis"}), ["my-project"])

    def test_hidden_folder_loses_its_dot(self):
        self.assertEqual(self.tidy(("dawn-moor", [("claude", "/x/.config")]),
                                   generated=("dawn-moor",)), ["config"])

    def test_agent_run_by_an_interpreter_counts(self):
        self.assertEqual(names.agent({"name": "node", "argv0": "node", "script": "/x/bin/pi"}), "pi")
        self.assertIsNone(names.agent({"name": "node", "argv0": "node", "script": "/x/pipes.js"}))

    def test_rex_with_nothing_open(self):
        with mock.patch.object(names, "rex", return_value={"sessions": None, "blocks": None}):
            self.assertEqual((names.list_sessions(), names.list_blocks("s")), ([], []))

    def test_chosen_names_stay(self):
        for label in ("client-work", "humming", "humming-work", "Humming-summit", "quiet-oasis"):
            with self.subTest(label):
                self.assertEqual(self.tidy((label, [("claude", "/x/proj")])), [label])

    def test_waits_for_an_agent(self):
        self.assertEqual(self.tidy(("arid-shoal", [("fish", "/x/proj")]),
                                   generated=("arid-shoal",)), ["arid-shoal"])

    def test_several_projects_or_a_taken_name_stay(self):
        for panes in ([("claude", "/a"), ("codex", "/b")], [("claude", "/a/same"), ("codex", "/b/same")]):
            self.assertEqual(self.tidy(("arid-shoal", panes), generated=("arid-shoal",)), ["arid-shoal"])
        for other in ([], [("claude", "/elsewhere/proj")],
                      [("claude", "/elsewhere/proj"), ("fish", "/proj")]):
            self.assertEqual(self.tidy(("arid-shoal", [("claude", "/proj")]), ("Proj", other),
                                       generated=("arid-shoal",)),
                             ["arid-shoal", "Proj"])
            self.assertEqual(self.out.getvalue().count("already named"), 1)

    def test_second_session_for_a_project_merges(self):
        for program in ("codex", "fish"):  # The first session may have no agent now.
            with self.subTest(program), mock.patch.object(names, "merge") as merge:
                self.tidy(("arid-shoal", [("claude", "/proj")]), ("Proj", [(program, "/proj")]),
                          generated=("arid-shoal",))
                merge.assert_called_with("0", "arid-shoal", "1")
        with mock.patch.object(names, "merge") as merge:
            self.tidy(("mine", [("claude", "/proj")]), ("proj", [("claude", "/proj")]))
            self.assertEqual(self.tidy(("arid-shoal", [("claude", "/arid-shoal")]),
                                       generated=("arid-shoal",)), ["arid-shoal"])
            merge.assert_not_called()

    def test_helpers_do_not_count(self):
        self.assertEqual(self.tidy(("arid-shoal", [("claude", "/a"), ("codex", "/b", "agent: Review")]),
                                   generated=("arid-shoal",)), ["a"])

    def test_rename_made_meanwhile_stays(self):
        def someone(order):
            order[0]["label"] = "Mine"
        self.assertEqual(self.tidy(("arid-shoal", [("claude", "/a")]),
                                   generated=("arid-shoal",), during=someone), ["Mine"])

    def test_one_closing_session_does_not_stop_the_rest(self):
        self.assertEqual(self.tidy(("arid-shoal", None), ("dawn-moor", [("claude", "/a")]),
                                   generated=("arid-shoal", "dawn-moor")), ["a", "arid-shoal"])
        self.assertEqual(self.out.getvalue().count("skipped"), 1)

    def test_every_order_sorts(self):
        for order in itertools.permutations(["a", "B", "c", "D"]):
            self.assertEqual(self.tidy(*((n, []) for n in order)), ["a", "B", "c", "D"])

    def test_root_without_git_is_the_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(names.root(folder), os.path.realpath(folder))

    def test_rex_is_never_started(self):
        done = mock.Mock(returncode=0, stdout="{}")
        with mock.patch.object(names.subprocess, "run", return_value=done) as run:
            names.rex("ls")
        self.assertEqual(run.call_args.args[0], ["rex", "--autostart=false", "ls"])

    def test_default_flag_is_read_from_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            database = log.with_suffix("") / "snapshot" / "snapshot.db"
            database.parent.mkdir(parents=True)
            with sqlite3.connect(database) as conn:
                conn.execute("CREATE TABLE sessions (id TEXT, label TEXT, label_is_default INTEGER)")
                conn.executemany("INSERT INTO sessions VALUES (?, ?, ?)", [
                    ("generated", "new-random-name", 1), ("manual", "quiet-oasis", 0),
                    ("unknown", "bad-flag", None),
                ])
            conn.close()
            with mock.patch.object(names, "rex", return_value={"log_path": str(log)}):
                self.assertEqual(names.default_labels(), {"generated": "new-random-name"})

    def test_missing_snapshot_is_not_created(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            database = log.with_suffix("") / "snapshot" / "snapshot.db"
            database.parent.mkdir(parents=True)
            with mock.patch.object(names, "rex", return_value={"log_path": str(log)}):
                with self.assertRaises(sqlite3.Error):
                    names.default_labels()
            self.assertFalse(database.exists())

    def test_unavailable_snapshot_prevents_renames(self):
        session = dict(session_id="s", label="quiet-oasis")
        with mock.patch.object(names, "list_sessions", return_value=[session]), \
             mock.patch.object(names, "default_labels", side_effect=sqlite3.OperationalError("missing")), \
             mock.patch.object(names, "projects") as projects:
            with self.assertRaises(sqlite3.OperationalError):
                names.tidy()
            projects.assert_not_called()


class Merge(unittest.TestCase):
    MOVES = [("window", "move", "-s", "old", "w2", "--to", "new"),
             ("window", "move", "-s", "old", "w1", "--to", "new", "--focus")]
    SELECT = ("-C", "app", "do", "session.select", "session_id=new", "window_id=w1", "--json")
    KILL = ("session", "kill", "old")

    def merge(self, owner="app", late=(), fail=None, agent_in="w1", renamed_after=None):
        """Returns the changes made, with Rex refusing any command that contains fail."""
        blocks = [dict(block_id="b1", window_id="w1", owner=owner), dict(block_id="b2", window_id="w2")]
        calls = []

        def rex(*args):
            if args[:2] == ("session", "inspect"):
                return {"active_window_id": "w1", "windows": [{"window_id": "w1"}, {"window_id": "w2"}]}
            if args[:2] == ("session", "ls"):
                renamed = renamed_after is not None and len(calls) >= renamed_after
                return {"sessions": [{"session_id": "old", "label": "Mine" if renamed else "arid-shoal"}]}
            if args[:2] == ("block", "ls"):
                return {"blocks": blocks or list(late)}
            if fail in args:
                raise RuntimeError("refused")
            calls.append(args)
            if args[:2] == ("window", "move"):
                blocks[:] = [b for b in blocks if b["window_id"] != args[4]]
            return {}
        names.emptied.clear()
        with mock.patch.object(names, "rex", side_effect=rex), \
             mock.patch.object(names, "agents", return_value=[(agent_in, "/proj")]), \
             mock.patch("sys.stdout", new_callable=io.StringIO):
            try:
                names.merge("old", "arid-shoal", "new")
            except (LookupError, RuntimeError):
                calls.append("failed")
        return calls

    def test_moves_every_tab_then_shows_the_active_one(self):
        self.assertEqual(self.merge(), [*self.MOVES, self.SELECT, self.KILL])

    def test_agent_moves_last_so_a_failed_merge_is_retried(self):
        self.assertEqual(self.merge(agent_in="w2"), [*self.MOVES[::-1], self.SELECT, self.KILL])
        self.assertEqual(self.merge(agent_in="w2", fail="w1"), ["failed"])

    def test_session_no_app_has_shown_does_not_take_over_the_app(self):
        self.assertEqual(self.merge(owner=None), [*self.MOVES, self.KILL])

    def test_app_that_refuses_does_not_stop_the_merge(self):
        self.assertEqual(self.merge(fail="do"), [*self.MOVES, self.KILL])

    def test_session_with_anything_left_is_never_killed(self):
        self.assertEqual(self.merge(late=[{"block_id": "new"}]), [*self.MOVES, self.SELECT])
        self.assertEqual(self.merge(fail="w1"), [self.MOVES[0], "failed"])

    def test_rename_during_the_merge_stops_it(self):
        self.assertEqual(self.merge(renamed_after=0), ["failed"])
        self.assertEqual(self.merge(renamed_after=1), [self.MOVES[0], "failed"])
        self.assertEqual(self.merge(renamed_after=3), [*self.MOVES, self.SELECT])

    def test_failed_close_is_retried(self):
        self.assertEqual(self.merge(fail="kill"), [*self.MOVES, self.SELECT, "failed"])
        session = {"session_id": "old", "label": "arid-shoal"}
        with mock.patch.object(names, "list_sessions", return_value=[session]), \
             mock.patch.object(names, "default_labels", return_value={"old": "arid-shoal"}), \
             mock.patch.object(names, "list_blocks", return_value=[]), \
             mock.patch.object(names, "rex") as rex:
            names.tidy()
        rex.assert_called_once_with(*self.KILL)
        self.assertEqual(names.emptied, set())


class Install(unittest.TestCase):
    def test_writes_a_launchd_file_with_this_machines_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            plist = Path(folder) / "new/x.plist"
            with mock.patch.object(names, "PLIST", plist), \
                 mock.patch.object(names, "LOG", Path(folder) / "logs/x.log"), \
                 mock.patch.object(names.sys, "platform", "darwin"), \
                 mock.patch.object(names, "stop_service"), \
                 mock.patch.object(names, "launchctl", return_value=mock.Mock(returncode=0)), \
                 mock.patch.object(names.shutil, "which", side_effect=lambda name: f"/some place/{name}"), \
                 mock.patch("sys.stdout", new_callable=io.StringIO):
                names.install()
                made = plistlib.loads(plist.read_bytes())
                names.uninstall()
            self.assertEqual(made["ProgramArguments"], ["/some place/rex-names", "run"])
            self.assertTrue(made["EnvironmentVariables"]["PATH"].startswith("/some place:"))
            self.assertFalse(plist.exists())


def process(pid, name, cwd="/proj"):
    return {"foreground": {"pid": pid, "name": name, "cwd": cwd}, "child": None, "ancestors": None}


class OwnPane(unittest.TestCase):
    SERVER = {8: "/x/codex-code-mode-host", 9: "/x/codex"}

    def find(self, panes, chain, folder="/proj", unreadable=()):
        def processes(session, block):
            if block in unreadable:
                raise RuntimeError("busy")
            return panes[block]
        listed = [dict(block_id=n, label="shell", session="s", session_id="S", flavor="x.terminal.shell")
                  for n in [*panes, *unreadable]]
        with mock.patch.object(names, "all_blocks", return_value=listed), \
             mock.patch.object(names, "processes", side_effect=processes), \
             mock.patch.object(names, "ancestors", return_value=chain), \
             mock.patch.object(names, "conversation_folder", return_value=folder):
            return names.own_pane()["block_id"]

    def test_parent_process_wins(self):
        self.assertEqual(self.find({"a": process(1, "codex"), "b": process(5, "claude")}, {5: "claude"}), "b")

    def test_shared_server_uses_the_window_in_its_folder(self):
        self.assertEqual(self.find({"a": process(1, "codex", "/other"), "b": process(2, "codex"),
                                    "c": process(3, "fish")}, self.SERVER), "b")

    def test_sandbox_without_ps_still_finds_the_window(self):
        with mock.patch.object(names.subprocess, "run", side_effect=PermissionError("ps")):
            self.assertEqual(names.ancestors(), {})
        with mock.patch.dict("os.environ", CODEX_THREAD_ID="t"):
            self.assertEqual(self.find({"a": process(1, "claude"), "b": process(2, "codex")}, {}), "b")

    def test_never_guesses(self):
        codex = process(2, "codex")
        for why, args in {
            "two windows": ({"a": process(1, "codex"), "b": codex}, self.SERVER),
            "another folder": ({"a": process(1, "codex", "/other")}, self.SERVER),
            "another agent": ({"a": process(1, "claude")}, self.SERVER),
            "not an agent": ({"b": codex}, {5: "zsh"}),
            "unknown folder": ({"b": codex}, self.SERVER, None),
            "unreadable pane": ({"b": codex}, self.SERVER, "/proj", ["a"]),
        }.items():
            with self.subTest(why), self.assertRaises(SystemExit):
                self.find(*args)

    def test_unlisted_session_stops_the_search_unless_it_closed(self):
        for left, fails in ((["A", "B"], True), (["B"], False)):
            answers = [["A", "B"], left]

            def sessions():
                return [dict(session_id=s, label=s) for s in answers.pop(0)]

            def blocks(session):
                if session == "A":
                    raise RuntimeError("busy")
                return [{"block_id": "b"}]
            with self.subTest(fails=fails), mock.patch.object(names, "list_sessions", side_effect=sessions), \
                 mock.patch.object(names, "list_blocks", side_effect=blocks):
                if fails:
                    self.assertRaises(RuntimeError, names.all_blocks)
                else:
                    self.assertEqual([b["block_id"] for b in names.all_blocks()], ["b"])

    def test_reads_the_folder_of_a_codex_conversation(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict("os.environ", CODEX_THREAD_ID="1" * 36, CODEX_HOME=home):
            log = Path(home) / f"sessions/2026/01/02/rollout-x-{'1' * 36}.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text('{"payload": {"cwd": "/proj"}}\n{}\n')
            self.assertEqual(names.conversation_folder(), "/proj")

    def test_reads_parents_from_ps(self):
        me = os.getpid()
        listing = f"    1     0 /sbin/launchd\n   50     1 /My Apps/codex\n{me} 50 python\n   60 1 other\n"
        with mock.patch.object(names.subprocess, "run", return_value=mock.Mock(stdout=listing)):
            self.assertEqual(names.ancestors(), {me: "python", 50: "/My Apps/codex", 1: "/sbin/launchd"})

    def test_unreadable_codex_conversation_has_no_folder(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict("os.environ", CODEX_THREAD_ID="0" * 36, CODEX_HOME=home):
            self.assertIsNone(names.conversation_folder())


class Title(unittest.TestCase):
    def title(self, label="shell", others=(), **env):
        mine = dict(block_id="b", label=label, window_id="w", session_id="s")
        panes = [mine] + [dict(mine, block_id=f"o{i}", label=n) for i, n in enumerate(others)]
        changes = []
        with mock.patch.object(names, "rex", side_effect=lambda *a: changes.append((a[0], a[-1]))), \
             mock.patch.object(names, "list_blocks", return_value=panes), \
             mock.patch.object(names, "own_pane", return_value=mine), \
             mock.patch.dict("os.environ", env, clear=True), \
             mock.patch("sys.argv", ["rex-title", "Fix  it"]), \
             mock.patch("sys.stdout", new_callable=io.StringIO):
            names.title()
        return changes

    def test_names_pane_and_tab(self):
        self.assertEqual(self.title(REX_BLOCK="x"), [("block", "Fix it"), ("window", "Fix it")])
        self.assertEqual(len(self.title(REX_SERVER="x")), 2)

    def test_shared_tab_stays_but_helpers_do_not_count(self):
        self.assertEqual(self.title(others=("shell",), REX_BLOCK="x"), [("block", "Fix it")])
        self.assertEqual(len(self.title(others=("agent: Review",), REX_BLOCK="x")), 2)

    def test_helpers_change_nothing(self):
        self.assertEqual(self.title(label="agent: Review", REX_BLOCK="x"), [])
        self.assertEqual(self.title(REX_BLOCK="x", REX_TITLE_OFF="1"), [])

    def test_outside_rex_changes_nothing(self):
        self.assertEqual(self.title(), [])


if __name__ == "__main__":
    unittest.main()
