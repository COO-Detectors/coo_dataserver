"""Tests of server/annex-checkout on its own: which folders in the web root
it may change or delete.

Needs only bash, perl, git and util-linux (flock, setsid): no containers and no
git-annex, because the test datasets are plain git repositories.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "server" / "annex-checkout"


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
                            "SHARE_DEFAULT=true\n")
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
