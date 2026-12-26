"""Regression cases for routing evidence from current and legacy logs."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

import jev_server as jev
import report_routing as report


class RoutingEvidenceTests(unittest.TestCase):
    def test_native_pricing_uses_only_comparable_calls(self):
        now = datetime.now().astimezone()
        def row(model):
            return {"_at": now, "policy_version": jev.POLICY_VERSION, "model": model,
                    "attempts": [{"model": model, "speed": "default"}]}

        stats = {"lines": 1, "undated": 0, "unparsable": 0, "out_of_window": 0}
        native = report.summarize([row(jev.ASTRA)], 1, stats, "fixture")["native_cost"]
        self.assertIsNone(native["savings_vs_astra_pct"])
        self.assertIsNone(native["savings_vs_sol_pct"])
        self.assertIsNone(native["routed_units"])
        mixed = report.summarize([row(jev.ASTRA), row(jev.LUNA)], 1, stats, "fixture")
        self.assertEqual(mixed["native_cost"]["priced_turns"], 1)
        self.assertEqual(mixed["cost"]["real_units"], 1)
        self.assertIsNone(report.price_key("test/deepseek-v3"))

    def test_switches_and_revisits_in_v2(self):
        rows = [{"cache_scope": "fixture", "selected_model": model, "attempts": []}
                for model in [jev.LUNA, jev.SOL, jev.LUNA]]
        result = report.prompt_cache_usage(rows)
        self.assertEqual((result["route_switches"], result["model_revisits"]), (2, 1))

    def test_mixed_timestamps_exclude_future(self):
        now = datetime.now().astimezone()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events"
            path.write_text("".join(json.dumps({"at": t.isoformat()}) + "\n"
                                    for t in (now, now.replace(tzinfo=None), now + timedelta(hours=1))))
            self.assertEqual(len(report.load_entries(path, 1, now=now)[0]), 2)

    def test_continuation_tracks_errors_and_request_shape(self):
        for text, expected in (("0 errors, 0 failed", False), ("Process exited with code 1", True),
                               ("Exit code: 1", True), ("10 errors", True)):
            row = {"type": "function_call_output", "output": text}
            self.assertEqual(jev.classify({"input": [row]})["errored"], expected)
        for option in ({"parallel_tool_calls": False}, {"text": {"format": {"type": "json_object"}}}):
            self.assertNotEqual(jev._lease_contract_fingerprint({}), jev._lease_contract_fingerprint(option))
