import json
from pathlib import Path
import tempfile
import unittest
from harness import explain


class ExplainRotationTests(unittest.TestCase):
    def test_latest_searches_current_then_rotated_log(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "codex-router/jev-router-live.jsonl"
            path.parent.mkdir()
            rotated = path.with_name(path.name + ".1")
            target = {"cache_scope": "target", "model": "from-rotated",
                      "attempts": [{"response_model": "reported"}]}
            rotated.write_text(json.dumps(target) + "\n"
                               + json.dumps({"cache_scope": "other", "model": "unrelated", "attempts": []}) + "\n")
            path.write_text(json.dumps({"cache_scope": "current", "model": "from-current", "attempts": []}) + "\n")
            report = explain.latest(root, "target")
            self.assertEqual(report["model"], "from-rotated")
            self.assertEqual(report["observed_model"], "reported")
            self.assertEqual(explain.latest(root)["model"], "from-current")

    def test_tail_keeps_first_line_only_when_not_cut(self):
        limit = 1024 * 1024
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "codex-router/jev-router-live.jsonl"
            path.parent.mkdir()
            rotated = path.with_name(path.name + ".1")
            target_line = (json.dumps({"model": "at-boundary", "attempts": []}) + "\n").encode()
            filler = b"x" * (limit - len(target_line))
            rotated.write_bytes(b"invalid\n" + target_line + filler)
            self.assertEqual(explain.latest(root)["model"], "at-boundary")
