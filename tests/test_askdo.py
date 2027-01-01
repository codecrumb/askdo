"""End-to-end tests: the real script against a fake model server. Run: python3 tests/test_askdo.py"""
import json
import os
import pty
import select
import shutil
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


def call(name, **arguments):
    return [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c0", "function": {
        "name": name, "arguments": json.dumps(arguments)}}]}, "finish_reason": "tool_calls"}]}]


def claude(*blocks, stop="end_turn"):
    """Anthropic events. A block is text, ("think", text, signature) or ("bash", id, command)."""
    events = [{"type": "message_start", "message": {}}]
    for i, block in enumerate(blocks):
        if isinstance(block, str):
            start, deltas = {"type": "text", "text": ""}, [{"type": "text_delta", "text": block}]
        elif block[0] == "think":
            start = {"type": "thinking", "thinking": "", "signature": ""}
            deltas = [{"type": "thinking_delta", "thinking": block[1]}, {"type": "signature_delta", "signature": block[2]}]
        else:
            start = {"type": "tool_use", "id": block[1], "name": "bash", "input": {}}
            whole = json.dumps({"command": block[2]})
            deltas = [{"type": "input_json_delta", "partial_json": part} for part in ("", whole[:5], whole[5:])]
        events.append({"type": "content_block_start", "index": i, "content_block": start})
        events += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": i})
    return events + [{"type": "message_delta", "delta": {"stop_reason": stop}}, {"type": "message_stop"}]


def responses(*items, end="response.completed", **response):
    events = []
    for item in items:
        for part in item.get("content") or []:
            events.append({"type": "response.output_text.delta", "delta": part["text"]})
        events.append({"type": "response.output_item.done", "item": item})
    return events + [{"type": end, "response": response}]


def said(content):
    return {"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
            "content": [{"type": "output_text", "text": content, "annotations": []}]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.lists.append((self.path, dict(self.headers)))
        models = self.server.models
        self.send_response(models if isinstance(models, int) else 200)
        if models == 302:
            self.send_header("Location", "/elsewhere")
        self.end_headers()
        if not isinstance(models, int):
            self.wfile.write(json.dumps({"data": models}).encode())

    def do_POST(self):
        self.server.paths.append(self.path)
        self.server.headers = dict(self.headers)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/tavily"):
            self.server.web.append((self.path, body, dict(self.headers)))
            status, reply = self.server.web_reply
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())
            return
        self.server.seen.append((body, self.headers["Authorization"]))
        reply = self.server.replies.pop(0)
        if isinstance(reply, int):
            self.send_response(reply)
            self.end_headers()
            self.wfile.write(b"<html><title>Blocked</title><p>long" if reply == 403 else b"no such key")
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
        self.home, self.cwd = Path(folder.name), None
        self.config = self.home / ".config/askdo/config"
        self.providers = self.config.with_name("providers.json")
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen, self.server.replies = [], []
        self.server.web, self.server.web_reply = [], (200, {"results": []})
        self.server.paths, self.server.lists, self.server.models = [], [], 404
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ASKDO_")}
        self.env.update(HOME=str(self.home), ASKDO_API_KEY="k", ASKDO_BASE_URL=self.url, ASKDO_MODEL="base", SHELL="/bin/bash",
                        ASKDO_TAVILY_URL=self.url + "/tavily")
        self.env.pop("ZDOTDIR", None)

    def bare_env(self):
        for name in ("ASKDO_API_KEY", "ASKDO_BASE_URL", "ASKDO_MODEL"):
            del self.env[name]

    def askdo(self, *args, replies=(), stdin=None):
        """Run without a terminal."""
        self.server.replies[:] = replies
        extra = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, SCRIPT, *args], env=self.env, text=True, timeout=30, cwd=self.cwd,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, **extra)

    def conversations(self):
        return list((self.home / ".local/state/askdo/conversations").glob("*.json"))

    def project(self):
        """Make a folder and run askdo in it from now on."""
        folder = self.home / "project"
        folder.mkdir()
        self.cwd = folder
        return folder

    def terminal(self, *args, replies=(), answers=()):
        """Run on a real pseudo-terminal, answering each (question, answer) in order."""
        self.server.replies[:] = replies
        pid, fd = pty.fork()
        if pid == 0:
            if self.cwd:
                os.chdir(self.cwd)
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
        history, = self.conversations()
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

    def test_long_piped_input_keeps_the_end(self):
        result = self.askdo("why?", stdin="first\n" + "x" * 900_000 + "\nthe error", replies=[text("ok")])
        sent = self.server.seen[-1][0]["messages"][-1]["content"]
        self.assertIn("first\n", sent)
        self.assertTrue(sent.endswith("the error"))
        self.assertIn("cut here", sent)
        self.assertLess(len(sent), 64_200)
        self.assertIn("only its start and end are used", result.stdout)

    def test_empty_pipe_gives_a_hint(self):
        self.assertIn("2>&1", self.askdo("why?", stdin="", replies=[text("ok")]).stdout)
        self.assertIn("(empty)", self.server.seen[-1][0]["messages"][-1]["content"])
        self.assertNotIn("2>&1", self.askdo("why?", replies=[text("ok")]).stdout)   # /dev/null is no pipe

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

    def test_background_program_keeps_running(self):
        started = time.time()
        self.askdo("-y", "x", replies=[bash(f"sleep 30 > '{self.home}/log' 2>&1 & echo $!"), text("ok")])
        self.assertLess(time.time() - started, 15)
        pid = int(self.tool_results()[0].split()[0])
        os.kill(pid, 9)   # fails if it is gone

    def test_long_output_is_cut(self):
        self.askdo("-y", "x", replies=[bash("seq 1 20000"), text("ok")])
        self.assertLess(len(self.tool_results()[0]), 12_200)
        self.assertIn("20000", self.tool_results()[0])

    def test_control_characters_are_shown(self):
        result = self.askdo("x", replies=[bash("echo \x1b[2K"), text("ok")])
        self.assertNotIn("\x1b[2K", result.stdout)

    def test_workdir_is_used_and_shown(self):
        folder = self.home / "sub"
        folder.mkdir()
        result = self.askdo("-y", "x", replies=[bash("pwd", workdir=str(folder)), text("ok")])
        self.assertIn(str(folder.resolve()), self.tool_results()[0])
        self.assertIn("(in ~/sub) $ pwd", result.stdout)
        self.askdo("-y", "x", replies=[bash("pwd", workdir=str(self.home / "none")), text("ok")])
        self.assertIn("there is no directory", self.tool_results()[0])

    # files

    def test_write_shows_the_file_and_asks(self):
        file = self.home / "new/page.html"
        make = call("write", filePath=str(file), content="<p>\nhello\n")   # the name OpenCode uses
        output, _ = self.terminal("x", replies=[make, text("ok")], answers=[(ASK, "n")])
        self.assertIn("(new file, 2 lines)", output)
        self.assertIn("+hello", output)
        self.assertFalse(file.parent.exists())
        self.assertIn("declined this write", self.tool_results()[0])
        self.assertIn("no terminal", self.askdo("x", replies=[make, text("ok")]).stdout)
        self.assertFalse(file.exists())
        self.terminal("x", replies=[make, text("ok")], answers=[(ASK, "y")])
        self.assertEqual(file.read_text(), "<p>\nhello\n")

    def test_overwrite_shows_what_changes_and_keeps_the_mode(self):
        file = self.home / "run.sh"
        file.write_text("one\ntwo\n")
        file.chmod(0o755)
        link = self.home / "link"
        link.symlink_to(file)
        result = self.askdo("-y", "x", replies=[call("write", file_path=str(link), content="one\nthree\n"), text("ok")])
        self.assertIn("write ~/run.sh (replaces the file", result.stdout)
        self.assertIn("-two", result.stdout)
        self.assertIn("+three", result.stdout)
        self.assertEqual(file.read_text(), "one\nthree\n")
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o755)
        self.assertTrue(link.is_symlink())

    def test_long_change_says_what_is_hidden(self):
        result = self.askdo("-y", "x", replies=[
            call("write", file_path=str(self.home / "f"), content="line\n" * 100), text("ok")])
        self.assertIn("40 more lines, not shown", result.stdout)

    def test_enter_does_not_approve_hidden_lines(self):
        file = self.home / "f"
        for content, last in (("line\n" * 100 + "the end\n", "+the end"), ("x" * 400 + "tail", "xtail")):
            write = call("write", file_path=str(file), content=content)
            output, _ = self.terminal("x", replies=[write, text("ok")], answers=[(ASK, ""), (ASK, "n")])
            self.assertIn("[D]isplay all", output)
            self.assertIn(last, output)
            self.assertFalse(file.exists())
        self.terminal("x", replies=[write, text("ok")], answers=[(ASK, ""), (ASK, "")])
        self.assertTrue(file.exists())
        file.unlink()
        self.env["ASKDO_ENTER"] = "no"
        self.terminal("x", replies=[write, text("ok")], answers=[(ASK, "d"), (ASK, "")])
        self.assertFalse(file.exists())

    # the current directory

    def reads(self, path):
        self.askdo("x", replies=[call("read", file_path=str(path)), text("ok")])
        return "declined" not in self.tool_results()[0]

    def test_reads_in_the_current_directory_only(self):
        outside = self.home / "outside.txt"
        folder = self.project()
        (folder / "sub").mkdir()
        (folder / ".git").mkdir()
        (self.home / "project2").mkdir()
        for file in (outside, folder / "a.txt", folder / "sub/b.txt", folder / ".env", folder / ".git/config",
                     folder / "server.pem", folder / "my-secrets.json", self.home / "project2/c.txt"):
            file.write_text("x")
        (folder / "link.txt").symlink_to(outside)
        for path in ("a.txt", "sub/b.txt", folder / "a.txt"):
            self.assertTrue(self.reads(path), path)
        for path in ("../outside.txt", "link.txt", ".env", ".git/config", "server.pem", "my-secrets.json", "../project2/c.txt"):
            self.assertFalse(self.reads(path), path)
        self.env["ASKDO_FOLDER"] = "ask"
        self.assertFalse(self.reads("a.txt"))
        del self.env["ASKDO_FOLDER"]
        for self.cwd in (self.home, "/"):
            self.assertFalse(self.reads(outside))

    def test_edit_mode(self):
        folder = self.project()
        def write(*flags, path="new.txt"):
            self.askdo(*flags, "x", replies=[call("write", file_path=path, content="x"), text("ok")])
            return (folder / path).exists()
        self.assertFalse(write())
        self.assertFalse(write("-e", path="../out.txt"))
        self.assertFalse(write("-e", path=".envrc"))
        self.assertTrue(write("-e"))
        self.env["ASKDO_FOLDER"] = "edit"
        self.assertTrue(write(path="two.txt"))
        self.askdo("x", replies=[bash("touch three.txt"), text("ok")])
        self.assertFalse((folder / "three.txt").exists())   # commands still ask

    # undo

    def test_undo(self):
        old, new = self.home / "old", self.home / "new"
        old.write_bytes(b"one\r\n")
        self.askdo("-y", "x", replies=[
            call("write", file_path=str(old), content="two"), call("edit", file_path=str(old), old_string="two", new_string="three"),
            call("write", file_path=str(new), content="n"), text("ok")])
        self.askdo("no changes", replies=[text("ok")])
        saved, = (self.home / ".local/state/askdo/undo").glob("*")
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        result = self.askdo("--undo")
        self.assertIn("restored ~/old", result.stdout)
        self.assertIn("deleted ~/new", result.stdout)
        self.assertEqual(old.read_bytes(), b"one\r\n")
        self.assertFalse(new.exists())
        self.assertIn("no file changes to undo", self.askdo("--undo").stdout)

    def test_undo_goes_back_one_question_at_a_time(self):
        file = self.home / "f"
        for content in ("one", "two"):
            self.askdo("-y", "x", replies=[call("write", file_path=str(file), content=content), text("ok")])
        self.askdo("--undo")
        self.assertEqual(file.read_text(), "one")
        self.askdo("--undo")
        self.assertFalse(file.exists())

    def test_undo_leaves_later_changes_alone(self):
        file = self.home / "f"
        file.write_text("old")
        self.askdo("-y", "x", replies=[call("write", file_path=str(file), content="new"), text("ok")])
        file.write_text("mine")
        self.assertIn("left ~/f alone", self.askdo("--undo").stdout)
        self.assertEqual(file.read_text(), "mine")
        kept, = (self.home / ".local/state/askdo/undo").glob("*.skipped")
        self.assertIn('"old": "old"', kept.read_text())

    def test_undo_folder_stays_small(self):
        folder = self.home / ".local/state/askdo/undo"
        def write(i):
            self.askdo("-y", "x", replies=[call("write", file_path=str(self.home / "f"), content=str(i)), text("ok")])
        for i in range(12):
            write(i)
        self.assertEqual(len(list(folder.iterdir())), 10)
        for name in ("a.json", "b.skipped"):
            (folder / name).write_text("x" * 15_000_000)
        write("new")   # 30 MB is too much, so the older big file and all before it go
        self.assertEqual(len(list(folder.iterdir())), 2)
        for file in folder.iterdir():
            os.utime(file, (1, 1))
        self.askdo("no changes", replies=[text("ok")])
        self.assertEqual(list(folder.iterdir()), [])

    def test_file_changed_while_asking_is_not_overwritten(self):
        file = self.home / "f"
        file.write_text("old")
        class Late(str):   # changes the file at the moment the answer is typed
            def __add__(self, other):
                file.write_text("mine")
                return str(self) + other
        self.terminal("x", replies=[call("write", file_path=str(file), content="new"), text("ok")],
                      answers=[(ASK, Late("y"))])
        self.assertEqual(file.read_text(), "mine")
        self.assertIn("changed in the meantime", self.tool_results()[0])

    def test_edit(self):
        file = self.home / "f"
        file.write_bytes(b"a\r\nb\r\na\r\n")
        def edit(old, new, **more):
            self.askdo("-y", "x", replies=[
                call("edit", file_path=str(file), old_string=old, new_string=new, **more), text("ok")])
            return self.tool_results()[0]
        self.assertIn("2 times", edit("a", "z"))
        self.assertIn("is not in", edit("missing", "z"))
        self.assertIn("is not in", edit("", "z"))
        self.assertEqual(file.read_bytes(), b"a\r\nb\r\na\r\n")
        self.assertIn("Saved", edit("a\nb", "a\nc"))
        self.assertEqual(file.read_bytes(), b"a\r\nc\r\na\r\n")
        edit("a", "z", replace_all=True)
        self.assertEqual(file.read_bytes(), b"z\r\nc\r\nz\r\n")

    def test_read(self):
        file = self.home / "f"
        file.write_text("".join(f"line {i}\n" for i in range(1, 5001)))
        self.askdo("-y", "x", replies=[call("read", file_path=str(file), offset=10, limit=2), text("ok")])
        self.assertEqual(self.tool_results()[0], "line 10\nline 11\n\n[lines 10-11 of 5000]")
        self.askdo("-y", "x", replies=[call("read", file_path=str(file)), text("ok")])
        self.assertLess(len(self.tool_results()[0]), 12_200)
        self.askdo("x", replies=[call("read", file_path=str(file)), text("ok")])
        self.assertIn("declined", self.tool_results()[0])
        file.write_bytes(b"\xff\xfe\x00")
        self.askdo("-y", "x", replies=[call("read", file_path=str(file)), text("ok")])
        self.assertIn("not a UTF-8", self.tool_results()[0])
        self.askdo("-y", "x", replies=[call("read", file_path=str(self.home)), text("ok")])
        self.assertIn("not a regular file", self.tool_results()[0])

    # web

    def test_search_works_without_and_with_a_key(self):
        self.server.web_reply = (200, {"results": [{"title": "T", "url": "https://e.com", "content": "C"}]})
        self.askdo("-y", "x", replies=[call("web_search", query="q"), text("ok")])
        path, body, headers = self.server.web[-1]
        self.assertEqual((path, body["query"]), ("/tavily/search", "q"))
        self.assertEqual(headers["X-Tavily-Access-Mode"], "keyless")
        self.assertNotIn("Authorization", headers)   # never the model's key
        self.assertEqual(self.tool_results()[0], "T\nhttps://e.com\nC")
        self.env["ASKDO_TAVILY_KEY"] = "tvly-1"
        self.askdo("-y", "x", replies=[call("web_search", query="q"), text("ok")])
        self.assertEqual(self.server.web[-1][2]["Authorization"], "Bearer tvly-1")

    def test_search_asks_first(self):
        self.askdo("x", replies=[call("web_search", query="q"), text("ok")])
        self.assertEqual(self.server.web, [])

    def test_search_limit_points_to_a_key(self):
        self.server.web_reply = (429, {})
        result = self.askdo("-y", "x", replies=[call("web_search", query="q"), text("ok")])
        self.assertIn("ASKDO_TAVILY_KEY", result.stdout)
        self.assertIn("free limit", self.tool_results()[0])
        self.assertIn("Do not use web_search", self.tool_results()[0])
        self.assertNotIn("Do not use web_search", result.stdout)

    def test_fetch(self):
        self.server.web_reply = (200, {"results": [{"url": "u", "raw_content": "x" * 20_000}]})
        self.askdo("-y", "x", replies=[call("web_fetch", url="https://e.com"), text("ok")])
        self.assertIn("rest of the page was cut", self.tool_results()[0])
        self.server.web_reply = (200, {"results": [], "failed_results": [{"url": "u", "error": "blocked"}]})
        self.askdo("-y", "x", replies=[call("web_fetch", url="https://e.com"), text("ok")])
        self.assertIn("blocked", self.tool_results()[0])
        self.askdo("-y", "x", replies=[call("web_fetch", url="file:///etc/passwd"), text("ok")])
        self.assertIn("must start with http", self.tool_results()[0])

    def test_web_off(self):
        self.env["ASKDO_WEB"] = "off"
        self.askdo("-y", "x", replies=[call("web_search", query="q"), text("ok")])
        names = [t["function"]["name"] for t in self.server.seen[-1][0]["tools"]]
        self.assertEqual(names, ["bash", "read", "write", "edit"])
        self.assertIn("there is no tool", self.tool_results()[0])
        self.assertEqual(self.server.web, [])

    # going on and stopping

    def test_wrong_calls_are_shown_and_stop_early(self):
        result = self.askdo("-y", "x", replies=[call("patch", a=1)] * 5)
        self.assertIn("there is no tool 'patch'. You have: bash, read", result.stdout)
        self.assertIn("3 tool calls in a row wrong", result.stdout)
        self.assertEqual(len(self.server.seen), 3)
        wrong = call("write", content="x")
        self.askdo("-y", "x", replies=[wrong, wrong, bash("true"), wrong, wrong, text("ok")])
        self.assertIn("write needs: file_path", self.tool_results()[0])
        self.assertEqual(len(self.server.seen), 9)
        self.askdo("-y", "x", replies=[bash(5), text("ok")])
        self.assertIn("command must be of type string", self.tool_results()[0])

    def test_asks_to_keep_going(self):
        more = "keep going? [Y/n] "
        output, _ = self.terminal("x", replies=[bash("true")] * 17 + [text("finished")],
                                  answers=[(ASK, "a"), (more, "")])
        self.assertIn("finished", output)
        output, _ = self.terminal("x", replies=[bash("true")] * 17, answers=[(ASK, "a"), (more, "n")])
        self.assertIn("stopped after 16 rounds", output)
        self.askdo("-c", "go on", replies=[text("ok")])
        self.assertEqual(len(self.tool_results()), 16)

    def test_yes_flag_stops_at_the_limit(self):
        output, _ = self.terminal("-y", "x", replies=[bash("true")] * 17)
        self.assertIn("stopped after 16 rounds", output)
        self.assertNotIn("keep going?", output)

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
        self.assertTrue(self.askdo("x", replies=[403]).stdout.endswith(": Blocked\n"))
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
            ("name or URL", self.url), ("API [", ""), ("API key", "secret-key"), ("Model", "m1")])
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
            ("name or URL", ""), ("API [", ""), ("API key", ""), ("Model", "m2")])
        saved = self.config.read_text()
        for line in ("# note", "ASKDO_API_KEY=old", "ASKDO_MODEL=m2", "ASKDO_TOOLS=off"):
            self.assertIn(line, saved)

    def test_setup_never_sends_the_old_key_to_a_new_endpoint(self):
        self.bare_env()
        self.config.parent.mkdir(parents=True)
        self.config.write_text("ASKDO_API_KEY=old\nASKDO_BASE_URL=https://example.invalid\nASKDO_MODEL=m1\n")
        self.terminal("--setup", replies=[text("ready")], answers=[
            ("name or URL", self.url), ("API [", ""), ("API key", ""), ("Model", "m2")])
        self.assertEqual(self.server.seen[-1][1], "Bearer none")

    def test_setup_failed_test_saves_nothing_by_default(self):
        self.bare_env()
        output, code = self.terminal("--setup", replies=[401], answers=[
            ("name or URL", self.url), ("API [", ""), ("API key", "bad"), ("Model", "m1"), ("Save anyway", "")])
        self.assertIn("HTTP 401", output)
        self.assertEqual(code, 1)
        self.assertFalse(self.config.exists())

    def write_config(self, **settings):
        self.bare_env()
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text("".join(f"ASKDO_{k}={v}\n" for k, v in settings.items()))

    def test_setup_switches_back_without_the_key(self):
        self.write_config(API_KEY="one", BASE_URL=self.url, MODEL="m1", EXTRA='{"a":1}', TOOLS="off")
        other = self.url + "/other"
        self.terminal("--setup", replies=[text("ready")], answers=[
            ("name or URL", other), ("API [", ""), ("API key", "two"), ("Model", "m2")])
        self.assertNotIn("a", self.server.seen[-1][0])
        saved = self.config.read_text()
        self.assertNotIn("EXTRA", saved)
        self.assertIn("ASKDO_TOOLS=off", saved)
        self.assertEqual(stat.S_IMODE(self.providers.stat().st_mode), 0o600)
        output, code = self.terminal("--setup", replies=[text("ready")], answers=[
            ("name or URL", self.url), ("API [", ""), ("API key", ""), ("Model", "")])
        self.assertEqual(code, 0, output)
        body, authorization = self.server.seen[-1]
        self.assertEqual((body["model"], body["a"], authorization), ("m1", 1, "Bearer one"))
        self.assertIn('ASKDO_EXTRA={"a":1}', self.config.read_text())
        self.assertEqual(json.loads(self.providers.read_text())[other]["ASKDO_API_KEY"], "two")

    def test_setup_lists_filters_and_checks_models(self):
        self.bare_env()
        self.server.models = [{"id": f"big-{i}", "created": i} for i in range(30)] + [
            {"id": "text-embed-1", "created": 99}, {"id": "bad\nASKDO_TOOLS=on", "created": 99}, {"id": "models/tiny-x", "created": 50}]
        output, code = self.terminal("--setup", replies=[text("ready")], answers=[
            ("name or URL", self.url), ("API [", "1"), ("API key", "k"),
            ("number or name", "99"), ("number or name", "nope"), ("Use it anyway", "n"),
            ("number or name", "big 2"), ("number or name", "2")])
        self.assertEqual(code, 0, output)
        self.assertIn(" 1 tiny-x", output)
        self.assertIn("16 more", output)
        self.assertNotIn("embed", output)
        self.assertNotIn("bad", output)
        self.assertIn("ASKDO_MODEL=big-28\n", self.config.read_text())
        self.assertEqual(self.server.lists[0][1]["Authorization"], "Bearer k")

    def test_setup_picks_a_provider_by_name(self):
        self.write_config(API_KEY="old", BASE_URL="https://api.anthropic.com/v1", MODEL="m1")
        output, _ = self.terminal("--setup", answers=[
            ("name or URL", "open"), ("name or URL", "nothing"), ("name or URL", "ollama"), ("API key", "a b")])
        self.assertIn(" 1 Anthropic (current)", output)
        self.assertIn("more than one: OpenAI, OpenRouter", output)
        self.assertIn("odd character", output)
        self.assertNotIn("API [", output)
        self.assertIn("API_KEY=old", self.config.read_text())

    def test_the_key_does_not_follow_a_redirect(self):
        self.bare_env()
        self.server.models = 302
        self.terminal("--setup", replies=[text("ready")], answers=[
            ("name or URL", self.url), ("API [", ""), ("API key", "k"), ("Model", "m")])
        self.assertEqual([path for path, _ in self.server.lists], ["/models"])

    # other APIs

    def test_unknown_api_is_refused(self):
        self.env["ASKDO_API"] = "soap"
        self.assertIn("must be one of", self.askdo("x").stdout)

    def test_another_format_is_one_line(self):
        self.env["ASKDO_API"] = "anthropic"
        result = self.askdo("x", replies=[[{"type": "content_block_start"}]])
        self.assertIn("is not anthropic", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_setup_for_anthropic(self):
        self.bare_env()
        self.server.models = [{"id": "claude-a", "created_at": "2026"}, {"id": "claude-b", "created_at": "2025"}]
        _, code = self.terminal("--setup", replies=[claude("ready")], answers=[
            ("name or URL", self.url + "/anthropic"), ("API [anthropic]", ""), ("API key", "k"), ("Model", "1")])
        self.assertEqual(code, 0)
        self.assertEqual(self.server.lists[0][0], "/anthropic/v1/models?limit=1000")
        self.assertEqual(self.server.paths[-1], "/anthropic/v1/messages")
        self.assertIn("ASKDO_API=anthropic\n", self.config.read_text())

    def test_anthropic_tools_and_thinking(self):
        self.env["ASKDO_API"] = "anthropic"
        result = self.askdo("-y", "x", replies=[
            claude(("think", "hm", "sig"), "Looking.", ("bash", "t1", "echo one"), ("bash", "t2", "echo two"), stop="tool_use"),
            claude("done")])
        self.assertIn("Looking.\n", result.stdout)
        self.assertIn("done", result.stdout)
        body = self.server.seen[-1][0]
        headers = {k.lower(): v for k, v in self.server.headers.items()}
        self.assertEqual((headers["x-api-key"], self.server.paths[-1]), ("k", "/v1/messages"))
        self.assertIn("You are `askdo`", body["system"])
        self.assertEqual(body["tools"][0]["input_schema"]["required"], ["command"])
        user, assistant, results = body["messages"]
        self.assertEqual(assistant["content"], [
            {"type": "thinking", "thinking": "hm", "signature": "sig"}, {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "echo one"}},
            {"type": "tool_use", "id": "t2", "name": "bash", "input": {"command": "echo two"}}])
        self.assertEqual([r["tool_use_id"] for r in results["content"]], ["t1", "t2"])
        self.assertIn("two", results["content"][1]["content"])

        def thinking():
            return "signature" in json.dumps(self.server.seen[-1][0]["messages"])
        self.askdo("-c", "same", replies=[claude("ok")])
        self.assertTrue(thinking())
        # Signed thinking is only valid under the system prompt it was made with.
        self.config.parent.mkdir(parents=True)
        self.config.with_name("notes.md").write_text("new note")
        self.askdo("-c", "changed", replies=[claude("ok")])
        self.assertFalse(thinking())
        self.assertIn("tool_use", json.dumps(self.server.seen[-1][0]["messages"]))

    def test_anthropic_replies_that_stop_early_run_nothing(self):
        self.env["ASKDO_API"] = "anthropic"
        mark = self.home / "ran"
        call = ("bash", "t1", f"touch '{mark}'")
        for reply, expected in ((claude(call, stop="max_tokens"), "length limit"), (claude(call, stop="refusal"), "declined"),
                                (claude(call, stop="tool_use")[:-2], "cut off"),
                                ([{"type": "error", "error": {"message": "overloaded"}}], "overloaded")):
            self.assertIn(expected, self.askdo("-y", "x", replies=[reply]).stdout)
        self.assertFalse(mark.exists())

    def test_responses_tools_and_thinking(self):
        self.env["ASKDO_API"] = "openai-responses"
        call = {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "bash", "arguments": '{"command": "echo one"}'}
        result = self.askdo("-y", "x", replies=[
            responses({"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "secret"}, call),
            responses(said("done"))])
        self.assertIn("done", result.stdout)
        body = self.server.seen[-1][0]
        self.assertEqual((self.server.paths[-1], body["store"]), ("/responses", False))
        self.assertIn("You are `askdo`", body["instructions"])
        self.assertEqual(body["tools"][0]["name"], "bash")
        user, reasoning, again, output = body["input"]
        self.assertEqual(reasoning, {"type": "reasoning", "summary": [], "encrypted_content": "secret"})
        self.assertEqual((again["call_id"], "id" in again), ("c1", False))
        self.assertEqual((output["type"], output["call_id"]), ("function_call_output", "c1"))
        self.assertIn("one", output["output"])

    def test_responses_that_stop_early_run_nothing(self):
        self.env["ASKDO_API"] = "openai-responses"
        mark = self.home / "ran"
        call = {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": json.dumps({"command": f"touch '{mark}'"})}
        for reply, expected in (
                (responses(call, end="response.incomplete", incomplete_details={"reason": "max_output_tokens"}), "max_output_tokens"),
                (responses(call, end="response.failed", error={"message": "broke"}), "broke"),
                (responses(call)[:-1], "cut off")):
            self.assertIn(expected, self.askdo("-y", "x", replies=[reply]).stdout)
        self.assertFalse(mark.exists())

    def test_a_conversation_moves_between_apis(self):
        first = bash("echo one")
        first[0]["choices"][0]["delta"]["tool_calls"][0]["id"] = "functions.bash:0"
        first[0]["choices"][0]["delta"]["reasoning_content"] = "deep"
        self.askdo("-y", "x", replies=[first, text("a1")])
        self.env["ASKDO_API"] = "anthropic"
        self.askdo("-c", "y", replies=[claude(("think", "hm", "sig"), "a2")])
        messages = self.server.seen[-1][0]["messages"]
        self.assertEqual(messages[1]["content"][0]["id"], "functions_bash_0")
        self.assertEqual(messages[2]["content"][0]["tool_use_id"], "functions_bash_0")
        self.env["ASKDO_API"] = "openai-responses"
        self.askdo("-c", "z", replies=[responses(said("a3"))])
        kinds = [i.get("type", i.get("role")) for i in self.server.seen[-1][0]["input"]]
        self.assertEqual(kinds, ["user", "function_call", "function_call_output", "assistant", "user", "assistant", "user"])
        del self.env["ASKDO_API"]
        self.askdo("-c", "w", replies=[text("a4")])
        messages = self.server.seen[-1][0]["messages"]
        self.assertEqual([m["content"] for m in messages if m["role"] == "assistant"], ["", "a1", "a2", "a3"])
        for m in messages:
            self.assertLessEqual(set(m), {"role", "content", "tool_calls", "tool_call_id"})

    # the > prompt

    def test_prompt_keeps_one_conversation(self):
        output, code = self.terminal(replies=[text("one"), text("two")], answers=[
            ("> ", "what's a * file?"), ("> ", "and (this)?"), ("> ", "")])
        self.assertEqual(code, 0, output)
        said = [m["content"] for m in self.server.seen[-1][0]["messages"][1:]]
        self.assertEqual(said, ["what's a * file?", "one", "and (this)?"])
        output, _ = self.terminal("-c", replies=[text("three")], answers=[("> ", "more"), ("> ", "")])
        self.assertIn('continuing "what\'s a * file?" (just now, 2 questions)', output)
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

    # conversations

    def test_list_picks_an_older_conversation(self):
        for i in range(12):
            self.askdo(f"question {i}", replies=[text("ok")])
        self.assertEqual(len(self.conversations()), 10)
        output, _ = self.terminal("-l", "more", replies=[text("ok")], answers=[("which one", "11"), ("which one", "3")])
        self.assertIn(' 1 "question 11" (just now)', output)
        self.assertNotIn('"question 1"', output)
        self.assertEqual(self.server.seen[-1][0]["messages"][1]["content"], "question 9")
        self.askdo("-c", "again", replies=[text("ok")])   # it is the newest one now
        self.assertEqual(self.server.seen[-1][0]["messages"][1]["content"], "question 9")
        count = len(self.server.seen)
        self.terminal("--sessions", "more", answers=[("which one", "")])
        self.assertEqual(len(self.server.seen), count)

    def test_continue_prefers_this_terminal(self):
        def asked():
            return [m["content"] for m in self.server.seen[-1][0]["messages"] if m["role"] == "user"]
        self.server.replies[:] = [text("ok")] * 9
        run = f'"{sys.executable}" "{SCRIPT}"'
        # Everything one shell runs shares a session, as in a terminal. self.askdo is a new one each time.
        shell = subprocess.Popen(["sh", "-c", f"{run} here </dev/null; echo ready; read _; {run} -c more </dev/null; echo ready; "
                                              f"read _; {run} -c again </dev/null"],
                                 env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, start_new_session=True)
        self.addCleanup(shell.stdout.close)
        def until_ready():
            return "".join(iter(shell.stdout.readline, "ready\n"))
        until_ready()
        self.askdo("elsewhere", replies=[text("ok")] * 9)
        shell.stdin.write("\n")
        shell.stdin.flush()
        self.assertNotIn("another terminal", until_ready())
        self.assertEqual(asked(), ["here", "more"])
        # A new terminal gets the newest one, which then belongs to it.
        result = self.askdo("-c", "moved", replies=[text("ok")] * 9)
        self.assertIn('"here" (just now, 2 questions) from another terminal', result.stdout)
        self.assertEqual(asked(), ["here", "more", "moved"])
        self.assertEqual(len(self.conversations()), 2)
        shell.communicate("\n", timeout=20)
        self.assertEqual(asked(), ["here", "more", "moved", "again"])

    def test_conversation_from_an_older_version(self):
        old = self.home / ".local/state/askdo/last.json"
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps([{"role": "system", "content": "s"}, {"role": "user", "content": "before"},
                                   {"role": "assistant", "content": "yes"}]))
        (old.parent / "conversations").mkdir()
        (old.parent / "conversations/1.json").write_text("{broken")
        self.assertIn('continuing "before"', self.askdo("-c", "x", replies=[text("ok")]).stdout)
        self.askdo("-r")
        self.assertFalse(old.exists())

    def test_long_conversation_is_shortened(self):
        self.askdo("-y", "x", replies=[bash("seq 1 20000")] * 12 + [text("ok")])
        self.assertTrue(all(len(r) > 11_000 for r in self.tool_results()))
        self.assertIn("older output in it was shortened", self.askdo("-c", "y", replies=[text("ok")]).stdout)
        sizes = [len(r) for r in self.tool_results()]
        self.assertLess(max(sizes[:8]), 800)
        self.assertGreater(min(sizes[8:]), 11_000)

    # why

    def test_why_runs_the_last_command_again(self):
        self.env["ASKDO_LAST"] = "\t echo broken >&2; echo [$ASKDO_LAST]; exit 7\n"
        output, _ = self.terminal("--why", replies=[text("because")], answers=[("run it again?", "y")])
        self.assertIn("because", output)
        sent = self.server.seen[-1][0]["messages"][-1]["content"]
        for part in ("$ echo broken", "\nbroken\n[]\n", "[exit code 7]"):
            self.assertIn(part, sent)

    def test_why_runs_nothing_without_a_yes(self):
        mark = self.home / "ran"
        self.env["ASKDO_LAST"] = f"touch '{mark}'"
        self.assertIn("nothing was run", self.terminal("--why", answers=[("run it again?", "n")])[0])
        self.assertIn("no terminal", self.askdo("--why").stdout)
        self.assertFalse(mark.exists())
        self.assertEqual(self.server.seen, [])

    def test_why_takes_a_command(self):
        self.askdo("--why", "echo", "given", replies=[text("ok")])
        self.assertIn("$ echo given\ngiven\n", self.server.seen[-1][0]["messages"][-1]["content"])
        self.env["ASKDO_LAST"] = "askdo hello"
        self.terminal("--why", replies=[text("ok")], answers=[("Which command", "echo typed")])
        self.assertIn("$ echo typed\ntyped\n", self.server.seen[-1][0]["messages"][-1]["content"])

    @unittest.skipUnless(shutil.which("zsh"), "needs zsh")
    def test_why_through_the_real_alias(self):
        tools = self.home / "bin"
        tools.mkdir()
        (tools / "askdo").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{SCRIPT}" "$@"\n')
        (tools / "askdo").chmod(0o755)
        self.env["SHELL"] = "/bin/zsh"
        self.askdo("--alias")
        self.server.replies[:] = [text("explained")]
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("zsh", ["zsh", "-i"], {**self.env, "PATH": f"{tools}:{self.env['PATH']}"})
        output, waiting, deadline = "", ["echo oops-$((40+2)); false\n", "askdo --why\n"], time.time() + 20
        os.write(fd, b"PS1='ready> '\n")
        while time.time() < deadline and "explained" not in output:
            if select.select([fd], [], [], 0.5)[0]:
                output += os.read(fd, 4096).decode(errors="replace")
            elif waiting:
                os.write(fd, waiting.pop(0).encode())
            elif output.endswith("command: "):
                os.write(fd, b"y\n")
        os.kill(pid, 9)
        os.close(fd)
        os.waitpid(pid, 0)
        self.assertIn("explained", output)
        self.assertIn("$ echo oops-$((40+2)); false\noops-42\n", self.server.seen[-1][0]["messages"][-1]["content"])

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
        self.assertEqual(saved.count("alias askdo='ASKDO_LAST=$(fc -ln -1) noglob askdo'"), 1)

    def test_old_alias_is_updated(self):
        rc = self.home / ".zshrc"
        self.env["SHELL"] = "/bin/zsh"
        rc.write_bytes(b"# \xff\nalias askdo='noglob askdo'\nexport A=1\n")
        self.assertIn("updated", self.askdo("--alias").stdout)
        self.assertEqual(rc.read_bytes(), b"# \xff\nalias askdo='ASKDO_LAST=$(fc -ln -1) noglob askdo'\nexport A=1\n")

    def test_setup_asks_before_adding_the_alias(self):
        self.bare_env()
        self.env["SHELL"] = "/bin/zsh"
        first = [("name or URL", self.url), ("API [", ""), ("API key", "k"), ("Model", "m1")]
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
