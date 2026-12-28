"""Tests of server/annex-checkout on its own: which folders in the web root
it may change or delete, and which ones count as plain data (web-only).

Needs only bash, perl, git and util-linux (flock, setsid): no containers and no
git-annex: the test datasets are plain git repositories, and one test uses a
stand-in for git-annex.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "server" / "annex-checkout"
WEB_ONLY = REPO / "gitolite" / "local" / "commands" / "web-only"

# Stands in for git-annex: big.bin's content is on the server, and 'get'
# fails while the file 'broken' exists.
FAKE_ANNEX = """#!/bin/sh
echo "$*" >> "$HOME/annex-calls"
case $1 in
    init) git config annex.uuid here ;;
    get) [ -e "$HOME/broken" ] && { echo "no space left"; exit 1; }
         touch .git/have ;;
    find) [ -e .git/have ] || echo big.bin ;;
esac
"""


def setUpModule():
    for tool in ("bash", "perl", "git", "flock", "setsid"):
        if not shutil.which(tool):
            raise unittest.SkipTest(f"{tool} is not installed")


class WebCopyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="annex-checkout-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.www = self.tmp / "www"
        self.repos = self.tmp / "repositories"
        self.www.mkdir()
        self.repos.mkdir()
        settings = self.tmp / "env"
        settings.write_text(f"WWW_ROOT={self.www}\n"
                            f"REPO_BASE={self.repos}\n"
                            f"STATE_DIR={self.tmp / 'state'}\n"
                            "SHARE_DEFAULT=true\nWEB_URL=https://web\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_")}
        self.env.update(HOME=str(self.tmp), COO_DATASERVER_ENV=str(settings),
                        GIT_CONFIG_NOSYSTEM="1")
        for key, value in (("user.name", "t"), ("user.email", "t@test"),
                           ("init.defaultBranch", "main")):
            self.git("config", "--global", key, value)

    def cmd(self, *args):
        p = subprocess.run([str(a) for a in args], env=self.env, text=True,
                           cwd=self.tmp, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(p.returncode, 0, p.stdout)
        return p.stdout

    def git(self, *args):
        return self.cmd("git", *args)

    def worker(self, *args):
        return self.cmd("bash", SCRIPT, *args)

    def push(self, name, **files):
        """Commit files (NAME=text, stored as NAME.txt) to a dataset, which
        is created if needed."""
        bare = self.repos / f"{name}.git"
        if not bare.exists():
            self.git("init", "-q", "--bare", bare)
        work = Path(tempfile.mkdtemp(dir=self.tmp))
        self.git("clone", "-q", bare, work)
        for f, text in files.items():
            (work / f"{f}.txt").write_text(text)
        self.git("-C", work, "add", "-A")
        self.git("-C", work, "commit", "-qm", "x")
        self.git("-C", work, "push", "-q", "origin", "HEAD:main")
        shutil.rmtree(work)

    def share(self, name, on):
        self.git("--git-dir", self.repos / f"{name}.git", "config",
                 "httpshare.enabled", "true" if on else "false")

    def plain(self, path, text="precious"):
        f = self.www / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    # ---- git-annex content ----

    def test_failed_download_is_retried(self):
        annex = self.tmp / "bin" / "git-annex"
        annex.parent.mkdir()
        annex.write_text(FAKE_ANNEX)
        annex.chmod(0o755)
        self.env["PATH"] = f"{annex.parent}:{self.env['PATH']}"
        calls = self.tmp / "annex-calls"
        broken = self.tmp / "broken"
        broken.touch()
        self.push("run1", a="1")
        self.git("--git-dir", self.repos / "run1.git", "branch", "git-annex",
                 "main")
        out = self.worker("all")
        # nothing a dataset asks for is switched on
        self.assertRegex(calls.read_text(), r"(?m)^init .*--no-autoenable")
        self.assertIn("no space left", out)
        self.assertIn("no content for 1 file(s), will try again: big.bin", out)
        self.assertTrue((self.www / "run1/a.txt").exists())
        broken.unlink()
        self.assertNotIn("ERROR", self.worker("all"))   # nothing was pushed
        self.assertTrue((self.www / "run1/.git/have").exists())
        calls.unlink()
        self.worker("all")                              # nothing left to do
        self.assertFalse(calls.exists())

    # ---- plain folders ----

    def test_web_only_lists_plain_folders(self):
        for name in ("run1", "beam/run2", "deep/x/run3", "mixed/run4"):
            self.push(name, a="1")
        self.worker("all")
        self.plain("photos/a.txt")
        self.git("init", "-q", self.www / "code/tool")       # not a dataset
        self.plain("code/tool/a.txt")
        self.git("init", "-q", self.www / "own")
        self.plain("mixed/notes/b c.txt")
        (self.www / "empty").mkdir()
        out = self.cmd("sh", WEB_ONLY)
        self.assertEqual(out.splitlines(), [
            f"{x}\thttps://web/{x}/"
            for x in ("code", "empty", "mixed", "own", "photos")])

    # ---- the normal life of a web copy ----

    def test_created_updated_and_removed(self):
        self.push("run1", a="1")
        self.worker("all")
        self.assertEqual((self.www / "run1/a.txt").read_text(), "1")
        self.push("run1", a="2")
        self.worker("all")
        self.assertEqual((self.www / "run1/a.txt").read_text(), "2")
        self.share("run1", False)
        self.worker("all")
        self.assertFalse((self.www / "run1").exists())
        self.share("run1", True)
        self.worker("all")
        self.assertTrue((self.www / "run1/a.txt").exists())
        shutil.rmtree(self.repos / "run1.git")
        self.worker("all")
        self.assertFalse((self.www / "run1").exists())

    def test_removal_also_removes_empty_parents(self):
        self.push("beam/x/run1", a="1")
        self.worker("all")
        shutil.rmtree(self.repos / "beam")
        self.worker("all")
        self.assertFalse((self.www / "beam").exists())

    def test_stray_files_in_a_web_copy_are_cleaned(self):
        self.push("run1", a="1")
        self.worker("all")
        stray = self.plain("run1/sub/stray.txt")
        self.worker("all", "--force")
        self.assertFalse(stray.exists())

    def test_removal_keeps_modes_of_shared_content(self):
        """Web copies can hard-link the dataset's own (read-only) content;
        removing one must not make the original writable."""
        self.push("run1", a="1")
        self.worker("all")
        original = self.repos / "run1.git/content"
        original.write_text("data")
        original.chmod(0o444)
        folder = self.www / "run1/.git/annex/objects"
        folder.mkdir(parents=True)
        os.link(original, folder / "content")
        folder.chmod(0o555)
        self.share("run1", False)
        self.worker("all")
        self.assertFalse((self.www / "run1").exists())
        self.assertEqual(original.stat().st_mode & 0o777, 0o444)

    # ---- links ----

    def push_links(self, name, links):
        """Commit symbolic links {path: target} to a dataset."""
        work = Path(tempfile.mkdtemp(dir=self.tmp))
        self.git("clone", "-q", self.repos / f"{name}.git", work)
        for path, target in links.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).symlink_to(target)
        self.git("-C", work, "add", "-A")
        self.git("-C", work, "commit", "-qm", "links")
        self.git("-C", work, "push", "-q", "origin", "HEAD:main")

    def test_only_links_within_the_dataset_are_published(self):
        good = {"inside": "a.txt",
                "sub/up": "../a.txt",
                "sub/dir": "../sub2",
                "sub2/annexed": "../.git/annex/objects/aa/bb/KEY/KEY",
                "missing": "not-there.txt",
                "odd\nname": "a.txt"}
        bad = {"absolute": "/auth/htpasswd",
               "climbs": "../other/file",
               "sub/climbs": "../../other/file",
               "dir-out": "../../auth",
               "git": ".git",
               "sub/gitconfig": "../.git/config",
               "nested-git": "calib/.git/config",
               "not-objects": ".git/annex/objects/../../config",
               # 'top' is fine by itself, but /.. after it would climb out
               "x/y/top": "../..",
               "x/y/via-top": "top/../../auth/htpasswd",
               "bad\nname": "/etc/passwd"}
        fine_alone = "x/y/top"
        good[fine_alone] = bad.pop(fine_alone)
        self.push("run1", a="1")
        self.push_links("run1", {**good, **bad})
        out = self.worker("all")
        co = self.www / "run1"
        for path, target in good.items():
            with self.subTest(good=path):
                self.assertTrue((co / path).is_symlink())
                self.assertEqual(os.readlink(co / path), target)
        for path in bad:
            with self.subTest(bad=path):
                self.assertFalse((co / path).is_symlink())
        self.assertEqual((co / "a.txt").read_text(), "1")
        self.assertIn("not publishing link absolute", out)
        # still gone, and nothing else disturbed, after more refreshes
        self.push("run1", a="2")
        self.worker("all")
        self.worker("all", "--force")
        self.assertFalse((co / "absolute").is_symlink())
        self.assertTrue((co / "inside").is_symlink())
        self.assertEqual((co / "a.txt").read_text(), "2")

    def test_nothing_is_published_if_links_cannot_be_checked(self):
        self.push("run1", a="1")
        self.push_links("run1", {"bad": "/auth/htpasswd"})
        copy = self.tmp / "annex-checkout"      # without its helper script
        shutil.copy(SCRIPT, copy)
        self.assertIn("ERROR", self.cmd("bash", copy, "all"))
        self.assertFalse((self.www / "run1/bad").is_symlink())

    def test_server_repo_is_initialised_without_special_remotes(self):
        annex = self.tmp / "bin" / "git-annex"
        annex.parent.mkdir()
        annex.write_text(FAKE_ANNEX)
        annex.chmod(0o755)
        self.env["PATH"] = f"{annex.parent}:{self.env['PATH']}"
        calls = self.tmp / "annex-calls"
        settings = Path(self.env["COO_DATASERVER_ENV"])
        for untrust in ("true", "false"):
            with self.subTest(UNTRUST_NEW_COPIES=untrust):
                with settings.open("a") as f:
                    f.write(f"UNTRUST_NEW_COPIES={untrust}\n")
                bare = self.repos / f"{untrust}.git"
                self.git("init", "-q", "--bare", bare)
                self.cmd("sh", "-c", 'cd "$1" && bash "$2"', "sh", bare,
                         SCRIPT.with_name("annex-untrust-new"))
                self.assertRegex(calls.read_text(),
                                 r"^init .*--no-autoenable.*\n$")
                calls.unlink()

    # ---- which branch is published ----

    def branches(self, **commits):
        """A dataset whose branches (NAME, or synced_NAME) each end in a
        commit of their own on top of another one: NAME=(PARENT, TEXT)."""
        work = self.tmp / "work"
        self.git("init", "-q", work)
        self.git("-C", work, "commit", "-q", "--allow-empty", "-m", "start")
        self.git("-C", work, "tag", "at_start")
        bare = self.repos / "run1.git"
        self.git("init", "-q", "--bare", bare)
        for branch, (parent, text) in commits.items():
            self.git("-C", work, "checkout", "-q", "--detach",
                     f"at_{parent}")
            (work / "a.txt").write_text(text)
            self.git("-C", work, "add", "-A")
            self.git("-C", work, "commit", "-qm", branch)
            self.git("-C", work, "tag", f"at_{branch}")
            self.git("-C", work, "push", "-q", bare,
                     f"HEAD:refs/heads/{branch.replace('_', '/')}")

    def published(self):
        self.assertNotIn("ERROR", self.worker("all"))
        return (self.www / "run1/a.txt").read_text()

    def test_synced_branch_ahead(self):
        self.branches(main=("start", "old"), synced_main=("main", "new"))
        self.assertEqual(self.published(), "new")

    def test_synced_branch_behind(self):
        self.branches(synced_main=("start", "old"), main=("synced_main", "new"))
        self.assertEqual(self.published(), "new")

    def test_synced_branch_diverged(self):
        self.branches(main=("start", "main"), synced_main=("start", "other"))
        self.assertEqual(self.published(), "main")

    def test_synced_branch_alone(self):
        self.branches(synced_main=("start", "only"))
        self.assertEqual(self.published(), "only")

    def test_changed_default_branch(self):
        self.branches(main=("start", "main"), other=("start", "other"))
        self.assertEqual(self.published(), "main")
        self.git("--git-dir", self.repos / "run1.git", "symbolic-ref", "HEAD",
                 "refs/heads/other")
        self.assertEqual(self.published(), "other")
        self.assertEqual(self.worker("all"), "")        # nothing left to do

    # ---- a web copy stays in its own folder ----

    def test_not_published_through_a_link(self):
        work = self.tmp / "work"
        self.push("run1", a="1")
        self.git("clone", "-q", self.repos / "run1.git", work)
        (work / "jan").mkdir()
        (work / "jan/data.txt").write_text("original")
        (work / "latest").symlink_to("jan")
        self.git("-C", work, "add", "-A")
        self.git("-C", work, "commit", "-qm", "x")
        self.git("-C", work, "push", "-q", "origin", "HEAD:main")
        self.worker("all")
        self.push("run1/latest", data="other", more="x")
        self.push("run1/latest/deeper", data="other")
        for _ in range(2):
            out = self.worker("all", "--force")
            self.assertIn("run1/latest: ERROR", out)
            self.assertIn("run1/latest/deeper: ERROR", out)
        jan = self.www / "run1/jan"
        self.assertEqual([x.name for x in jan.iterdir()], ["data.txt"])
        self.assertEqual((jan / "data.txt").read_text(), "original")

    def test_not_published_below_plain_data(self):
        f = self.plain("photos/a.txt")
        self.push("photos/run1", a="1")
        self.push("photos/x/run1", a="1")
        self.assertIn("ERROR", self.worker("all"))
        self.assertEqual([x.name for x in f.parent.iterdir()], ["a.txt"])
        # also when the plain folder is somebody's git repository
        self.git("init", "-q", self.www / "code")
        self.push("code/run1", a="1")
        self.assertIn("code/run1: ERROR", self.worker("all"))
        self.assertFalse((self.www / "code/run1").exists())

    def test_group_of_datasets(self):
        """Plain data that arrives later doesn't stop updates."""
        self.push("group/run1", a="1")
        self.push("group/run2", a="1")
        self.assertNotIn("ERROR", self.worker("all"))
        self.plain("group/readme.txt")
        self.push("group/run1", a="2")
        self.assertNotIn("ERROR", self.worker("all"))
        self.assertEqual((self.www / "group/run1/a.txt").read_text(), "2")

    # ---- plain (HTTP-only) folders ----

    def test_plain_folder_holding_a_git_repo_is_kept(self):
        f = self.plain("photos/code/data.txt")
        self.git("init", "-q", f.parent)
        self.worker("all", "--force")
        self.assertEqual(f.read_text(), "precious")

    def test_plain_folder_named_like_an_unshared_dataset_is_kept(self):
        self.push("run1", a="1")
        self.share("run1", False)
        f = self.plain("run1/photo.txt")
        self.worker("all")
        self.worker("all", "--force")
        self.assertEqual(f.read_text(), "precious")

    def test_plain_folder_named_like_a_shared_dataset_is_kept(self):
        self.push("run1", a="1")
        f = self.plain("run1/photo.txt")
        self.assertIn("ERROR", self.worker("all"))
        self.assertEqual(f.read_text(), "precious")
        # also when it is somebody's git repository
        self.git("init", "-q", f.parent)
        self.assertIn("ERROR", self.worker("all"))
        self.assertEqual(f.read_text(), "precious")

    # ---- a dataset inside another one's name: run1 and run1/calib ----

    def nested(self):
        self.push("run1", a="1")
        self.push("run1/calib", c="1")
        self.worker("all")
        return self.www / "run1/a.txt", self.www / "run1/calib/c.txt"

    def test_nested_dataset_survives_a_push_to_the_outer_one(self):
        outer, inner = self.nested()
        self.assertTrue(outer.exists() and inner.exists())
        self.push("run1", a="2")
        self.worker("run", "run1")
        self.assertEqual(outer.read_text(), "2")
        self.assertEqual(inner.read_text(), "1")

    def test_nested_dataset_survives_removal_of_the_outer_one(self):
        outer, inner = self.nested()
        self.share("run1", False)
        self.worker("run", "run1")
        self.assertFalse(outer.exists())
        self.assertTrue(inner.exists())
        self.share("run1", True)            # and the outer one can come back
        self.worker("run", "run1")
        self.assertTrue(outer.exists() and inner.exists())

    def test_outer_dataset_created_after_the_nested_one(self):
        self.push("run1/calib", c="1")
        self.worker("all")
        self.push("run1", a="1")
        self.worker("all")
        self.assertTrue((self.www / "run1/a.txt").exists())
        self.assertTrue((self.www / "run1/calib/c.txt").exists())


if __name__ == "__main__":
    unittest.main()
