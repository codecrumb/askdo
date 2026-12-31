"""End-to-end tests: the real script against a fake model server. Run: python3 tests/test_askdo.py"""
import json
import os
import pty
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = str(ROOT / "askdo")
ASK = "do instead: "


def text(content):
    return [{"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]}]


def bash(*commands, **more):
    return [{"choices": [{"delta": {"tool_calls": [
        {"index": i, "id": f"c{i}", "function": {
            "name": "bash", "arguments": json.dumps({"command": command, **more})}}
        for i, command in enumerate(commands)]}, "finish_reason": "tool_calls"}]}]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((body, self.headers["Authorization"]))
        reply = self.server.replies.pop(0)
        if isinstance(reply, int):
            self.send_response(reply)
            self.end_headers()
            self.wfile.write(b"no such key")
            return
        self.send_response(200)
        self.end_headers()
        if isinstance(reply, bytes):
            self.wfile.write(reply)
            return
        for event in reply:
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


class AskdoTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.config = self.home / ".config/askdo/config"
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen, self.server.replies = [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ASKDO_")}
        self.env.update(HOME=str(self.home), ASKDO_API_KEY="k", ASKDO_BASE_URL=self.url, ASKDO_MODEL="base", SHELL="/bin/bash")
        self.env.pop("ZDOTDIR", None)

    def bare_env(self):
        for name in ("ASKDO_API_KEY", "ASKDO_BASE_URL", "ASKDO_MODEL"):
            del self.env[name]

    def askdo(self, *args, replies=(), stdin=None):
        """Run without a terminal."""
        self.server.replies[:] = replies
        extra = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, SCRIPT, *args], env=self.env, text=True, timeout=30,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, **extra)

    def terminal(self, *args, replies=(), answers=()):
        """Run on a real pseudo-terminal, answering each (question, answer) in order."""
        self.server.replies[:] = replies
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, SCRIPT, *args], self.env)
        output, position, waiting, deadline = "", 0, list(answers), time.time() + 30
        while time.time() < deadline:
            if not select.select([fd], [], [], 0.2)[0]:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            output += data.decode(errors="replace")
            if waiting and waiting[0][0] in output[position:]:
                position = len(output)
                time.sleep(0.05)
                os.write(fd, (waiting.pop(0)[1] + "\n").encode())
        else:
            os.kill(pid, 9)
        os.close(fd)
        status = os.waitpid(pid, 0)[1]
        self.assertEqual(waiting, [], output)
        return output, os.WEXITSTATUS(status) if os.WIFEXITED(status) else -1

    def tool_results(self):
        return [m["content"] for m in self.server.seen[-1][0]["messages"] if m["role"] == "tool"]

    # asking

    def test_answer_and_follow_up(self):
        result = self.askdo("hi", replies=[text("hello")])
        self.assertEqual(result.returncode, 0)
        self.assertIn("hello", result.stdout)
        self.askdo("-c", "more", replies=[text("sure")])
        said = [m["content"] for m in self.server.seen[-1][0]["messages"][1:]]
        self.assertEqual(said, ["hi", "hello", "more"])
        history = self.home / ".local/state/askdo/last.json"
        self.assertEqual(stat.S_IMODE(history.stat().st_mode), 0o600)
        self.askdo("--reset")
        self.assertFalse(history.exists())

    def test_thinking_line_is_cleared_and_never_piped(self):
        clear = "\r\x1b[K"
        output, _ = self.terminal("hi", replies=[text("hello")])
        self.assertIn("thinking…", output)
        self.assertIn(clear + "hello", output)
        self.assertEqual(output.count(clear), 1)
        output, _ = self.terminal("-y", "x", replies=[bash("true"), 401])
        self.assertIn(clear + "\x1b[36m●", output)
        self.assertIn(clear + "askdo: HTTP 401", output)
        piped = self.askdo("hi", replies=[text("hello")]).stdout
        self.assertNotIn("thinking", piped)
        self.assertNotIn("\x1b", piped)

    def test_model_flag(self):
        self.askdo("-m", "other", "hi", replies=[text("ok")])
        self.assertEqual(self.server.seen[-1][0]["model"], "other")
        self.askdo("hi", replies=[text("ok")])
        self.assertEqual(self.server.seen[-1][0]["model"], "base")
        self.assertIn("needs a model name", self.askdo("-m").stdout)

    def test_piped_input(self):
        self.askdo("why?", stdin="some error", replies=[text("ok")])
        self.assertIn("some error", self.server.seen[-1][0]["messages"][-1]["content"])

    def test_open_silent_socket_does_not_hang(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        self.server.replies[:] = [text("ok")]
        result = subprocess.run([sys.executable, SCRIPT, "hi"], env=self.env, stdin=theirs, timeout=15,
                                stdout=subprocess.PIPE, start_new_session=True)
        self.assertEqual(result.returncode, 0)

    def test_tools_off(self):
        self.env["ASKDO_TOOLS"] = "off"
        self.askdo("-y", "x", replies=[bash("touch ran")])
        self.assertNotIn("tools", self.server.seen[-1][0])
        self.assertEqual(len(self.server.seen), 1)

    # running commands

    def test_yes_flag_runs(self):
        result = self.askdo("-y", "x", replies=[bash("echo out; exit 3"), text("done")])
        self.assertIn("out", result.stdout)
        self.assertIn("exit code 3", self.tool_results()[0])

    def test_no_terminal_means_no(self):
        mark = self.home / "ran"
        result = self.askdo("x", replies=[bash(f"touch '{mark}'"), text("ok")])
        self.assertIn("no terminal", result.stdout)
        self.assertFalse(mark.exists())

    def test_answer_yes_is_for_one_command(self):
        one, two = self.home / "one", self.home / "two"
        self.terminal("x", replies=[bash(f"touch '{one}'", f"touch '{two}'"), text("ok")],
                      answers=[(ASK, "y"), (ASK, "n")])
        self.assertTrue(one.exists())
        self.assertFalse(two.exists())

    def test_enter_runs_unless_configured(self):
        mark = self.home / "ran"
        self.env["ASKDO_ENTER"] = "no"
        self.terminal("x", replies=[bash(f"touch '{mark}'"), text("ok")], answers=[(ASK, "")])
        self.assertFalse(mark.exists())
        del self.env["ASKDO_ENTER"]
        self.terminal("x", replies=[bash(f"touch '{mark}'"), text("ok")], answers=[(ASK, "")])
        self.assertTrue(mark.exists())

    def test_end_of_input_is_not_enter(self):
        mark = self.home / "ran"
        self.terminal("x", replies=[bash(f"touch '{mark}'"), text("ok")], answers=[(ASK, "\x04")])
        self.assertFalse(mark.exists())

    def test_early_enter_does_not_approve(self):
        mark = self.home / "ran"
        self.terminal("x", replies=[bash("echo first; sleep 1"), bash(f"touch '{mark}'"), text("ok")],
                      answers=[(ASK, "y"), ("│ first", ""), (ASK, "n")])
        self.assertFalse(mark.exists())

    def test_answer_all_covers_the_rest_of_the_run_only(self):
        one, two, three = (self.home / n for n in ("one", "two", "three"))
        output, _ = self.terminal(
            "x", replies=[bash(f"touch '{one}'"), bash(f"touch '{two}'"), text("ok")], answers=[(ASK, "a")])
        self.assertEqual(output.count(ASK), 1)
        self.assertTrue(one.exists() and two.exists())
        self.terminal("-c", "x", replies=[bash(f"touch '{three}'"), text("ok")], answers=[(ASK, "n")])
        self.assertFalse(three.exists())

    def test_answer_in_words_declines_and_reaches_the_model(self):
        mark = self.home / "ran"
        self.terminal("x", replies=[bash(f"touch '{mark}'"), text("ok")], answers=[(ASK, "use brew instead")])
        self.assertFalse(mark.exists())
        self.assertIn("declined to run this command and said: use brew instead", self.tool_results()[0])

    def test_early_typing_does_not_approve(self):
        mark = self.home / "ran"
        self.terminal("x", replies=[bash("echo first; sleep 1"), bash(f"touch '{mark}'"), text("ok")],
                      answers=[(ASK, "y"), ("│ first", "y"), (ASK, "n")])
        self.assertFalse(mark.exists())

    def test_timeout(self):
        self.askdo("-y", "x", replies=[bash("sleep 20", timeout=1), text("ok")])
        self.assertIn("timed out after 1s", self.tool_results()[0])

    def test_long_output_is_cut(self):
        self.askdo("-y", "x", replies=[bash("seq 1 20000"), text("ok")])
        self.assertLess(len(self.tool_results()[0]), 12_200)
        self.assertIn("20000", self.tool_results()[0])

    def test_control_characters_are_shown(self):
        result = self.askdo("x", replies=[bash("echo \x1b[2K"), text("ok")])
        self.assertNotIn("\x1b[2K", result.stdout)

    # failures

    def test_cut_off_reply_runs_nothing(self):
        mark = self.home / "ran"
        event = bash(f"touch '{mark}'")[0]
        event["choices"][0]["finish_reason"] = None
        result = self.askdo("-y", "x", replies=[b"data: " + json.dumps(event).encode() + b"\n\n"])
        self.assertIn("cut off", result.stdout)
        self.assertFalse(mark.exists())

    def test_errors_are_one_line(self):
        self.assertIn("HTTP 401", self.askdo("x", replies=[401]).stdout)
        self.assertNotIn("Traceback", self.askdo("x", replies=[b"data: {broken\n\n"]).stdout)
        self.env["ASKDO_BASE_URL"] = "nonsense"
        self.assertNotIn("Traceback", self.askdo("x").stdout)

    def test_missing_key_points_to_setup(self):
        self.bare_env()
        self.assertIn("askdo --setup", self.askdo("x").stdout)

    # setup

    def test_setup_saves_and_works(self):
        self.bare_env()
        output, code = self.terminal("--setup", replies=[text("ready")], answers=[
            ("Endpoint", self.url), ("API key", "secret-key"), ("Model", "m1")])
        self.assertEqual(code, 0, output)
        self.assertNotIn("secret-key", output)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.askdo("hi", replies=[text("ok")])
        body, authorization = self.server.seen[-1]
        self.assertEqual((body["model"], authorization), ("m1", "Bearer secret-key"))

    def test_setup_keeps_other_lines_and_current_values(self):
        self.bare_env()
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f"# note\nASKDO_API_KEY=old\nASKDO_BASE_URL={self.url}\nASKDO_MODEL=m1\nASKDO_TOOLS=off\n")
        self.terminal("--setup", replies=[text("ready")], answers=[
            ("Endpoint", ""), ("API key", ""), ("Model", "m2")])
        saved = self.config.read_text()
        for line in ("# note", "ASKDO_API_KEY=old", "ASKDO_MODEL=m2", "ASKDO_TOOLS=off"):
            self.assertIn(line, saved)

    def test_setup_never_sends_the_old_key_to_a_new_endpoint(self):
        self.bare_env()
        self.config.parent.mkdir(parents=True)
        self.config.write_text("ASKDO_API_KEY=old\nASKDO_BASE_URL=https://example.invalid\nASKDO_MODEL=m1\n")
        self.terminal("--setup", replies=[text("ready")], answers=[
            ("Endpoint", self.url), ("API key", ""), ("Model", "m2")])
        self.assertEqual(self.server.seen[-1][1], "Bearer none")

    def test_setup_failed_test_saves_nothing_by_default(self):
        self.bare_env()
        output, code = self.terminal("--setup", replies=[401], answers=[
            ("Endpoint", self.url), ("API key", "bad"), ("Model", "m1"), ("Save anyway", "")])
        self.assertIn("HTTP 401", output)
        self.assertEqual(code, 1)
        self.assertFalse(self.config.exists())

    # the > prompt

    def test_prompt_keeps_one_conversation(self):
        output, code = self.terminal(replies=[text("one"), text("two")], answers=[
            ("> ", "what's a * file?"), ("> ", "and (this)?"), ("> ", "")])
        self.assertEqual(code, 0, output)
        said = [m["content"] for m in self.server.seen[-1][0]["messages"][1:]]
        self.assertEqual(said, ["what's a * file?", "one", "and (this)?"])
        output, _ = self.terminal("-c", replies=[text("three")], answers=[("> ", "more"), ("> ", "")])
        self.assertIn('continuing "and (this)?" (just now)', output)
        self.assertEqual(len(self.server.seen[-1][0]["messages"]), 6)

    def test_prompt_survives_an_error(self):
        output, code = self.terminal(replies=[401, text("fine")], answers=[
            ("> ", "bad"), ("> ", "good"), ("> ", "")])
        self.assertIn("HTTP 401", output)
        self.assertEqual(code, 0, output)
        self.assertEqual([m["content"] for m in self.server.seen[-1][0]["messages"][1:]], ["good"])

    def test_prompt_answer_all_ends_with_the_question(self):
        mark = self.home / "ran"
        self.terminal(replies=[bash("true"), text("ok"), bash(f"touch '{mark}'"), text("ok")], answers=[
            ("> ", "x"), (ASK, "a"), ("> ", "y"), (ASK, "n"), ("> ", "")])
        self.assertFalse(mark.exists())

    def test_pasted_lines_are_one_question(self):
        self.terminal(replies=[text("ok")], answers=[("> ", "line one\nline two"), ("> ", "")])
        self.assertEqual(self.server.seen[-1][0]["messages"][-1]["content"], "line one\nline two")

    def test_no_text_and_no_terminal_shows_help(self):
        result = self.askdo()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stdout)

    # context, reset, handoff, alias

    def test_notes_and_agents_file_reach_the_model(self):
        self.askdo("hi", replies=[text("ok")])
        self.assertNotIn("Notes from the user", self.server.seen[-1][0]["messages"][0]["content"])
        self.config.parent.mkdir(parents=True)
        self.config.with_name("notes.md").write_text("I use zsh. " + "x" * 5000)
        result = self.askdo("hi", replies=[text("ok")])
        system = self.server.seen[-1][0]["messages"][0]["content"]
        self.assertIn("I use zsh.", system)
        self.assertLess(len(system), 5500)
        self.assertIn("only the first", result.stdout)
        (self.home / "AGENTS.md").write_text("rules")
        self.server.replies[:] = [text("ok")]
        subprocess.run([sys.executable, SCRIPT, "hi"], env=self.env, cwd=self.home,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=30)
        self.assertIn("AGENTS.md", self.server.seen[-1][0]["messages"][0]["content"])

    def test_notes_opens_the_editor(self):
        self.env["EDITOR"] = "echo editing"
        self.env.pop("VISUAL", None)
        output, _ = self.terminal("-n")
        self.assertIn(f"editing {self.config.with_name('notes.md')}", output)

    def test_reset_with_text_asks_it(self):
        self.askdo("hi", replies=[text("ok")])
        self.askdo("-r", "new", replies=[text("ok")])
        self.assertEqual(len(self.server.seen[-1][0]["messages"]), 2)
        self.assertIn("forgot", self.askdo("-r").stdout)
        self.assertIn("no conversation to continue", self.askdo("-c", "x", replies=[text("ok")]).stdout)

    def test_hand_off(self):
        tools = self.home / "bin"
        tools.mkdir()
        for name in ("claude", "opencode", "hermes", "codex"):
            (tools / name).write_text('#!/bin/sh\nprintf "[%s]" "$@"\n')
            (tools / name).chmod(0o755)
        self.env["PATH"] = f"{tools}:{self.env['PATH']}"
        self.assertIn("no conversation", self.askdo("--to", "claude").stdout)
        self.askdo("-y", "list it", replies=[bash("echo found"), text("one file")])
        file = self.home / ".local/state/askdo/handoff/conversation.md"
        for name in ("claude", "opencode", "hermes", "codex"):
            output, code = self.terminal("-t", name, "fix it")
            self.assertEqual(code, 0, output)
            self.assertIn("Now: fix it]", output)
            self.assertIn(str(file), output)
        saved = file.read_text()
        for part in ("list it", "echo found", "[exit code 0]", "one file"):
            self.assertIn(part, saved)
        self.assertNotIn("You are `askdo`", saved)
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertIn("needs one of", self.askdo("--to", "vim").stdout)

    def test_alias_is_added_once_and_only_for_zsh(self):
        rc = self.home / ".zshrc"
        self.askdo("--alias")
        self.assertFalse(rc.exists())
        self.env["SHELL"] = "/bin/zsh"
        rc.write_text("export A=1")
        self.askdo("--alias")
        self.askdo("--alias")
        saved = rc.read_text()
        self.assertTrue(saved.startswith("export A=1\n"))
        self.assertEqual(saved.count("alias askdo='noglob askdo'"), 1)

    def test_setup_asks_before_adding_the_alias(self):
        self.bare_env()
        self.env["SHELL"] = "/bin/zsh"
        first = [("Endpoint", self.url), ("API key", "k"), ("Model", "m1")]
        self.terminal("--setup", replies=[text("ready")], answers=first + [("Add an alias", "")])
        self.assertFalse((self.home / ".zshrc").exists())
        self.terminal("--setup", replies=[text("ready")], answers=first + [("Add an alias", "y")])
        self.assertIn("noglob", (self.home / ".zshrc").read_text())

    # packaging

    def test_versions_match(self):
        package = json.loads((ROOT / "package.json").read_text())
        self.assertEqual(self.askdo("--version").stdout.strip(), f"askdo {package['version']}")


if __name__ == "__main__":
    unittest.main()
