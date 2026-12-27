"""Tests of our gitolite additions on their own: the triggers and the
remove-user command, with small stand-ins for gitolite.

Needs only bash, perl and git. The real gitolite runs in test_server.py.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

LOCAL = Path(__file__).resolve().parents[1] / "gitolite" / "local"

COMMON_PM = """package Gitolite::Common;
use Exporter 'import';
our @EXPORT = qw(_die);
sub _die { die 'FATAL: ', @_, "\\n" }
1;
"""

# Fedora has many of perl's own modules in packages of their own, which the
# server image may not have. A trigger that can't load one stops the server
# from starting, so allow only these.
MODULES_PM = """package OnlyTheseModules;
BEGIN { unshift @INC, sub {
    return if $_[1] =~ m{^(strict|warnings|Exporter|Gitolite/.*)\\.pm$};
    die "$_[1] may not be in the server image\\n";
} }
1;
"""

# Only admin may write to gitolite-admin; 'push' is a plain git push.
FAKE_GITOLITE = """#!/bin/sh
case $1 in
    access) [ "$4" = admin ] ;;
    push) shift; git push "$@" ;;
    query-rc) echo "$HOME/htpasswd" ;;
esac
"""

FAKE_HTPASSWD = """#!/bin/sh
[ "$1" = -D ] && sed -i "/^$3:/d" "$2"
"""


def setUpModule():
    for tool in ("bash", "perl", "git"):
        if not shutil.which(tool):
            raise unittest.SkipTest(f"{tool} is not installed")


class LocalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gitolite-local-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.www = self.tmp / "www"
        self.repos = self.tmp / "repositories"
        self.www.mkdir()
        self.repos.mkdir()
        (self.tmp / "env").write_text(
            f"WWW_ROOT={self.www}\nREPO_BASE={self.repos}\n"
            "WEB_URL=https://web\n")
        self.write("lib/Gitolite/Common.pm", COMMON_PM)
        self.write("lib/OnlyTheseModules.pm", MODULES_PM)
        self.write("bin/gitolite", FAKE_GITOLITE).chmod(0o755)
        self.write("bin/htpasswd", FAKE_HTPASSWD).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_")}
        self.env.update(
            HOME=str(self.tmp), COO_DATASERVER_ENV=str(self.tmp / "env"),
            GIT_CONFIG_NOSYSTEM="1", GL_REPO_BASE=str(self.repos),
            PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}")

    def write(self, path, text=""):
        f = self.tmp / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def run_(self, *args, check=True, **env):
        p = subprocess.run([str(a) for a in args], env=self.env | env,
                           text=True, cwd=self.tmp, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if check:
            self.assertEqual(p.returncode, 0, p.stdout)
        return p

    def perl(self, module, call, *argv, **env):
        """The message a trigger stops with, or "" if it lets this pass."""
        p = self.run_("perl", f"-I{self.tmp / 'lib'}", f"-I{LOCAL / 'lib'}",
                      "-MOnlyTheseModules",
                      f"-MGitolite::Triggers::{module}", "-e",
                      f"Gitolite::Triggers::{module}::{call}", *argv,
                      check=False, **env)
        self.assertEqual(p.returncode == 0, p.stdout == "", p.stdout)
        if p.returncode:
            self.assertIn("FATAL", p.stdout)
        return p.stdout


class KeyTest(LocalTest):
    def login(self, user, command):
        return self.perl("FlatKeys", "input('INPUT')", user,
                         SSH_ORIGINAL_COMMAND=command)

    def test_unconfirmed_keys_can_only_run_sskm(self):
        for kind in ("add", "del"):
            user = f"zzz-marked-for-{kind}-alice"
            for command in ("git-upload-pack 'run1'", "info", "", "sskmx",
                            "git-annex-shell 'configlist' '/run1'"):
                with self.subTest(kind=kind, command=command):
                    self.assertIn("isn't confirmed", self.login(user, command))
            self.assertEqual(self.login(user, "sskm"), "")
            self.assertEqual(self.login(user, f"sskm confirm-{kind} @pc"), "")

    def test_other_users_are_unaffected(self):
        for command in ("git-upload-pack 'run1'", "info", "",
                        "sskm add @pc", "ukm add bob@pc"):
            self.assertEqual(self.login("alice", command), "")
        self.assertIn("not allowed", self.login("alice", "sskm add @a_b"))
        self.assertIn("not allowed", self.login(
            "admin", "ukm add zzz-marked-for-add-bob"))


class NewDatasetTest(LocalTest):
    def dataset(self, name, owner):
        self.write(f"repositories/{name}.git/gl-creator", owner + "\n")

    def create(self, name, user="alice"):
        return self.perl("NewDataset", "pre_create('PRE_CREATE', @ARGV)",
                         name, user, "W")

    def test_below_a_dataset_only_for_its_owner(self):
        self.dataset("run1", "alice")
        self.write("repositories/old.git/HEAD")     # no owner recorded
        for name in ("run1/calib", "run1/a/b", "run2", "run10/x"):
            self.assertEqual(self.create(name), "", name)
        for name in ("run1/calib", "run1/a/b"):
            self.assertIn("belongs to 'alice'", self.create(name, "bob"))
        self.assertIn("run1", self.create("run1/x", "al"))
        self.assertIn("old", self.create("old/x"))

    def test_above_somebody_elses_dataset(self):
        self.dataset("beam/run1", "alice")
        self.assertEqual(self.create("beam"), "")
        self.assertIn("beam/run1", self.create("beam", "bob"))
        self.assertEqual(self.create("beam/run2", "bob"), "")

    def test_below_an_http_only_folder(self):
        self.write("www/photos/a/b.txt")
        self.assertIn("https://web/photos/", self.create("photos/run1"))
        (self.www / "code/.git").mkdir(parents=True)
        self.assertIn("HTTPS only", self.create("code/x/run1"))
        (self.www / "link").symlink_to("photos")
        self.assertIn("HTTPS only", self.create("link/run1"))
        # a folder that only groups datasets isn't plain data
        self.dataset("beam/run1", "bob")
        self.write("www/beam/run1/.git/config")
        self.write("www/beam/run1/data.txt")
        self.assertEqual(self.create("beam/run2"), "")

    def test_repositories_from_the_config_file(self):
        self.assertEqual(self.perl(
            "NewDataset", "pre_create('PRE_CREATE', 'testing')"), "")


class RemoveUserTest(LocalTest):
    def setUp(self):
        super().setUp()
        for k, v in (("user.name", "t"), ("user.email", "t@test"),
                     ("init.defaultBranch", "main")):
            self.run_("git", "config", "--global", k, v)
        self.admin = self.repos / "gitolite-admin.git"
        self.run_("git", "init", "-q", "--bare", self.admin)
        self.run_("git", "clone", "-q", self.admin, "work")
        for key in ("admin", "al", "al@pc", "alice", "alice@pc", "bob-alice",
                    "zzz-marked/zzz-marked-for-add-alice@new",
                    "zzz-marked/zzz-marked-for-del-alice@old",
                    "zzz-marked/zzz-marked-for-add-al@new"):
            self.write(f"work/keydir/{key}.pub", key)
        self.write("work/conf/roles.conf", "# Roles\n"
                   "@creators = admin alice al\n@uploaders = admin alice\n")
        self.run_("git", "-C", "work", "add", "-A")
        self.run_("git", "-C", "work", "commit", "-qm", "x")
        self.run_("git", "-C", "work", "push", "-q", "origin", "HEAD")
        self.passwords = self.write("htpasswd", "al:x\nalice:y\nadmin:z\n")

    def remove(self, *args, by="admin"):
        return self.run_("bash", LOCAL / "commands" / "remove-user", *args,
                         check=False, GL_USER=by)

    def show(self, *args):
        return self.run_("git", "-C", self.admin, *args).stdout

    def test_removes_everything_of_one_user(self):
        p = self.remove("alice")
        self.assertEqual(p.returncode, 0, p.stdout)
        keys = self.show("ls-tree", "-r", "--name-only", "HEAD", "keydir")
        self.assertEqual(set(keys.split()), {
            f"keydir/{k}.pub" for k in (
                "admin", "al", "al@pc", "bob-alice",
                "zzz-marked/zzz-marked-for-add-al@new")})
        roles = self.show("show", "HEAD:conf/roles.conf")
        self.assertRegex(roles, r"(?m)^@creators\s+=\s+admin al\s*$|"
                                r"^@creators\s+=\s+al admin\s*$")
        self.assertNotIn("alice", roles)
        self.assertEqual(self.passwords.read_text(), "al:x\nadmin:z\n")
        # again: nothing left, and no error
        p = self.remove("alice")
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_refusals_change_nothing(self):
        before = self.show("rev-parse", "HEAD")
        for args, by, message in (
                (("alice",), "bob", "only admins"),
                (("admin",), "admin", "yourself"),
                ((), "admin", "remove-user USER"),
                (("alice@pc",), "admin", "invalid user name"),
                (("al.*",), "admin", "invalid user name")):
            with self.subTest(args=args, by=by):
                p = self.remove(*args, by=by)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stdout)
        self.assertEqual(self.show("rev-parse", "HEAD"), before)
        self.assertIn("alice:y", self.passwords.read_text())


if __name__ == "__main__":
    unittest.main()
