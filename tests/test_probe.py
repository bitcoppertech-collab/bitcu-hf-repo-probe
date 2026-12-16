# SPDX-License-Identifier: Apache-2.0
"""Offline tests: a local HTTP server stands in for the Hub. No real network is used."""
import contextlib
import hashlib
import http.server
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from hf_repo_probe.__main__ import git_blob_sha1, main, safe_name  # noqa: E402

REPO = "org/model"
SHA = "a" * 40
SMALL = b'{"hello": "world"}\n'
BIG = b"x" * 5000


def api_body(sha=SHA, small_blob=None, big_lfs=None, big_size=None):
    return json.dumps({
        "id": REPO, "sha": sha, "private": False, "cardData": {"license": "apache-2.0"},
        "siblings": [
            {"rfilename": "config.json", "size": len(SMALL),
             "blobId": small_blob if small_blob is not None else git_blob_sha1(SMALL)},
            {"rfilename": "sub/weights.bin", "size": big_size if big_size is not None else len(BIG),
             "blobId": "0" * 40,
             "lfs": {"sha256": big_lfs if big_lfs is not None else hashlib.sha256(BIG).hexdigest(), "size": len(BIG)}},
            {"rfilename": "plain.txt", "size": 3},
        ],
    }).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    api = api_body()

    def do_GET(self):
        path = self.path.split("?")[0]
        routes = {
            "/api/models/%s/revision/%s" % (REPO, SHA): type(self).api,
            "/%s/resolve/%s/config.json" % (REPO, SHA): SMALL,
            "/%s/resolve/%s/sub/weights.bin" % (REPO, SHA): BIG,
            "/%s/resolve/%s/plain.txt" % (REPO, SHA): b"abc",
        }
        body = routes.get(path)
        self.send_response(200 if body is not None else 404)
        self.end_headers()
        if body is not None:
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class ProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Handler.api = api_body()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "probe"

    def run_probe(self, *extra, revision=SHA):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = main([REPO, revision, str(self.out), "--base", self.base, *extra])
        report = json.loads((self.out / "probe.json").read_text()) if (self.out / "probe.json").is_file() else None
        return code, report, buf.getvalue()

    def test_reads_and_verifies_both_kinds_of_file(self):
        code, report, _ = self.run_probe("--file", "config.json", "--file", "sub/weights.bin")
        self.assertEqual(code, 0)
        self.assertEqual([f["check"] for f in report["files_downloaded"]], ["git_blob_sha1", "lfs_sha256"])
        self.assertTrue(all(f["matches"] for f in report["files_downloaded"]))
        self.assertEqual((self.out / "files" / "sub" / "weights.bin").read_bytes(), BIG)
        self.assertEqual(len(report["files_listed"]), 3)
        self.assertEqual(report["declared"]["license"], "apache-2.0")

    def test_lists_without_downloading_when_no_file_is_named(self):
        code, report, _ = self.run_probe()
        self.assertEqual(code, 0)
        self.assertEqual(report["files_downloaded"], [])
        self.assertFalse((self.out / "files").exists())

    def test_other_commit_answered_is_exit_4(self):
        Handler.api = api_body(sha="b" * 40)
        code, report, _ = self.run_probe()
        self.assertEqual(code, 4)
        self.assertIn("not for the one asked", report["problems"][0])

    def test_hash_mismatch_is_exit_4(self):
        Handler.api = api_body(big_lfs="f" * 64)
        code, report, _ = self.run_probe("--file", "sub/weights.bin")
        self.assertEqual(code, 4)
        self.assertIs(report["files_downloaded"][0]["matches"], False)

    def test_file_without_declared_hash_is_not_called_verified(self):
        code, report, text = self.run_probe("--file", "plain.txt")
        self.assertEqual(code, 0)
        self.assertIsNone(report["files_downloaded"][0]["matches"])
        self.assertIn("not comparable", text)

    def test_existing_outdir_is_exit_5_and_untouched(self):
        self.out.mkdir()
        (self.out / "mine.txt").write_text("keep")
        code, report, _ = self.run_probe("--file", "config.json")
        self.assertEqual(code, 5)
        self.assertIsNone(report)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["mine.txt"])

    def test_oversize_and_missing_files(self):
        code, report, _ = self.run_probe("--file", "sub/weights.bin", "--file", "nope.bin", "--max-bytes", "1000")
        self.assertEqual(code, 6)
        self.assertEqual(report["files_downloaded"], [])
        self.assertTrue(any("over --max-bytes" in p for p in report["problems"]))
        self.assertTrue(any("not in the file list" in p for p in report["problems"]))

    def test_usage_guards(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.assertEqual(main([REPO, "main", str(self.out)]), 2)
            self.assertEqual(main([REPO, SHA, str(self.out), "--file", "../x"]), 2)
            self.assertEqual(main(["bad repo", SHA, str(self.out)]), 2)
        self.assertFalse(self.out.exists())
        self.assertFalse(safe_name("/abs"))
        self.assertTrue(safe_name("a/b.json"))


if __name__ == "__main__":
    unittest.main()
