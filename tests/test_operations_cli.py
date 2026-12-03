from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import subprocess
import sys
import unittest

from gitcx import SnapshotError, backup_data_root, retention_plan
from gitcx.cli import main
from test_snapshots import SnapshotFixture


class OperationsCLITests(SnapshotFixture, unittest.TestCase):
    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):self.assertEqual(main(list(args)), 0)
        return json.loads(output.getvalue())

    def test_backup_verify_restore_and_status_without_git_on_path(self):
        command = [sys.executable, "-m", "gitcx", "backup", "--data-root", str(self.root),
                   "--destination", str(self.target), "--offline"]
        result = subprocess.run(command, env=dict(os.environ, PATH=""), capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["repositories"], 2)
        self.assertEqual(self.cli("verify-snapshot", str(self.target))["repositories"], 2)
        restored = self.cli("restore", "--snapshot", str(self.target), "--destination", str(self.workspace/"restore"))
        self.assertEqual(restored["revoked_credentials"], 0)
        status = self.cli("operations", "--data-root", str(self.root), "status")
        self.assertGreater(status["usage"]["total_bytes"], 0);self.assertIsNone(status["reservation"])
        self.cli("operations", "--data-root", str(self.root), "maintenance", "on")
        self.assertTrue(self.cli("operations", "--data-root", str(self.root), "status")["usage"]["maintenance"])
        self.cli("operations", "--data-root", str(self.root), "maintenance", "off")

    def test_expected_failures_are_actionable_without_tracebacks(self):
        for args in (("backup", "--data-root", str(self.root), "--destination", str(self.target)),
                     ("verify-snapshot", str(self.target)),
                     ("operations", "--data-root", str(self.root), "configure", "--max-bytes", "1", "--min-free-bytes", "1")):
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as exited:main(list(args))
            self.assertEqual(exited.exception.code, 2);self.assertIn("error:", error.getvalue())
            self.assertNotIn("Traceback", error.getvalue())

    def test_retention_keeps_newest_and_never_selects_or_deletes_incomplete_entries(self):
        directory = self.workspace/"retained";directory.mkdir()
        for name, now in (("old", 1), ("new", 10)):
            backup_data_root(self.root, directory/name, offline=True, now=now)
        (directory/"incomplete").mkdir();(directory/"incomplete"/"preserve").write_bytes(b"owner data")
        plan = retention_plan(directory, keep=1, before=5)
        self.assertEqual([info.path.name for info in plan.retained], ["new"])
        self.assertEqual([info.path.name for info in plan.candidates], ["old"])
        self.assertEqual([p.name for p in plan.incomplete], ["incomplete"])
        self.assertTrue((directory/"old"/"snapshot.json").is_file())
        self.assertEqual((directory/"incomplete"/"preserve").read_bytes(), b"owner data")
        self.assertEqual(len(self.cli("retention", str(directory), "--keep", "1", "--before", "5")["candidates"]), 1)
        with self.assertRaises(SnapshotError):retention_plan(directory, keep=1, before=5, max_snapshots=1)
