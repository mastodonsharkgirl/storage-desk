"""Disposable worktree fixtures. The production scanner never runs git write commands."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

import worktrees


class Trees(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = self.root / "worktrees"
        self.store.mkdir()
        self.base = self.root / "project"

    def test_unregistered_slot_is_never_clean(self):
        directory = self.store / "abc" / "Editor"
        pkg = directory / "node_modules" / "demo"
        pkg.mkdir(parents=True)
        (pkg / "bundle.js").write_bytes(b"data" * 1024)
        (directory / "notes.txt").write_text("Draft")
        result = worktrees.scan([self.root, self.store])
        self.assertEqual(len(result["items"]), 1)
        tree = result["items"][0]
        self.assertEqual(tree["bytes"], 4101)
        self.assertEqual(tree["generated"], 4096)
        self.assertEqual(tree["folders"][0]["kind"], "Dependencies")
        self.assertIsNone(tree["dirty"])
        self.assertNotEqual(tree["status"], "review")
        self.assertTrue(result["incomplete"])

    def test_hardlinked_bytes_are_excluded(self):
        tree = self.store / "example"
        tree.mkdir()
        origin = self.root / "original.txt"
        origin.write_bytes(b"example")
        try:
            os.link(origin, tree / "mirror.txt")
        except OSError:
            self.skipTest("Hard links unavailable")
        item = worktrees.scan([self.store])["items"][0]
        self.assertEqual(item["sharedLinks"], 1)
        self.assertEqual(item["bytes"], 0)
        self.assertEqual(origin.read_bytes(), b"example")

    def test_reparse_points_are_not_followed(self):
        tree = self.store / "folder"
        tree.mkdir()
        (tree / "readme.txt").write_text("ok")
        elsewhere = self.root / "outside"
        elsewhere.mkdir()
        (elsewhere / "example.txt").write_bytes(b"content")
        try:
            os.symlink(elsewhere, tree / "link", target_is_directory=True)
        except OSError:
            self.skipTest("Symlinks unavailable")
        item = worktrees.scan([self.store])["items"][0]
        self.assertEqual(item["bytes"], 2)
        self.assertGreaterEqual(item["skipped"], 1)

    def test_review_requires_every_check(self):
        sample = dict(
            main=False,
            locked=False,
            dirty=False,
            merged=True,
            recent=False,
            skipped=0,
            sharedLinks=0,
        )
        worktrees.classify(sample)
        self.assertEqual(sample["status"], "review")
        for flag, value in [
            ("main", True),
            ("dirty", True),
            ("locked", True),
            ("merged", False),
            ("recent", True),
            ("dirty", None),
            ("skipped", 1),
            ("merged", None),
            ("locked", None),
        ]:
            candidate = {**sample, flag: value}
            worktrees.classify(candidate)
            self.assertNotEqual(candidate["status"], "review", (flag, value))

    def test_shortlist_requires_source_untracked_and_old_complete_directory(self):
        root = self.store / "cache-test"
        folder = root / "__pycache__"
        folder.mkdir(parents=True)
        code = folder / "sample.cpython-313.pyc"
        code.write_bytes(b"example")
        old = time.time() - worktrees.RECENT - 600
        os.utime(code, (old, old))
        entry = dict(path=str(folder), kind="Bytecode", tracked=False)
        trees = [
            dict(recent=False, locked=False, dirty=False, drive="C", folders=[entry])
        ]
        self.assertFalse(worktrees.cache_shortlist(trees))
        (root / "sample.py").write_text("pass")
        self.assertEqual(worktrees.cache_shortlist(trees)[0]["bytes"], 7)
        entry["tracked"] = True
        self.assertFalse(worktrees.cache_shortlist(trees))
        entry["tracked"] = False
        (folder / "notes.txt").write_text("Keep this file")
        self.assertFalse(worktrees.cache_shortlist(trees))

    def run_git(self, path, *args):
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@example.invalid",
                "-C",
                str(path),
                *args,
            ],
            check=True,
            env={
                k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    @unittest.skipUnless(shutil.which("git"), "Needs Git")
    def test_generated_folder_with_tracked_files_is_flagged(self):
        self.base.mkdir()
        self.run_git(self.base, "init", "-b", "main")
        build = self.base / ".next" / "cache"
        build.mkdir(parents=True)
        (build / "meta.txt").write_text("Keep")
        (self.base / ".gitignore").write_text("node_modules/\n")
        (self.base / "package-lock.json").write_text("{}")
        self.run_git(self.base, "add", ".")
        self.run_git(self.base, "commit", "-m", "Tracked build fixture")
        dependencies = self.base / "node_modules"
        dependencies.mkdir()
        (dependencies / "module.js").write_text("ignored")
        tree = worktrees.scan([self.base])["items"][0]
        by_kind = {f["kind"]: f for f in tree["folders"]}
        self.assertTrue(by_kind["Framework build"]["tracked"])
        self.assertFalse(by_kind["Dependencies"]["tracked"])
        self.assertEqual(tree["trackedGenerated"], 4)
        self.assertEqual(tree["ignored"], 1)
        self.assertFalse(tree["dirty"])
        self.assertEqual(
            by_kind["Dependencies"]["lockfile"], str(self.base / "package-lock.json")
        )

    @unittest.skipUnless(shutil.which("git"), "Needs Git")
    def test_linked_checkouts_share_inventory_without_changing_index(self):
        self.base.mkdir()
        self.run_git(self.base, "init", "-b", "main")
        (self.base / "fixture.dat").write_bytes(b"x" * 100000)
        (self.base / ".gitignore").write_text("node_modules/\n")
        self.run_git(self.base, "add", ".")
        self.run_git(self.base, "commit", "-m", "Synthetic fixture")
        trees = [self.store / name for name in ["clean", "other", "locked"]]
        for tree in trees:
            self.run_git(
                self.base, "worktree", "add", "-b", tree.name, str(tree), "main"
            )
        self.run_git(self.base, "worktree", "lock", str(trees[2]))
        (trees[1] / "more.txt").write_text("local commit")
        self.run_git(trees[1], "add", "more.txt")
        self.run_git(trees[1], "commit", "-m", "Only in the linked branch")
        (trees[1] / "private.txt").write_text("Preserve me")
        (trees[1] / "fixture.dat").write_bytes(b"y" * 100000)
        stamp = time.time() - worktrees.RECENT - 1000
        for f in trees[0].iterdir():
            if f.is_file():
                os.utime(f, (stamp, stamp))
        index = self.base / ".git" / "worktrees" / "clean" / "index"
        old = index.stat().st_mtime_ns
        result = worktrees.scan([self.store, self.base])
        by_name = {Path(r["path"]).name: r for r in result["items"]}
        self.assertEqual(index.stat().st_mtime_ns, old)
        self.assertEqual(by_name["clean"]["dirty"], False)
        self.assertTrue(by_name["clean"]["merged"])
        self.assertEqual(by_name["clean"]["status"], "review")
        self.assertTrue(by_name["locked"]["locked"])
        self.assertTrue(by_name["project"]["main"])
        other = by_name["other"]
        self.assertTrue(other["dirty"])
        self.assertEqual(other["untracked"], 1)
        self.assertFalse(other["merged"])
        self.assertEqual(other["branch"], "other")
        self.assertEqual(other["status"], "protected")
        group = result["comparisons"][0]
        # Different contents of the same length are still only potential matches.
        self.assertEqual(group["files"], 3)
        self.assertEqual(group["shared"], 1)
        self.assertEqual(group["bytes"], 300000)


if __name__ == "__main__":
    unittest.main()
