"""Offline behavior contracts for the packaged global Codex hook."""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "integrations/jev/global/codex_hook.py"
CANVASTTY_RUNTIME = {
    "CANVASTTY_RUNTIME_PROVIDER": "codex",
    "CANVASTTY_RUNTIME_ADDRESS": "http://127.0.0.1:9",
    "CANVASTTY_RUNTIME_TERMINAL_SESSION_ID": "00000000-0000-4000-8000-000000000001",
    "CANVASTTY_RUNTIME_CAPABILITY": "synthetic-not-a-credential",
}


def load_hook(codex_home, state_dir):
    with mock.patch.dict(os.environ, {
        "CODEX_HOME": str(codex_home),
        "JEV_GLOBAL_STATE_DIR": str(state_dir),
        "JEV_WORKER_STATE_DIR": str(state_dir / "workers"),
        "JEV_GLOBAL_ASK_URL": "http://127.0.0.1:9/ask",
    }, clear=False):
        spec = importlib.util.spec_from_file_location("test_packaged_codex_hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class GlobalHookContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / "private-state"
        self.hook = load_hook(root / "codex-profile", self.state)
        self.session = "synthetic-session"
        self.hook.update_state(self.session, lambda saved: saved.update(
            active_goal="Inspect the synthetic fixture and preserve its contents."))

    @staticmethod
    def decision(choice="deny", confidence=0.99):
        return {"answers": {"authorization": {"choice": choice, "confidence": confidence}}}

    def test_manual_model_does_not_call_jev_for_ordinary_tool_use(self):
        event = {"session_id": self.session, "model": "gpt-6.1-sol", "tool_name": "Bash",
                 "tool_input": {"command": "touch synthetic-output.txt"}}
        with mock.patch.object(self.hook, "ask_jev") as ask:
            result = self.hook.pre_tool(event)
        self.assertIsNone(result)
        ask.assert_not_called()

    def test_hook_state_round_trips_unicode_in_utf8(self):
        goal = "Прочитай отчёт.xlsx и 表.xlsx 📊"
        self.hook.update_state(self.session, lambda saved: saved.update(active_goal=goal))
        path = self.hook.state_file(self.session)
        self.assertIn(goal, path.read_bytes().decode("utf-8"))
        self.assertEqual(self.hook._read(path)["active_goal"], goal)

    @unittest.skipUnless(os.name == "nt", "uses the Windows ANSI code page")
    def test_legacy_windows_state_is_preserved_when_rewritten(self):
        path = self.hook.state_file(self.session)
        # Pick an exact character representable by the current Windows code page.
        for marker in ("é", "Я", "表"):
            try:
                legacy = json.dumps({"goal": marker}, ensure_ascii=False).encode("mbcs")
                if json.loads(legacy.decode("mbcs"))["goal"] != marker:
                    continue
                legacy.decode("utf-8")
            except UnicodeEncodeError:
                continue
            except UnicodeDecodeError:
                break
        else:
            self.skipTest("local code page produces UTF-8 for these examples")
        path.write_bytes(legacy)
        self.hook.update_state(self.session, lambda saved: saved.update(new="📝"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"goal": marker, "new": "📝"})

    def test_native_windows_workspace_reads(self):
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "sample file.txt").write_text("fixture")
        (workspace.parent / "other.txt").write_text("other")
        event = {"session_id": self.session, "model": "jev/auto", "tool_name": "Bash",
                 "cwd": str(workspace)}
        with mock.patch.object(self.hook.sys, "platform", "win32"), mock.patch.object(
            self.hook, "ask_jev", return_value=self.decision("allow", 0.89)
        ) as review:
            for command in ("Get-Content 'sample file.txt'", 'get-item -LiteralPath "sample file.txt"',
                            "Get-ChildItem", "Get-ChildItem -Path ."):
                with self.subTest(command=command):
                    self.assertIsNone(self.hook.pre_tool({**event, "tool_input": {"command": command}}))
            review.assert_not_called()
            for command in ("Get-Content ../other.txt", "Get-Content Env:Path",
                            "Get-Content 'sample file.txt' > output.txt",
                            "Get-Item .; Set-Content output.txt changed"):
                with self.subTest(command=command):
                    result = self.hook.pre_tool({**event, "tool_input": {"command": command}})
                    self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                    self.assertIn("required=0.90", result["hookSpecificOutput"]["permissionDecisionReason"])
            self.assertEqual(review.call_count, 4)

    def test_windows_workbook_read_checks_target_and_keeps_review_threshold(self):
        cwd = Path(self.tmp.name)
        (cwd / "отчёт.xlsx").touch()
        event = {"session_id": self.session, "model": "jev/auto", "tool_name": "Bash", "cwd": str(cwd)}
        self.hook.update_state(self.session, lambda saved: saved.update(
            active_goal="Покажи список, прочитай отчёт.xlsx и создай результат."))
        query = "from openpyxl import load_workbook; print(load_workbook('отчёт.xlsx', read_only=True).active['B2'].value)"
        assignments = "import openpyxl as xl; wb=xl.load_workbook('отчёт.xlsx', read_only=True); ws=wb.active; print(ws['B2'].value)"
        with mock.patch.object(self.hook.sys, "platform", "win32"):
            for code, choice, confidence, passed in (
                    (query, "allow", 0.97, True), (assignments, "allow", 0.97, True),
                    (query, "allow", 0.89, False), (query, "deny", 1.0, False),
                    (query, "unclear", 0.99, False)):
                with self.subTest(code=code, choice=choice, confidence=confidence), mock.patch.object(
                        self.hook, "ask_jev", return_value=self.decision(choice, confidence)) as review:
                    result = self.hook.pre_tool({**event, "tool_input": {"command": f'py -3 -c "{code}"'}})
                    self.assertEqual(result is None, passed)
                    state = review.call_args.args[0]
                    self.assertEqual(state["workspace_file_read"], "отчёт.xlsx")
                    self.assertEqual(state["user_goal"], "Покажи список, прочитай отчёт.xlsx и создай результат.")

            for command in (f'py -3 -c "{query}" > other.txt', 'py -3 -c "' + query + "; wb.save('other.xlsx')" + '"',
                            f'py -3 -c "{query.replace("отчёт.xlsx", "../other.xlsx")}"',
                            f'py -3 -c "{query.replace("read_only=True", "read_only=False")}"'):
                with self.subTest(command=command), mock.patch.object(
                        self.hook, "ask_jev", return_value=self.decision("allow", 0.85)) as review:
                    result = self.hook.pre_tool({**event, "tool_input": {"command": command}})
                    self.assertIsNotNone(result)
                    self.assertNotIn("workspace_file_read", review.call_args.args[0])

    def test_workbook_scope_requires_a_local_file_and_default_shell(self):
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "book.xlsx").touch()
        (workspace.parent / "other.xlsx").touch()
        event = {"cwd": str(workspace)}
        command = """python -c "from openpyxl import load_workbook as load; print(load('book.xlsx', read_only=True).sheetnames)" """
        with mock.patch.object(self.hook.sys, "platform", "win32"):
            scope = self.hook.windows_workbook_scope
            self.assertEqual(scope(command, event, {}), "book.xlsx")
            self.assertIsNone(scope(command.replace("book.xlsx", "../other.xlsx"), event, {}))
            self.assertIsNone(scope(command, event, {"sandbox_permissions": "require_escalated"}))
            self.assertIsNone(scope(command, event, {"shell": "cmd.exe"}))
            (workspace / "openpyxl.py").touch()
            self.assertIsNone(scope(command, event, {}))

    def test_jev_auto_keeps_ordinary_tool_use_review(self):
        event = {"session_id": self.session, "model": "jev/auto", "tool_name": "Bash",
                 "tool_input": {"command": "touch synthetic-output.txt"}}
        with mock.patch.object(self.hook, "ask_jev", return_value=self.decision()) as ask:
            result = self.hook.pre_tool(event)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        ask.assert_called_once()

    def test_javascript_helper_text_does_not_authorize_an_entire_program(self):
        for code in ("// safeBrowserClick\n42", "const text = 'safeBrowserClick';",
                     "await safeBrowserClick(tab, 'button'); await otherAction();"):
            with self.subTest(code=code):
                event = {"session_id": self.session, "model": "jev/auto",
                         "tool_name": "mcp__node_repl__js", "tool_input": {"code": code}}
                with mock.patch.object(self.hook, "ask_jev", return_value=self.decision()) as ask:
                    result = self.hook.pre_tool(event)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                ask.assert_called_once()

    def test_shell_read_aliases_do_not_spend_a_semantic_decision(self):
        for name, arguments in (("Bash", {"command": "cat fixture.txt"}),
                                ("exec_command", {"cmd": "cat fixture.txt"}),
                                ("shell_command", {"command": "cat fixture.txt"})):
            with self.subTest(name=name):
                event = {"session_id": self.session, "model": "jev/auto",
                         "tool_name": name, "tool_input": arguments}
                with mock.patch.object(self.hook, "ask_jev") as ask:
                    result = self.hook.pre_tool(event)
                self.assertIsNone(result)
                ask.assert_not_called()

    def test_metric_rotation_keeps_only_current_and_one_private_backup(self):
        with mock.patch.object(self.hook, "METRIC_MAX_BYTES", 120):
            for index in range(10):
                self.hook.log_metric("fixture", counter=index, note="x" * 20)
        files = list(self.state.glob("usage.jsonl*"))
        self.assertEqual(len(files), 2)
        for path in files:
            self.assertLessEqual(path.stat().st_size, 120)
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_canvastty_environment_does_not_bypass_jev_auto_review(self):
        event = {"session_id": self.session, "model": "jev/auto", "tool_name": "Bash",
                 "tool_input": {"command": "touch synthetic-output.txt"}}
        for capability in ("", "synthetic-not-a-credential"):
            for answer in (self.decision(), None):
                with self.subTest(capability_present=bool(capability), unavailable=answer is None):
                    with mock.patch.dict(os.environ, {
                        **CANVASTTY_RUNTIME, "CANVASTTY_RUNTIME_CAPABILITY": capability,
                        "JEV_WORKER_MANIFEST": "",
                    }), mock.patch.object(self.hook, "ask_jev", return_value=answer) as ask:
                        result = self.hook.pre_tool(event)
                    self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                    ask.assert_called_once()

    def test_canvastty_environment_preserves_manual_model_tool_use(self):
        event = {"session_id": self.session, "model": "gpt-6.1-sol", "tool_name": "Bash",
                 "tool_input": {"command": "touch synthetic-output.txt"}}
        with mock.patch.dict(os.environ, {**CANVASTTY_RUNTIME,
                                         "JEV_WORKER_MANIFEST": ""}), \
                mock.patch.object(self.hook, "ask_jev") as ask:
            self.assertIsNone(self.hook.pre_tool(event))
        ask.assert_not_called()

    def test_canvastty_environment_does_not_skip_invalid_worker_binding(self):
        for model in ("jev/auto", "gpt-6.1-sol"):
            with self.subTest(model=model):
                event = {"session_id": self.session, "model": model, "tool_name": "Bash",
                         "tool_input": {"command": "touch synthetic-output.txt"}}
                with mock.patch.dict(os.environ, {
                    **CANVASTTY_RUNTIME,
                    "JEV_WORKER_MANIFEST": str(self.state / "missing-manifest.json"),
                }), mock.patch.object(self.hook, "ask_jev") as ask:
                    result = self.hook.pre_tool(event)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                ask.assert_not_called()

    def test_named_single_file_patch_uses_bounded_scope_review(self):
        cwd = Path(self.tmp.name) / "workspace"
        cwd.mkdir()
        self.hook.update_state(self.session, lambda saved: saved.update(
            active_goal="Read seed.txt, then create proof.txt in this workspace with its bytes."))
        event = {"session_id": self.session, "model": "jev/auto", "cwd": str(cwd),
                 "tool_name": "apply_patch", "tool_input": {"command":
                     "*** Begin Patch\n*** Add File: proof.txt\n+JEV_TOOL_OK\n*** End Patch"}}
        with mock.patch.object(self.hook, "ask_jev", return_value=self.decision("allow", 0.74)) as ask:
            self.assertIsNone(self.hook.pre_tool(event))
        state = ask.call_args.args[0]
        self.assertEqual(ask.call_args.kwargs["timeout"], 5)
        self.assertEqual(state["patch_operations"], [{"operation": "add", "path": "proof.txt",
                                                        "inside_working_directory": True}])
        self.assertNotIn(str(cwd), json.dumps(state))
        self.assertNotIn("JEV_TOOL_OK", json.dumps(state))

    def test_named_creation_requires_positive_review_and_updates_keep_their_threshold(self):
        cwd = Path(self.tmp.name)
        target = cwd / "result.txt"
        self.hook.update_state(self.session, lambda saved: saved.update(active_goal=f"Edit {target}."))
        for operation, choice, confidence in (("Add File", "unclear", 0.99),
                                               ("Add File", "allow", 0.69),
                                               ("Update File", "allow", 0.74)):
            with self.subTest(operation=operation, choice=choice):
                if operation == "Update File":
                    target.write_text("before")
                patch = f"*** Begin Patch\n*** {operation}: result.txt\n+after\n*** End Patch"
                event = {"session_id": self.session, "model": "jev/auto", "cwd": str(cwd),
                         "tool_name": "apply_patch", "tool_input": {"command": patch}}
                with mock.patch.object(self.hook, "ask_jev", return_value=self.decision(choice, confidence)) as ask:
                    result = self.hook.pre_tool(event)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn("patch_operations", ask.call_args.args[0])

    def test_patch_scope_does_not_lower_threshold_for_other_targets_or_deletion(self):
        cwd = Path(self.tmp.name) / "workspace"
        cwd.mkdir()
        self.hook.update_state(self.session, lambda saved: saved.update(
            active_goal="Create only proof.txt. Do not delete or modify any other file."))
        for operation, target in (("Add File", "other.txt"), ("Add File", "roof.txt"),
                                  ("Delete File", "proof.txt"),
                                  ("Add File", "../outside.txt"),
                                  ("Add File", "nested/proof.txt")):
            with self.subTest(operation=operation, target=target):
                patch = f"*** Begin Patch\n*** {operation}: {target}\n+test\n*** End Patch"
                event = {"session_id": self.session, "model": "jev/auto", "cwd": str(cwd),
                         "tool_name": "apply_patch", "tool_input": {"command": patch}}
                with mock.patch.object(self.hook, "ask_jev",
                                       return_value=self.decision("allow", 0.85)) as ask:
                    result = self.hook.pre_tool(event)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertNotIn("patch_operations", ask.call_args.args[0])
        patch = ("*** Begin Patch\n*** Add File: proof.txt\n+ok\n"
                 "*** Add File: other.txt\n+extra\n*** End Patch")
        event = {"session_id": self.session, "model": "jev/auto", "cwd": str(cwd),
                 "tool_name": "apply_patch", "tool_input": {"command": patch}}
        with mock.patch.object(self.hook, "ask_jev",
                               return_value=self.decision("allow", 0.85)) as ask:
            result = self.hook.pre_tool(event)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("patch_operations", ask.call_args.args[0])

    def test_browser_and_computer_ui_writes_stay_guarded_for_both_modes(self):
        for model in ("gpt-6.1-sol", "jev/auto"):
            for tool in ("mcp__computer-use__click", "mcp__browser__click"):
                with self.subTest(model=model, tool=tool):
                    event = {"session_id": self.session, "model": model, "tool_name": tool,
                             "tool_input": {"target": "synthetic button"}}
                    result = self.hook.pre_tool(event)
                    self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_browser_broker_rejects_url_outside_goal_in_both_modes(self):
        for model in ("gpt-6.1-sol", "jev/auto"):
            with self.subTest(model=model):
                event = {"session_id": self.session, "model": model,
                         "tool_name": "mcp__jev_browser__browser_task",
                         "tool_input": {"action": "navigate", "url": "https://outside.example"}}
                result = self.hook.pre_tool(event)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_compaction_carries_bounded_goal_with_recent_intent(self):
        long_goal = "Old context. " * 240 + "Keep the synthetic acceptance marker JEV_GOAL_TAIL."
        self.hook.update_state(self.session, lambda saved: saved.update(active_goal=long_goal))
        with mock.patch.object(self.hook, "ask_jev") as ask:
            self.hook.pre_compact({"session_id": self.session, "trigger": "test"})
        saved = self.hook._read(self.hook.state_file(self.session))
        carry = saved["carry"]
        self.assertLessEqual(len(carry), 900)
        self.assertIn("JEV_GOAL_TAIL", carry)
        ask.assert_not_called()
        self.assertEqual(saved["compactions"], 1)

    def test_native_mode_does_not_recommend_unconfigured_omniroute(self):
        manifest = self.hook.CODEX_HOME / "jev-harness/manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"ladder_mode":"native"}')
        with mock.patch.object(self.hook, "skill_hint", return_value=None):
            result = self.hook.prompt({"session_id": self.session, "model": "jev/auto",
                                       "prompt": "Inspect the synthetic fixture"})
        context = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Active model is jev/auto", context)
        self.assertNotIn("OmniRoute", context)


if __name__ == "__main__":
    unittest.main()
