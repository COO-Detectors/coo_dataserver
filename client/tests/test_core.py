"""Unit tests for tdata.core: no server, git-annex or network needed.

Run from the client folder (works the same on Linux, macOS and Windows):

    python -m unittest discover -s tests -v

A fake runner stands in for git, git-annex and ssh: it records every
command and answers from canned responses.
"""

import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tdata import cli, core  # noqa: E402
from tdata.core import Runner, Tdata, TdataError  # noqa: E402

# What gitolite's 'info' prints (copied from a real server, 3.6.15).
INFO_CREATOR = (
    "hello alice, this is git@abc123 running gitolite3 3.6.15-1.fc45 on git 2.56.1\n"
    "\n"
    " R   C\t[a-zA-Z0-9].*\n"
    " R W  \tgitolite-admin\n"
    " R W\trun42\n"
    " R\tbeam/run7\n"
    " R W\tBeam_Test_2024\n"
)
INFO_READER = (
    "hello bob, this is git@abc123 running gitolite3 3.6.15-1.fc45 on git 2.56.1\n"
    "\n"
    " R    \t[a-zA-Z0-9].*\n"
    " R\trun42\n"
)


class FakeRunner(Runner):
    """Records commands; answers git config, ssh and rev-parse from tables."""

    def __init__(self, info=INFO_CREATOR, config=None, toplevel=None,
                 web_only="", refs=("HEAD",), missing="100\n200\n",
                 branch="main", log="", changes="", origin_refs="",
                 merge_base="", fail=(), others="", ancestor=False):
        super().__init__(out=self._out)
        self.env = {}                    # don't inherit the tester's ssh setup
        self.ssh_given = False
        self.calls = []
        self.cwds = []                   # folder of each call
        self.lines = []
        self.info = info
        self.cfg = {"tdata.server": "ssh://git@data.example.org:2222",
                    "user.name": "Alice", "user.email": "alice@example.org"}
        self.cfg.update(config or {})
        self.toplevel = toplevel
        self.web_only = web_only
        self.refs = set(refs)            # refs 'rev-parse --verify' finds
        self.branch = branch
        self.log = log                   # 'git log' of commits not sent
        self.changes = changes           # 'git status --short'
        self.origin_refs = origin_refs   # what 'git fetch' found
        self.merge_base = merge_base     # history shared with the server
        self.ancestor = ancestor         # does main have synced/main?
        self.others = others             # 'git ls-files --others -z'
        self.fail = tuple(fail)          # a command that fails
        self.missing = missing           # 'annex find --not --in=here' sizes

    def _out(self, line):
        self.lines.append(line)

    def output(self):
        return "\n".join(self.lines)

    def _ssh_config(self, *scope, cwd=None):
        return ""

    def ran(self, *prefix):
        """Index of the first recorded command starting with prefix, or -1."""
        for i, (args, _) in enumerate(self.calls):
            if tuple(args[:len(prefix)]) == prefix:
                return i
        return -1

    def run(self, args, cwd=None, check=True, capture=False, quiet=False,
            input=None):
        args = list(args)
        self.calls.append((args, input))
        self.cwds.append(cwd)
        result = ""
        if self.fail and tuple(args[:len(self.fail)]) == self.fail:
            raise TdataError("connection lost")
        if args[:2] == ["git", "config"] and "--get" in args:
            value = self.cfg.get(args[-1])
            if value is None:
                if check:
                    raise TdataError("config not set")
                value = ""
            result = value
        elif args[:3] == ["git", "annex", "find"] and "--in=here" in args:
            result = self.missing
        elif args[:2] == ["git", "symbolic-ref"] and "--short" in args:
            result = self.branch
        elif "ls-files" in args:
            result = self.others
        elif args[:2] == ["git", "for-each-ref"]:
            result = self.origin_refs
        elif args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return 0 if self.ancestor else 1
        elif args[:2] == ["git", "merge-base"]:
            result = self.merge_base
        elif args[:2] == ["git", "log"]:
            result = self.log
        elif args[:2] == ["git", "status"]:
            result = self.changes
        elif args[:3] == ["git", "diff", "--cached"]:
            return 1                     # "there are staged changes"
        elif args[:2] == ["git", "rev-parse"] and "--verify" in args:
            result = args[-1] if args[-1] in self.refs else ""
        elif args[:2] == ["git", "rev-parse"]:
            result = str(self.toplevel) if self.toplevel else ""
        elif args[0] not in ("git",):       # ssh
            command = args[-1]
            if command == "info":
                result = self.info
            elif command == "web-only":
                result = self.web_only
        return result if capture else 0


def make(**kw):
    r = FakeRunner(**kw)
    return Tdata(r), r


class TestRights(unittest.TestCase):
    def test_creator(self):
        td, _ = make()
        user, can_create, repos = td.rights()
        self.assertEqual(user, "alice")
        self.assertTrue(can_create)
        # gitolite-admin and the wildcard pattern are not datasets
        self.assertEqual(repos, {"run42": "RW", "beam/run7": "R",
                                 "Beam_Test_2024": "RW"})

    def test_reader(self):
        td, _ = make(info=INFO_READER)
        user, can_create, repos = td.rights()
        self.assertEqual(user, "bob")
        self.assertFalse(can_create)
        self.assertEqual(repos, {"run42": "R"})

    def test_garbage_from_server(self):
        td, _ = make(info="Permission denied\n")
        with self.assertRaises(TdataError):
            td.whoami()

    def test_whoami(self):
        self.assertEqual(make()[0].whoami(), "alice")


class TestNamesAndUrls(unittest.TestCase):
    def test_repo_name_from_url(self):
        n = Tdata._repo_name
        self.assertEqual(n("ssh://git@host:2222/run42"), "run42")
        self.assertEqual(n("ssh://git@host/beam/run7.git"), "beam/run7")
        self.assertEqual(n("git@host:run42"), "run42")
        self.assertEqual(n("git@host:beam/run7.git"), "beam/run7")

    def test_url_ssh(self):
        td, _ = make()
        self.assertEqual(td.url("run42"), "ssh://git@data.example.org:2222/run42")

    def test_url_scp_style(self):
        td, _ = make(config={"tdata.server": "git@data.example.org:"})
        self.assertEqual(td.url("run42"), "git@data.example.org:run42")

    def test_prefix(self):
        td, _ = make(config={"tdata.prefix": "data/"})
        self.assertEqual(td.repo_path("run42"), "data/run42")
        self.assertEqual(td.repo_path("data/run42"), "data/run42")

    def test_bad_names(self):
        td, _ = make()
        self.assertEqual(td.repo_path("beam_test_2024"), "beam_test_2024")
        self.assertEqual(td.repo_path("Run_42"), "Run_42")
        for bad in ["", "-x", "_x", "a b", "../etc", "x/../y",
                    "gitolite-admin", "run;rm"]:
            with self.subTest(bad=bad), self.assertRaises(TdataError):
                td.repo_path(bad)

    def test_no_server_configured(self):
        td, r = make()
        del r.cfg["tdata.server"]
        with self.assertRaises(TdataError) as e:
            td.url("run42")
        self.assertIn("tdata config server", str(e.exception))

    def test_set_server(self):
        td, r = make()
        td.set_server("ssh://git@host:2222/")
        self.assertEqual(r.calls[-1][0][-1], "ssh://git@host:2222")
        td.set_server("git@host:")
        for bad in ["host", "http://host", "git@ho st"]:
            with self.subTest(bad=bad), self.assertRaises(TdataError):
                td.set_server(bad)


class TestSsh(unittest.TestCase):
    def test_argv(self):
        td, _ = make()
        self.assertEqual(td._ssh("info"),
                         ["ssh", "-p", "2222", "git@data.example.org", "info"])

    def test_uses_git_ssh_command(self):
        td, r = make()
        r.env["GIT_SSH_COMMAND"] = "ssh -i /keys/id -o BatchMode=yes"
        argv = td._ssh("htpasswd")
        self.assertEqual(argv[:5], ["ssh", "-i", "/keys/id", "-o", "BatchMode=yes"])
        self.assertEqual(argv[-1], "htpasswd")

    def test_runner_tells_annex_to_use_git_ssh(self):
        with (mock.patch.dict(os.environ, {}, clear=True),
              mock.patch.object(Runner, "_ssh_config", return_value="")):
            r = Runner(batch=True)
        self.assertEqual(r.env["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")
        self.assertEqual(r.env["GIT_ANNEX_USE_GIT_SSH"], "1")
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "myssh"}, clear=True):
            r = Runner(batch=True)
        self.assertEqual(r.env["GIT_SSH_COMMAND"], "myssh")

    def test_window_never_waits_for_a_passphrase(self):
        on = " -o BatchMode=yes"
        win = "C:/Windows/System32/OpenSSH/ssh.exe"
        for given, want in (
                (win, win + on),
                ("C:\\Windows\\OpenSSH\\SSH.EXE",
                 "C:\\Windows\\OpenSSH\\SSH.EXE" + on),
                ('"C:/Program Files/Git/usr/bin/ssh.exe" -i k',
                 '"C:/Program Files/Git/usr/bin/ssh.exe" -i k' + on),
                ("ssh -i k", "ssh -i k" + on),
                ("ssh -o batchmode=no", "ssh -o batchmode=no"),
                ("plink.exe -batch", "plink.exe -batch"),
                ("", "ssh" + on)):
            with (self.subTest(given=given),
                  mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": given},
                                  clear=True),
                  mock.patch.object(Runner, "_ssh_config", return_value="")):
                self.assertEqual(Runner(batch=True).env["GIT_SSH_COMMAND"],
                                 want)
                # a terminal can ask
                self.assertEqual(Runner().env["GIT_SSH_COMMAND"], given)

    def test_split_command(self):
        for command, want in (
                ("C:/Windows/ssh.exe -p 1", ["C:/Windows/ssh.exe", "-p", "1"]),
                ("C:\\Windows\\ssh.exe", ["C:\\Windows\\ssh.exe"]),
                ('"C:/Program Files/ssh.exe" -v',
                 ["C:/Program Files/ssh.exe", "-v"]),
                ("'C:\\Program Files\\ssh.exe'",
                 ["C:\\Program Files\\ssh.exe"])):
            with self.subTest(command):
                self.assertEqual(core.split_command(command, True), want)
        self.assertEqual(core.split_command("ssh -i 'a b'", False),
                         ["ssh", "-i", "a b"])


class TestSshSetting(unittest.TestCase):
    """Which ssh do git, git-annex and tdata itself use? (real git)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "gitconfig").write_text("")
        env = {k: v for k, v in os.environ.items()
               if k not in ("GIT_SSH", "GIT_SSH_COMMAND",
                            "GIT_ANNEX_USE_GIT_SSH")}
        env.update(GIT_CONFIG_GLOBAL=str(self.tmp / "gitconfig"),
                   GIT_CONFIG_NOSYSTEM="1",
                   GIT_CEILING_DIRECTORIES=str(self.tmp))
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        cwd = os.getcwd()               # not in this repository
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)

    def configure(self, value):
        subprocess.run(["git", "config", "--global", "core.sshCommand",
                        value], check=True)

    def test_nothing_set(self):
        r = Runner()
        self.assertNotIn("GIT_SSH_COMMAND", r.env)
        self.assertNotIn("GIT_ANNEX_USE_GIT_SSH", r.env)

    def test_core_sshcommand(self):
        self.configure("C:/W/ssh.exe")
        r = Runner()
        self.assertEqual(r.env["GIT_SSH_COMMAND"], "C:/W/ssh.exe")
        self.assertEqual(r.env["GIT_ANNEX_USE_GIT_SSH"], "1")
        self.assertEqual(Runner(batch=True).env["GIT_SSH_COMMAND"],
                         "C:/W/ssh.exe -o BatchMode=yes")

    def test_order_is_the_same_as_gits(self):
        os.environ["GIT_SSH"] = "/a b/ssh"
        self.assertEqual(Runner(batch=True).env["GIT_SSH_COMMAND"],
                         "'/a b/ssh' -o BatchMode=yes")
        self.configure("from-config")
        self.assertEqual(Runner().env["GIT_SSH_COMMAND"], "from-config")
        os.environ["GIT_SSH_COMMAND"] = "from-env"
        self.assertEqual(Runner().env["GIT_SSH_COMMAND"], "from-env")

    def test_the_current_folders_setting_does_not_count(self):
        """tdata may be started inside an unrelated repository."""
        subprocess.run(["git", "init", "-q", "here"], check=True)
        os.chdir("here")
        subprocess.run(["git", "config", "core.sshCommand", "from-here"],
                       check=True)
        self.assertNotIn("GIT_SSH_COMMAND", Runner().env)
        self.configure("from-global")
        self.assertEqual(Runner().env["GIT_SSH_COMMAND"], "from-global")
        d = self.tmp / "d"
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        show = [sys.executable, "-c",
                "import os; print(os.environ['GIT_SSH_COMMAND'])"]
        self.assertEqual(Runner().run(show, cwd=d, capture=True, quiet=True),
                         "from-global")
        subprocess.run(["git", "config", "core.sshCommand", "from-d"],
                       cwd=d, check=True)
        self.assertEqual(Runner().run(show, cwd=d, capture=True, quiet=True),
                         "from-d")

    def test_a_datasets_own_setting(self):
        self.configure("ssh -i all")
        d = self.tmp / "d"
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        subprocess.run(["git", "config", "core.sshCommand", "ssh -i k"],
                       cwd=d, check=True)
        show = [sys.executable, "-c",
                "import os; print(os.environ['GIT_SSH_COMMAND'])"]
        for batch, extra in ((False, ""), (True, " -o BatchMode=yes")):
            r = Runner(batch=batch)
            self.assertEqual(
                r.run(show, cwd=d, capture=True, quiet=True),
                "ssh -i k" + extra)
            self.assertEqual(
                r.run(show, cwd=self.tmp, capture=True, quiet=True),
                "ssh -i all" + extra)
        os.environ["GIT_SSH_COMMAND"] = "from-env"
        self.assertEqual(Runner().run(show, cwd=d, capture=True, quiet=True),
                         "from-env")


class TestClashMessage(unittest.TestCase):
    """People paste the commands in it, whatever other people's files are
    called."""

    def message(self, *names, main="origin/main"):
        return Tdata._clash_message("/d", main, dict.fromkeys(names, True))

    def test_ordinary_names_get_a_command(self):
        for name in ("a.txt", "dir/a b.txt", "scan_Ω (2)+x=1,@5-é.txt"):
            self.assertIn(f'  git checkout origin/main -- "{name}"\n',
                          self.message(name))

    def test_names_a_shell_would_change_do_not(self):
        for name in ('a"b', "a'b", "a$b", "a`b", "a%b", "a!b", "a^b", "a&b",
                     "a|b", "a;b", "a\\b", "a\nb", "a\x1bb", "a\u202eb",
                     "a*b", "a<b"):
            with self.subTest(name=name):
                text = self.message("good.txt", name)
                self.assertIn('-- "good.txt"\n', text)
                self.assertEqual(text.count("git checkout"), 2)
                self.assertIn("git checkout origin/main -- FILE", text)
                self.assertNotIn(f'"{name}"', text)
                self.assertNotRegex(text, r"[\x00-\x09\x0b-\x1f\u202e]")
                self.assertIn("  a", text)          # but it is named

    def test_deleted_files_and_branch_names(self):
        text = Tdata._clash_message("/d", "origin/main", {"a$b": False})
        self.assertIn("git rm -q -- FILE", text)
        self.assertNotIn("$(x)", self.message(
            "a", main="origin/m$(x)").partition("run in")[2])


class TestEncoding(unittest.TestCase):
    """git, git-annex and the server use UTF-8. Python would use Windows'
    own code page there unless told otherwise."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "gitconfig").write_text("")
        popen = subprocess.Popen

        def on_windows(*args, **kw):
            if kw.get("text") and not kw.get("encoding"):
                kw["encoding"] = "cp1252"
            return popen(*args, **kw)

        for p in (mock.patch.dict(os.environ, {
                      "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
                      "GIT_CONFIG_NOSYSTEM": "1"}),
                  mock.patch.object(core.subprocess, "Popen", on_windows)):
            p.start()
            self.addCleanup(p.stop)

    def test_folder_names(self):
        d = self.tmp / "José Á" / "run Ω"
        d.mkdir(parents=True)
        r = Runner(out=lambda line: None)
        r.git("init", "-q", cwd=d)
        r.git("config", "annex.uuid", "x", cwd=d)
        self.assertTrue(Tdata(r).dataset_dir(d).samefile(d))

    def test_input_and_output(self):
        echo = [sys.executable, "-c", "import sys; "
                "sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        names = "scan Ω.fits\0µm é.fits\0"
        self.assertEqual(Runner().run(echo, input=names, capture=True,
                                      quiet=True), names)

    def test_web_password(self):
        r = Runner(out=lambda line: None)
        td = Tdata(r)
        got = self.tmp / "got"
        save = [sys.executable, "-c", "import sys; open(sys.argv[1], 'wb')"
                ".write(sys.stdin.buffer.read())", str(got)]
        with (mock.patch.object(td, "whoami", return_value="alice"),
              mock.patch.object(td, "_ssh", return_value=save)):
            td.web_password("pässwörd-Ω-1")
        self.assertEqual(got.read_bytes().strip(), "pässwörd-Ω-1".encode())

    def test_ssh_setting(self):
        ssh = "C:/José Á/ssh.exe"
        (self.tmp / "gitconfig").write_text(
            f'[core]\n\tsshCommand = "{ssh}"\n', encoding="utf-8")
        self.assertEqual(Runner().env["GIT_SSH_COMMAND"], ssh)

    def test_printing_to_a_file_or_pipe(self):
        """The terminal shows everything, but a pipe has the code page."""
        with mock.patch.dict(os.environ, {
                "PYTHONIOENCODING": "cp1252",
                "PYTHONPATH": str(Path(core.__file__).parents[1])}):
            p = subprocess.run(
                [sys.executable, "-c", "from tdata import cli, core; "
                 "core.Tdata.list = lambda td: td.r.out('run \\u03a9'); "
                 "cli.main(['list'])"], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(p.stdout.strip(), b"run ?")


class TestWebPassword(unittest.TestCase):
    def test_too_short(self):
        td, r = make()
        for bad in ["", "short", "two\nlines-long"]:
            with self.subTest(bad=bad), self.assertRaises(TdataError):
                td.web_password(bad)
        self.assertEqual(r.ran("ssh"), -1)

    def test_sends_on_stdin(self):
        td, r = make()
        self.assertEqual(td.web_password("correct-horse-42"), "alice")
        sent = [inp for args, inp in r.calls if args[-1] == "htpasswd"]
        # on stdin, never on the command line
        self.assertEqual(sent, ["correct-horse-42\n"])
        self.assertFalse(any("correct-horse" in " ".join(a) for a, _ in r.calls))


class TestList(unittest.TestCase):
    def test_output(self):
        td, r = make(web_only="photos\thttps://data.example.org/photos/\n")
        td.list()
        out = r.output()
        self.assertIn("you can create datasets", out)
        self.assertRegex(out, r"read/write\s+run42")
        self.assertRegex(out, r"read only\s+beam/run7")
        self.assertRegex(out, r"web only\s+photos")
        self.assertNotIn("gitolite-admin", out)
        self.assertNotIn("[a-zA-Z0-9]", out)


class WithTools(unittest.TestCase):
    """Base: pretend git exists, run in a temporary folder."""

    def setUp(self):
        p = mock.patch.object(core.shutil, "which", return_value="/usr/bin/git")
        p.start()
        self.addCleanup(p.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))


class TestCreate(WithTools):
    def test_refused_without_creator_role(self):
        td, r = make(info=INFO_READER)
        target = self.tmp / "new"
        with self.assertRaises(TdataError) as e:
            td.create("new", target)
        self.assertIn("roles add bob creators", str(e.exception))
        self.assertFalse(target.exists())             # nothing touched
        self.assertEqual(r.ran("git", "init"), -1)

    def test_creator_pushes_and_stays_a_normal_copy(self):
        td, r = make()
        target = self.tmp / "new"
        target.mkdir()
        (target / "a.txt").write_text("x")
        td.create("new", target, "msg")
        self.assertGreaterEqual(r.ran("git", "init"), 0)
        self.assertGreaterEqual(r.ran("git", "push"), 0)
        attrs = (target / ".gitattributes").read_text()
        self.assertIn("* -text\n", attrs)          # no CRLF conversion
        self.assertIn("annex.largefiles=", attrs)
        # neutral description, not user@hostname:path
        init = r.calls[r.ran("git", "annex", "init")][0]
        self.assertEqual(init[-1], "alice's original copy")
        # the original copy is not made private or untrusted
        self.assertEqual(r.ran("git", "config", "annex.private"), -1)
        self.assertEqual(r.ran("git", "annex", "untrust"), -1)
        # new datasets use main
        self.assertGreaterEqual(
            r.ran("git", "symbolic-ref", "HEAD", "refs/heads/main"), 0)
        self.assertIn("main", r.calls[r.ran("git", "push")][0])

    def test_confirm(self):
        target = self.tmp / "new"
        (target / "sub").mkdir(parents=True)
        (target / "a.bin").write_bytes(b"x" * 1500)
        (target / "sub" / "b.bin").write_bytes(b"x" * 500)
        td, r = make()
        asked = []
        self.assertIsNone(td.create("new", target,
                                    confirm=lambda w: asked.append(w)))
        self.assertIn("2 files, 2.0 kB", asked[0])
        self.assertIn(str(target.resolve()), asked[0])
        self.assertEqual(r.ran("git", "init"), -1)      # nothing touched
        self.assertFalse((target / ".gitattributes").exists())
        self.assertIsNotNone(td.create("new", target, confirm=lambda w: True))
        self.assertGreaterEqual(r.ran("git", "push"), 0)

    # ---- names that are taken ----

    def test_existing_dataset_is_refused(self):
        for name in ("run42", "beam/run7", "run42.git"):
            with self.subTest(name=name):
                td, r = make()
                target = self.tmp / "new"
                with self.assertRaisesRegex(TdataError, "already is a dataset"):
                    td.create(name, target)
                self.assertFalse(target.exists())       # nothing touched
                self.assertEqual(r.ran("git", "init"), -1)

    def test_web_only_name_is_refused(self):
        td, r = make(web_only="photos\thttps://example.org/photos/\n")
        with self.assertRaisesRegex(TdataError, "https://example.org/photos/"):
            td.create("photos", self.tmp / "new")
        self.assertEqual(r.ran("git", "init"), -1)

    # ---- continuing after an interruption ----

    def interrupted(self, origin=None, **kw):
        """A folder where 'create' stopped, and a client to continue it."""
        target = self.tmp / "new"
        (target / ".git").mkdir(parents=True, exist_ok=True)
        config = {"tdata.creating": "true"}
        if origin:
            config["remote.origin.url"] = (
                f"ssh://git@data.example.org:2222/{origin}")
        return target, *make(config=config, **kw)

    def test_other_repositories_are_refused(self):
        target, td, r = self.interrupted()
        del r.cfg["tdata.creating"]
        with self.assertRaisesRegex(TdataError, "already a git repository"):
            td.create("new", target)

    def test_marked_while_running(self):
        td, r = make(fail=("git", "annex", "copy"))
        with self.assertRaises(TdataError) as e:
            td.create("new", self.tmp / "new")
        self.assertIn("connection lost", str(e.exception))
        self.assertIn("run the same 'tdata create' again", str(e.exception))
        self.assertGreater(r.ran("git", "config", "tdata.creating", "true"), 0)
        unset = ("git", "config", "--unset", "tdata.creating")
        self.assertEqual(r.ran(*unset), -1)
        td, r = make()
        td.create("new", self.tmp / "new")
        self.assertGreater(r.ran(*unset), r.ran("git", "annex", "sync"))

    def test_continue_before_the_first_commit(self):
        target, td, r = self.interrupted(refs=[])
        td.create("new", target)
        self.assertEqual(r.ran("git", "init"), -1)
        self.assertGreaterEqual(r.ran("git", "annex", "init"), 0)
        self.assertGreaterEqual(r.ran("git", "push"), 0)

    def test_continue_before_the_push(self):
        target, td, r = self.interrupted(origin="new")
        td.create("new", target)
        # set-up isn't repeated once there's a commit
        self.assertEqual(r.ran("git", "annex", "init"), -1)
        self.assertEqual(r.ran("git", "remote", "add"), -1)
        self.assertGreaterEqual(r.ran("git", "push"), 0)

    def test_continue_the_upload(self):
        target, td, r = self.interrupted(
            origin="run42", origin_refs="refs/remotes/origin/main",
            merge_base="a" * 40)
        td.create("run42", target)
        self.assertEqual(r.ran("git", "push"), -1)     # already there
        self.assertGreaterEqual(r.ran("git", "annex", "copy"), 0)

    def test_continue_with_an_empty_dataset_on_the_server(self):
        target, td, r = self.interrupted(origin="run42")
        td.create("run42", target)
        self.assertGreaterEqual(r.ran("git", "push"), 0)

    def test_somebody_else_took_the_name(self):
        for kw in (dict(origin="run42", merge_base="",
                        origin_refs="refs/remotes/origin/main"),
                   dict(refs=[])):                    # not even committed
            with self.subTest(**kw):
                target, td, r = self.interrupted(**kw)
                with self.assertRaisesRegex(TdataError, "already is a dataset"):
                    td.create("run42", target)
                self.assertEqual(r.ran("git", "push"), -1)
                td.create("other", target)            # a free name is fine
                self.assertGreaterEqual(r.ran("git", "push"), 0)

    def test_cannot_change_the_name_after_the_push(self):
        target, td, r = self.interrupted(
            origin="run42", origin_refs="refs/remotes/origin/main",
            merge_base="a" * 40)
        with self.assertRaisesRegex(TdataError, "tdata create run42"):
            td.create("other", target)
        self.assertEqual(r.ran("git", "push"), -1)

    def test_update_and_status_know_about_it(self):
        target, td, r = self.interrupted(origin="new", toplevel=self.tmp)
        r.cfg["annex.uuid"] = "u"
        with self.assertRaisesRegex(TdataError, "tdata create"):
            td.update(target)
        td.status(target)
        self.assertIn("not completely on the server", r.output())
        r.cfg["remote.origin.url"] = "ssh://git@data.example.org:2222/run42"
        td.update(target)
        self.assertGreater(r.ran("git", "config", "--unset", "tdata.creating"),
                           r.ran("git", "annex", "sync"))

    # ---- git repositories inside the folder ----

    def test_nested_repositories_are_refused(self):
        others = "a.txt\0code/\0sub/my run/\0z.txt\0"
        target = self.tmp / "new"
        target.mkdir()
        td, r = make(others=others)
        with self.assertRaises(TdataError) as e:
            td.create("new", target)
        self.assertIn("\n  code\n  sub/my run\n", str(e.exception))
        self.assertNotIn("a.txt", str(e.exception))
        self.assertEqual(r.ran("git", "init"), -1)
        self.assertEqual(list(target.iterdir()), [])
        target, td, r = self.interrupted(origin="run42", others=others,
                                         toplevel=self.tmp)
        r.cfg["annex.uuid"] = "u"
        with self.assertRaisesRegex(TdataError, "sub/my run"):
            td.update(target)
        self.assertEqual(r.ran("git", "annex", "add"), -1)

    # ---- .gitattributes ----

    def test_existing_gitattributes_gets_our_rules(self):
        target = self.tmp / "new"
        (target / "sub").mkdir(parents=True)
        (target / "sub" / ".gitattributes").write_text("* text\n")
        ga = target / ".gitattributes"
        # with a byte order mark, and no newline at the end
        ga.write_bytes(b"\xef\xbb\xbf* text=auto\n*.csv annex.largefiles=nothing")
        td, r = make()
        td.create("new", target)
        self.assertEqual(ga.read_text().splitlines(), [
            "* annex.largefiles=largerthan=64kb",      # first: theirs wins
            "* text=auto",
            "*.csv annex.largefiles=nothing",
            "* -text",                                 # last: ours wins
            ".gitattributes annex.largefiles=nothing"])
        self.assertIn("added tdata's rules", r.output())
        self.assertIn(str(Path("sub") / ".gitattributes"), r.output())
        # not added twice
        again = core.with_our_attributes(ga.read_bytes())
        self.assertEqual(again, ga.read_bytes())

    def test_own_gitattributes_is_left_alone(self):
        ours = core.with_our_attributes(b"")
        self.assertEqual(core.with_our_attributes(ours), ours)

    def test_odd_gitattributes_is_refused(self):
        target = self.tmp / "new"
        (target / ".gitattributes").mkdir(parents=True)
        td, r = make()
        with self.assertRaisesRegex(TdataError, "ordinary file"):
            td.create("new", target)
        self.assertEqual(r.ran("git", "init"), -1)

    def test_needs_identity(self):
        td, r = make(config={"user.name": None})
        del r.cfg["user.name"]
        with self.assertRaises(TdataError) as e:
            td.create("new", self.tmp / "new")
        self.assertIn("user.name", str(e.exception))


class TestCheckout(WithTools):
    def test_a_dataset_cannot_switch_on_special_remotes(self):
        for i, action in enumerate((
                lambda td, d: td.checkout("run42", d),
                lambda td, d: td.checkout("run42", d, full_copy="daq1"),
                lambda td, d: td.create("new", d))):
            with self.subTest(i):
                td, r = make()
                action(td, self.tmp / f"d{i}")
                inits = [a for a, _ in r.calls
                         if list(a[:3]) == ["git", "annex", "init"]]
                self.assertEqual(len(inits), 1)
                self.assertIn("--no-autoenable", inits[0])

    def test_private_and_untrusted(self):
        td, r = make()
        td.checkout("run42", self.tmp / "run42")
        private = r.ran("git", "config", "annex.private", "true")
        init = r.ran("git", "annex", "init")
        untrust = r.ran("git", "annex", "untrust", "here")
        self.assertTrue(0 <= private < init < untrust,
                        "annex.private must be set before 'annex init'")
        self.assertGreaterEqual(r.ran("git", "annex", "get"), 0)

    def test_follows_server_branch(self):
        td, r = make()                   # clone checked out a branch
        td.checkout("run42", self.tmp / "run42")
        self.assertEqual(r.ran("git", "checkout"), -1)

    def test_server_head_names_missing_branch(self):
        td, r = make(refs=["refs/remotes/origin/master"])
        td.checkout("run42", self.tmp / "run42")
        i = r.ran("git", "checkout", "-q", "-B", "master")
        self.assertTrue(0 <= i < r.ran("git", "annex", "init"))

    def test_no_branch_at_all(self):
        td, _ = make(refs=[])
        with self.assertRaises(TdataError):
            td.checkout("run42", self.tmp / "run42")

    def test_download_size(self):
        td, _ = make(missing="1000\n2000000\nunknown\n\n")
        self.assertEqual(td.download_size(self.tmp), (2001000, 3, 1))

    def test_human_size(self):
        from tdata.core import human_size
        self.assertEqual(human_size(999), "999 bytes")
        self.assertEqual(human_size(1_200_000_000_000), "1.2 TB")
        self.assertEqual(human_size(5 * 10**18), "5000.0 PB")

    def test_asks_and_downloads(self):
        td, r = make(missing="1200000000000\n")
        asked = []
        td.checkout("run42", self.tmp / "run42",
                    confirm=lambda what: asked.append(what) or "yes")
        self.assertIn("1.2 TB in 1 file", asked[0])
        self.assertGreaterEqual(r.ran("git", "annex", "wanted", ".", "anything"), 0)
        self.assertGreaterEqual(r.ran("git", "annex", "get"), 0)

    def test_answer_no_keeps_names_only(self):
        td, r = make()
        td.checkout("run42", self.tmp / "run42", confirm=lambda w: "no")
        self.assertGreaterEqual(r.ran("git", "annex", "wanted", ".", "present"), 0)
        self.assertEqual(r.ran("git", "annex", "get"), -1)
        self.assertIn("file names only", r.output())

    def test_answer_always_stops_asking(self):
        td, r = make()
        td.checkout("run42", self.tmp / "run42", confirm=lambda w: "always")
        self.assertGreaterEqual(r.ran("git", "config", "--global",
                                      "tdata.askbeforedownload", "false"), 0)
        self.assertGreaterEqual(r.ran("git", "annex", "get"), 0)
        td2, r2 = make(config={"tdata.askbeforedownload": "false"})
        td2.checkout("run42", self.tmp / "run43",
                     confirm=lambda w: self.fail("asked again"))
        self.assertGreaterEqual(r2.ran("git", "annex", "get"), 0)

    def test_nothing_to_download_no_question(self):
        td, r = make(missing="")
        td.checkout("run42", self.tmp / "run42",
                    confirm=lambda w: self.fail("asked"))
        self.assertGreaterEqual(r.ran("git", "annex", "get"), 0)

    def test_cli_prompt(self):
        from tdata.cli import ask_download
        import contextlib, io
        for typed, want in [(["yes"], "yes"), (["N"], "no"), (["a"], "always"),
                            (["maybe", "y"], "yes")]:
            it = iter(typed)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ask_download("x", read=lambda p: next(it)), want)

        def eof(p):
            raise EOFError
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ask_download("x", read=eof), "no")

    def test_full_copy(self):
        td, r = make()
        td.checkout("run42", self.tmp / "run42", full_copy="daq1")
        self.assertEqual(r.ran("git", "config", "annex.private"), -1)
        self.assertEqual(r.ran("git", "annex", "untrust"), -1)
        init = r.ran("git", "annex", "init", "-q", "--no-autoenable",
                     "daq1 (full copy)")
        semi = r.ran("git", "annex", "semitrust", "here")
        get = r.ran("git", "annex", "get")
        report = r.ran("git", "annex", "sync", "--only-annex", "--no-content",
                       "origin")
        # trust is set before anything reaches the server
        self.assertTrue(0 <= init < semi < get < report)
        self.assertGreaterEqual(r.ran("git", "annex", "group", "here", "backup"), 0)
        self.assertGreaterEqual(r.ran("git", "annex", "wanted", "here", "standard"), 0)
        self.assertGreaterEqual(r.ran("git", "config", "tdata.fullcopy", "true"), 0)

    def test_full_copy_needs_write_access(self):
        td, r = make()
        with self.assertRaises(TdataError) as e:
            td.checkout("beam/run7", self.tmp / "run7", full_copy="daq1")
        self.assertIn("WRITERS alice", str(e.exception))
        self.assertEqual(r.ran("git", "clone"), -1)       # nothing downloaded

    def test_full_copy_label(self):
        td, _ = make()
        for bad in ["", "daq 1", "-x", "a/b"]:
            with self.subTest(bad=bad), self.assertRaises(TdataError):
                td.checkout("run42", self.tmp / "x", full_copy=bad)

    def test_no_data(self):
        td, r = make()
        td.checkout("run42", self.tmp / "run42", data=False)
        self.assertGreaterEqual(r.ran("git", "annex", "wanted", ".", "present"), 0)
        self.assertEqual(r.ran("git", "annex", "get"), -1)

    def test_refuses_non_empty_folder(self):
        td, _ = make()
        d = self.tmp / "busy"
        d.mkdir()
        (d / "f").write_text("x")
        with self.assertRaises(TdataError):
            td.checkout("run42", d)


class TestPull(WithTools):
    def test_checkout_pull_does_not_report(self):
        td, r = make(toplevel=self.tmp, config={"annex.uuid": "u-1", "annex.private": "true"})
        td.pull(self.tmp)
        self.assertEqual(r.ran("git", "annex", "sync", "--only-annex"), -1)

    def test_full_copy_pull_reports_back(self):
        td, r = make(toplevel=self.tmp, config={"annex.uuid": "u-1", "tdata.fullcopy": "true"})
        td.pull(self.tmp)
        self.assertTrue(0 <= r.ran("git", "annex", "get", "--auto")
                        < r.ran("git", "annex", "sync", "--only-annex"))
        td.status(self.tmp)
        self.assertIn("full copy, counted as a backup", r.output())


    def test_dropped_files_stay_dropped(self):
        """drop, pull and get against a stand-in that knows what is here."""
        files = {"big.bin", "sub/x y.bin", "sub/z.bin", "new.bin"}
        here = files - {"new.bin"}
        top = self.tmp.resolve()
        (top / "sub").mkdir()

        class Annex(FakeRunner):
            def run(self, args, cwd=None, input=None, **kw):
                super().run(args, cwd=cwd, input=input, **kw)
                if args[:2] != ["git", "annex"]:
                    return super().run(args, cwd=cwd, input=input, **kw)
                rel = Path(cwd).relative_to(top).as_posix()
                pre = "" if rel == "." else rel + "/"
                paths = [a for a in args[3:] if a in (".", "x y.bin")]
                hit = {f for f in files if f.startswith(pre)
                       and (paths != ["x y.bin"] or f == pre + "x y.bin")}
                if args[2] == "find":
                    if "--not" in args:
                        hit -= here
                    return "(a message)\n" + "".join(
                        f[len(pre):] + "\0" for f in sorted(hit))
                if args[2] == "drop":
                    here.difference_update(hit)
                if args[2] == "get":
                    here.update(input.split("\0")[:-1] if input else hit)
                return "" if kw.get("capture") else 0

        r = Annex(toplevel=top, config={"annex.uuid": "u-1"})
        td = Tdata(r)
        td.drop(["."], top / "sub")
        self.assertEqual(here, {"big.bin"})
        td.pull(top)
        self.assertEqual(here, {"big.bin", "new.bin"})
        self.assertIn("not downloaded: 2 files", r.output())
        td.status(top)
        self.assertIn("2 of them dropped here", r.output())
        td.get(["x y.bin"], top / "sub")       # wanted again from now on
        here.discard("sub/x y.bin")
        td.pull(top)
        self.assertEqual(here, files - {"sub/z.bin"})
        here.add("sub/z.bin")                  # a plain 'git annex get'
        td.pull(top)
        here.discard("sub/z.bin")
        td.pull(top)
        self.assertEqual(here, files)
        # a full copy keeps everything
        r.cfg["tdata.fullcopy"] = "true"
        td.drop(["."], top / "sub")
        self.assertIn("this is a full copy", r.output())
        td.pull(top)
        self.assertEqual(here, files)

    def test_does_not_commit_local_changes(self):
        td, r = make(toplevel=self.tmp, config={"annex.uuid": "u-1"})
        td.pull(self.tmp)
        self.assertIn("--no-commit", r.calls[r.ran("git", "annex", "sync")][0])

    def test_half_merge_is_undone(self):
        """Windows: git-annex merged into main but not into the files, and
        recorded the merge as done all the same."""
        adjusted = "adjusted/main(unlocked)"
        main, basis, head = ("refs/heads/main", f"refs/basis/{adjusted}",
                             f"refs/heads/{adjusted}")
        old = {main: "a" * 40, basis: "a" * 40, head: "b" * 40}
        new = {main: "c" * 40, basis: "c" * 40, head: "d" * 40}

        class Annex(FakeRunner):
            tree = "tree 1"

            def run(self, args, input=None, **kw):
                super().run(args, input=input, **kw)
                if args[:3] == ["git", "annex", "sync"]:
                    self.now, self.tree = dict(new), self.tree_after
                    raise TdataError("command failed (1)")
                if args[:2] == ["git", "rev-parse"] and "-q" in args:
                    return (self.tree if args[-1] == "HEAD^{tree}"
                            else self.now.get(args[-1], ""))
                if args[:2] == ["git", "update-ref"]:
                    words = input.split("\0")
                    assert words.pop() == ""
                    while words:
                        ref, to, before = words[:3]
                        del words[:3]
                        ref = ref.removeprefix("update ")
                        assert self.now[ref] == before
                        self.now[ref] = to
                return super().run(args, input=input, **kw)

        for command in ("pull", "update"):
            for tree, after in (("tree 1", old), ("tree 2", new)):
                with self.subTest(command=command, tree=tree):
                    r = Annex(toplevel=self.tmp, branch=adjusted,
                              changes=" M a.txt\n",
                              config={"annex.uuid": "u-1",
                                      "remote.origin.url": "ssh://git@"
                                      "data.example.org:2222/run42"})
                    r.now, r.tree_after = dict(old), tree
                    with self.assertRaises(TdataError):
                        getattr(Tdata(r), command)(self.tmp)
                    # files that did move on match the new records
                    self.assertEqual(r.now, after)

    def test_blocked_by_local_changes(self):
        class Blocked(FakeRunner):
            def run(self, args, **kw):
                if args[:3] == ["git", "annex", "sync"]:
                    raise TdataError("command failed (1)")
                return super().run(args, **kw)
        for changes, hint in ((" M a.txt\n", True), ("", False)):
            with self.subTest(changes=changes):
                r = Blocked(toplevel=self.tmp, config={"annex.uuid": "u-1"},
                            changes=changes)
                with self.assertRaises(TdataError) as e:
                    Tdata(r).pull(self.tmp)
                self.assertEqual("undo them here" in str(e.exception), hint)
                self.assertEqual(r.ran("git", "annex", "get"), -1)


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestClashes(WithTools):
    """The trial merge, with real git; git-annex's files are made by hand."""

    def git(self, *args, input=None):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1")
        for who in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{who}_NAME"] = "t"
            env[f"GIT_{who}_EMAIL"] = "t@example.org"
        return subprocess.run(["git", *args], cwd=self.tmp, env=env,
                              input=input, capture_output=True,
                              check=True).stdout.decode().strip()

    def commit(self, files, *parents):
        """files: {name: text, ("link", key) or ("pointer", key)}"""
        tree = b""
        for name, what in files.items():
            mode = "100644"
            if what[0] == "link":
                mode, what = "120000", f".git/annex/objects/x/{what[1]}"
            elif what[0] == "pointer":
                what = f"/annex/objects/{what[1]}\n"
            blob = self.git("hash-object", "-w", "--stdin",
                            input=what.encode())
            tree += f"{mode} blob {blob}\t{name}\0".encode()
        tree = self.git("mktree", "-z", input=tree)
        return self.git("commit-tree", tree, "-m", "x",
                        *(y for p in parents for y in ("-p", p)))

    def setUp(self):
        super().setUp()
        self.git("init", "-q")

    def test_what_clashes(self):
        k1, k2, k3 = (("link", k) for k in ("K1", "K2", "K3"))
        p1, p3 = ("pointer", "K1"), ("pointer", "K3")
        for name, base, ours, theirs, want in (
                ("nothing", "a", "a", "a", ({}, {})),
                ("only theirs", "a", "a", "b", ({}, {})),
                ("the same change", "a", "b", "b", ({}, {})),
                ("small", "a", "b", "c", ({"f x": True}, {})),
                ("small, deleted there", "a", "b", None, ({"f x": False}, {})),
                ("small, new on both", None, "b", "c", ({"f x": True}, {})),
                ("big", k1, k2, k3, ({}, {"f x": True})),
                # on an adjusted branch all big files differ from main's
                ("big, only theirs", k1, p1, k2, ({}, {})),
                ("big, unlocked", k1, p3, k2, ({}, {"f x": True})),
                ("big, deleted there", k1, p1, None, ({}, {})),
                ("small became big", "a", "b", k2, ({}, {"f x": True}))):
            with self.subTest(name):
                def tree(x, **more):
                    return {**({} if x is None else {"f x": x}), "g": "g",
                            **more}
                b = self.commit(tree(base))
                o = self.commit(tree(ours, o="o"), b)
                t = self.commit(tree(theirs, t="t"), b)
                self.assertEqual(
                    Tdata(Runner(out=lambda line: None))._clashes(
                        self.tmp, o, t), want)

    def test_unknown_commit(self):
        b = self.commit({"f": "f"})
        self.assertEqual(Tdata(Runner(out=lambda line: None))._clashes(
            self.tmp, b, "nosuch"), ({}, {}))

    def pull(self, clashes, command="pull", **kw):
        r = FakeRunner(toplevel=self.tmp, refs=(
            "HEAD", "refs/remotes/origin/main",
            "refs/remotes/origin/synced/main"), config={
                "annex.uuid": "u-1", "remote.origin.url":
                "ssh://git@data.example.org:2222/run42"}, **kw)
        td = Tdata(r)
        td._clashes = lambda d, *pair: clashes.get(pair, ({}, {}))
        try:
            getattr(td, command)(self.tmp)
        except TdataError as e:
            return r, str(e)
        return r, None

    def test_stops_before_merging_or_sending(self):
        ours = ("HEAD", "origin/main")
        for command in ("pull", "update"):
            r, error = self.pull({ours: ({"a b": True, "gone": False}, {})},
                                 command)
            self.assertIn('git checkout origin/main -- "a b"', error)
            self.assertIn('  gone   (deleted on the server)', error)
            # nothing after the commands: they get pasted
            self.assertIn('git rm -q -- "gone"\n', error)
            for step in ("sync", "merge", "copy", "get"):
                self.assertEqual(r.ran("git", "annex", step), -1, step)
        # git-annex keeps both versions of big files
        r, error = self.pull({ours: ({}, {"big": True})})
        self.assertIsNone(error)
        self.assertGreater(r.ran("git", "annex", "sync"), -1)

    def test_unmerged_changes_from_plain_git_annex(self):
        for pair in (("origin/main", "origin/synced/main"),
                     ("HEAD", "origin/synced/main")):
            clashes = {pair: ({"x": True}, {})}
            r, error = self.pull(clashes)
            self.assertIsNone(error)
            self.assertIn("waiting on the server", r.output())
            self.assertGreater(
                r.ran("git", "annex", "merge", "origin/main"), -1)
            self.assertEqual(r.ran("git", "annex", "sync"), -1)
            # merged on the server, but this copy hasn't caught up yet
            r, error = self.pull(clashes, ancestor=True)
            self.assertIsNone(error)
            self.assertNotIn("waiting", r.output())
            self.assertGreater(r.ran("git", "annex", "sync"), -1)
            # 'merge' doesn't resolve clashes of big files
            clashes["HEAD", "origin/main"] = ({}, {"big": True})
            r, error = self.pull(clashes)
            self.assertIn("  big\n", error)
            self.assertEqual(r.ran("git", "annex", "merge"), -1)


class TestSendFails(WithTools):
    """'git annex sync' fails: did everything arrive anyway? (real git)"""

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x",
                        *args], cwd=cwd or self.tmp / "d", check=True,
                       capture_output=True)

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "--bare", "server", cwd=self.tmp)
        self.git("init", "-q", "d", cwd=self.tmp)
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("remote", "add", "origin", str(self.tmp / "server"))
        self.git("commit", "-q", "--allow-empty", "-m", "1")
        self.git("branch", "git-annex")

    def send(self, *pushed):
        """Send, with a sync that pushes only these and then fails."""
        lines = []
        td = Tdata(Runner(out=lines.append))
        td._merge = lambda d: None

        def annex(*args, cwd=None, check=True, **kw):
            if args[0] != "sync":
                return 0
            if pushed:
                self.git("push", "-q", "origin", *pushed)
            if check:
                raise TdataError("sync failed")
            return 1
        td.r.annex = annex
        td._send(self.tmp / "d")
        return "\n".join(lines)

    def test_everything_arrived(self):
        self.assertIn("everything was sent", self.send("main", "git-annex"))

    def test_records_arrived_as_synced(self):
        self.assertIn("everything was sent",
                      self.send("main", "git-annex:synced/git-annex"))

    def test_something_is_missing(self):
        for i, pushed in enumerate((
                (), ("main",), ("git-annex",),
                ("main:synced/main", "git-annex"))):
            with self.subTest(pushed):
                # a new server each time (Windows can't delete git's files)
                server = self.tmp / f"server{i}"
                self.git("init", "-q", "--bare", str(server), cwd=self.tmp)
                self.git("remote", "set-url", "origin", str(server))
                with self.assertRaises(TdataError):
                    self.send(*pushed)

    def test_server_has_an_older_version(self):
        self.send("main", "git-annex")
        self.git("commit", "-q", "--allow-empty", "-m", "2")
        with self.assertRaises(TdataError):
            self.send("git-annex")


class TestGetDrop(WithTools):
    def test_paths_are_relative_to_the_folder(self):
        sub = self.tmp / "sub"
        sub.mkdir()
        td, r = make(toplevel=self.tmp, config={"annex.uuid": "u-1"})
        td.drop(["."], sub)
        td.get(["x.bin"], sub)
        for command in ("drop", "get"):
            i = r.ran("git", "annex", command)
            self.assertEqual(r.cwds[i], sub.resolve())

    def test_missing_folder(self):
        with self.assertRaises(TdataError) as e:
            Tdata(Runner(out=lambda line: None)).get(["x"], self.tmp / "nope")
        self.assertIn("there is no folder", str(e.exception))


class TestUpdate(WithTools):
    def dataset(self, info, url="ssh://git@data.example.org:2222/run42"):
        td, r = make(info=info, toplevel=self.tmp,
                     config={"annex.uuid": "u-1", "remote.origin.url": url})
        return td, r

    def test_reader_refused_before_commit(self):
        td, r = self.dataset(INFO_READER)
        with self.assertRaises(TdataError) as e:
            td.update(self.tmp)
        self.assertIn("can only read run42", str(e.exception))
        self.assertIn("perms run42 + WRITERS bob", str(e.exception))
        self.assertEqual(r.ran("git", "annex", "add"), -1)
        self.assertEqual(r.ran("git", "commit"), -1)

    def test_writer_sends(self):
        td, r = self.dataset(INFO_CREATOR)
        td.update(self.tmp, "m")
        copy = r.ran("git", "annex", "copy", "--to", "origin")
        merge = r.ran("git", "annex", "sync", "--no-commit", "--no-push")
        push = r.ran("git", "annex", "sync", "--no-pull")
        self.assertTrue(0 <= merge < copy < push,
                        "content must go before the push")

    def test_not_a_dataset(self):
        td, _ = make()
        with self.assertRaises(TdataError):
            td.update(self.tmp)

    def test_rights_for(self):
        td, _ = self.dataset(INFO_CREATOR)
        self.assertEqual(td.rights_for(self.tmp), ("alice", True, "RW"))
        td, _ = self.dataset(INFO_READER)
        self.assertEqual(td.rights_for(self.tmp), ("bob", False, "R"))
        td, _ = self.dataset(INFO_READER, url="ssh://git@x/secret")
        self.assertEqual(td.rights_for(self.tmp)[2], "")
        td, _ = make()
        self.assertIsNone(td.rights_for(self.tmp)[2])

    def test_status_shows_access(self):
        td, r = self.dataset(INFO_READER)
        td.status(self.tmp)
        self.assertIn("read only (as 'bob')", r.output())


    def test_status_shows_what_was_not_sent(self):
        def status(**kw):
            r = FakeRunner(toplevel=self.tmp,
                           config={"annex.uuid": "u-1"}, **kw)
            Tdata(r).status(self.tmp)
            log = r.calls[r.ran("git", "log")][0]
            self.assertIn("refs/remotes/origin/main..HEAD", log)
            return r.output()
        self.assertIn("no local changes", status())
        out = status(log="commit:mine\ncommit:more\n")
        self.assertIn("not on the server: 2 changes", out)
        self.assertNotIn("no local changes", out)
        # Windows: git-annex's own commit on the adjusted branch
        out = status(branch="adjusted/main(unlocked)",
                     log="commit:git-annex adjusted branch\n")
        self.assertIn("no local changes", out)
        # an error message isn't a commit
        self.assertIn("no local changes", status(log="fatal: bad revision\n"))
        out = status(changes=" M a.txt\n")
        self.assertIn("   M a.txt", out)
        self.assertNotIn("no local changes", out)


class TestRunner(unittest.TestCase):
    """The real runner, with Python itself as the command (any OS)."""

    def test_large_input_and_output(self):
        # prints a lot before it has read its input
        code = ("import sys; print('x' * 300_000); "
                "print(len(sys.stdin.read()))")
        out = Runner(out=lambda line: None).run(
            [sys.executable, "-c", code], capture=True, quiet=True,
            input="y" * 300_000)
        self.assertTrue(out.endswith("\n300000"))

    def py(self, code):
        return [sys.executable, "-c", code]

    def test_capture_and_stdin(self):
        r = Runner(out=lambda line: None)
        out = r.run(self.py("import sys; print(sys.stdin.read().upper())"),
                    capture=True, quiet=True, input="hello\n")
        self.assertEqual(out.strip(), "HELLO")

    def test_failure_raises(self):
        lines = []
        r = Runner(out=lines.append)
        with self.assertRaises(TdataError):
            r.run(self.py("import sys; print('boom'); sys.exit(3)"))
        self.assertIn("  boom", lines)
        self.assertEqual(r.run(self.py("import sys; sys.exit(3)"),
                               check=False, quiet=True), 3)

    def test_quiet_failure_says_why(self):
        r = Runner(out=lambda line: self.fail("quiet"))
        with self.assertRaises(TdataError) as e:
            r.run(self.py("print('Permission denied (publickey).'); exit(255)"),
                  capture=True, quiet=True)
        self.assertIn("command failed (255)", str(e.exception))
        self.assertIn("Permission denied (publickey).", str(e.exception))

    def test_program_that_ignores_its_input(self):
        r = Runner(out=lambda line: None)
        with self.assertRaises(TdataError) as e:
            r.run(self.py("import os; os.close(0); print('no'); exit(1)"),
                  capture=True, quiet=True, input="x" * 10_000_000)
        self.assertIn("no", str(e.exception))

    def test_missing_program(self):
        with self.assertRaises(TdataError) as e:
            Runner(out=lambda line: None).run(["no-such-program-xyz"])
        self.assertIn("not installed", str(e.exception))


class TestCli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_version(self):
        rc, out, _ = self.run_cli("--version")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), cli.__version__)

    def test_error_goes_to_stderr(self):
        with mock.patch.object(cli, "Tdata") as T:
            T.return_value.list.side_effect = TdataError("no server")
            rc, _, err = self.run_cli("list")
        self.assertEqual(rc, 1)
        self.assertIn("tdata: no server", err)

    def test_web_password_mismatch(self):
        with mock.patch.object(cli, "Tdata"), \
                mock.patch.object(cli.getpass, "getpass",
                                  side_effect=["one-password", "other-password"]):
            rc, _, err = self.run_cli("web-password")
        self.assertEqual(rc, 1)
        self.assertIn("do not match", err)


if __name__ == "__main__":
    unittest.main()
