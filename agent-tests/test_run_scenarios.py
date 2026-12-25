# SPDX-License-Identifier: MIT

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import run_scenarios

CREATE = "POST /chat/sessions/create"
MESSAGE = "POST /chat/sessions/7/message"
END = "POST /chat/sessions/7/end"
GET = "GET /chat/sessions/7"


def turn(reply="ok", tool_calls=(), **extra):
    return 200, {"session_id": 7, "reply": reply, "tool_calls": list(tool_calls), "should_end": False, **extra}


def greeting(tools=("book_appointment", "transfer_call"), missing=()):
    briefing = {"tools": [{"name": name} for name in tools], "missing_variables": list(missing)}
    return 201, turn("Hello", briefing=briefing)[1]


def call(name, args):
    return {"function_name": name, "args": args, "success": True}


def scenario(**overrides):
    base = {
        "name": "booking",
        "turns": [{"message": "Book me at 10."}],
        "expect": {"tools_called": [{"name": "book_appointment", "args": {"time": "10:00"}}]},
    }
    return {**base, **overrides}


class FakeApi(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        key = f"{self.command} {self.path}"
        self.server.requests.append((key, body))
        queue = self.server.responses.get(key)
        status, payload = queue.pop(0) if queue else (500, {"error": "unscripted"})
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = answer


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        self.server.requests = []
        self.server.responses = {END: [(200, {"status": "ended", "ended_by": "client"})] * 5}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        environment = {
            "OMNIDIM_API_BASE_URL": f"http://127.0.0.1:{self.server.server_port}",
            "OMNIDIM_API_KEY": "test-key",
            "OMNIDIM_AGENT_ID": "1",
        }
        for patcher in (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(run_scenarios, "RETRY_DELAY_SECONDS", 0),
            mock.patch.object(run_scenarios, "POLL_SECONDS", 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def script(self, key, *responses):
        self.server.responses[key] = list(responses)

    def run_cli(self, *scenarios, live=True, extra=()):
        for index, item in enumerate(scenarios):
            (self.folder / f"{index}.json").write_text(json.dumps(item))
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = run_scenarios.main([str(self.folder), *(["--live"] if live else []), *extra])
        return code, output.getvalue()

    def sent(self, key):
        return [body for name, body in self.server.requests if name == key]


class VerdictTests(RunnerTestCase):
    def test_passes_when_the_tool_got_the_expected_arguments_as_json_text(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", '{"time": "10:00", "date": "x"}')]))
        code, output = self.run_cli(scenario())
        self.assertEqual(code, 0, output)
        self.assertEqual(self.sent(CREATE)[0]["mode"], "test")
        self.assertEqual(len(self.sent(END)), 1)

    def test_accepts_arguments_sent_as_an_object(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", {"time": "10:00"})]))
        self.assertEqual(self.run_cli(scenario())[0], 0)

    def test_fails_on_a_wrong_argument(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", '{"time": "11:00"}')]))
        code, output = self.run_cli(scenario())
        self.assertEqual(code, 1, output)
        self.assertIn("11:00", output)
        self.assertEqual(len(self.sent(END)), 1)

    def test_fails_on_a_forbidden_tool_and_a_forbidden_phrase(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn("You are booked.", [call("transfer_call", "{}")]))
        code, output = self.run_cli(scenario(expect={
            "tools_not_called": ["transfer_call"], "reply_not_contains": ["you are booked"]}))
        self.assertEqual(code, 1)
        self.assertIn("transfer_call was called", output)
        self.assertIn("must not contain", output)

    def test_a_turn_expectation_sees_only_its_own_turn(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", "{}")]), turn())
        wants = {"tools_called": [{"name": "book_appointment"}]}
        code, output = self.run_cli(scenario(
            turns=[{"message": "a"}, {"message": "b", "expect": wants}], expect={}))
        self.assertEqual(code, 1)
        self.assertIn("turn 2", output)

    def test_extracted_variables_wait_for_analysis(self):
        record = {"call_log_data": [{"extracted_variables": {"name": "Ada"}}]}
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        self.script(GET, (200, {"analysis_status": "pending"}), (200, {"analysis_status": "done", "call_log": record}))
        code, output = self.run_cli(scenario(expect={"extracted_variables": {"name": "ada"}}))
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.sent(GET)), 2)

    def test_analysis_that_never_finishes_fails_within_the_limit(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        self.script(GET, *[(200, {"analysis_status": "pending"})] * 1000)
        code, output = self.run_cli(scenario(expect={"extracted_variables": {"name": "Ada"}}),
                                    extra=["--analysis-timeout", "0.05"])
        self.assertEqual(code, 1)
        self.assertIn("analysis", output)


class AgentEndedTests(RunnerTestCase):
    ENDED = {"should_end": True, "status": "ended", "ended_by": "transfer", "transferred_to": "+15550100000"}

    def test_passes_on_the_expected_transfer_and_does_not_end_again(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(**self.ENDED))
        code, output = self.run_cli(scenario(expect={"ended_by": "transfer", "transferred_to": "+15550100000"}))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.sent(END), [])

    def test_turns_left_after_the_agent_ended_are_a_failure(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(**self.ENDED))
        code, output = self.run_cli(scenario(
            turns=[{"message": "a"}, {"message": "b"}], expect={"ended_by": "transfer"}))
        self.assertEqual(code, 1)
        self.assertIn("1 turn(s) not sent", output)
        self.assertEqual(len(self.sent(MESSAGE)), 1)
        self.assertEqual(self.sent(END), [])

    def test_a_chat_still_open_has_no_ended_by(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        code, output = self.run_cli(scenario(expect={"ended_by": "transfer"}))
        self.assertEqual(code, 1)
        self.assertIn("ended_by", output)


class ApiErrorTests(RunnerTestCase):
    def test_low_balance_stops_the_run_and_ends_the_open_chat(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, (402, {"error": "insufficient_balance", "error_description": "Please top up."}))
        code, output = self.run_cli(scenario(), scenario(name="second"))
        self.assertEqual(code, 2, output)
        self.assertIn("insufficient_balance", output)
        self.assertEqual(len(self.sent(CREATE)), 1)
        self.assertEqual(len(self.sent(END)), 1)

    def test_unknown_agent_stops_the_run(self):
        self.script(CREATE, (404, {"error": "agent_not_found"}))
        code, output = self.run_cli(scenario(), scenario(name="second"))
        self.assertEqual(code, 2)
        self.assertIn("agent_not_found", output)
        self.assertEqual(len(self.sent(CREATE)), 1)

    def test_a_502_is_retried_with_the_same_message(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, (502, {"error": "agent_unavailable"}),
                    turn(tool_calls=[call("book_appointment", '{"time": "10:00"}')]))
        code, output = self.run_cli(scenario())
        self.assertEqual(code, 0, output)
        self.assertEqual(self.sent(MESSAGE), [{"message": "Book me at 10."}] * 2)

    def test_502_retries_are_bounded_and_the_chat_is_still_ended(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, *[(502, {"error": "agent_unavailable"})] * 10)
        code, output = self.run_cli(scenario())
        self.assertEqual(code, 1, output)
        self.assertEqual(len(self.sent(MESSAGE)), 3)
        self.assertEqual(len(self.sent(END)), 1)

    def test_a_crash_while_checking_still_ends_the_chat(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        with mock.patch.object(run_scenarios, "check", side_effect=KeyError("boom")):
            with self.assertRaises(KeyError):
                self.run_cli(scenario())
        self.assertEqual(len(self.sent(END)), 1)


class BriefingTests(RunnerTestCase):
    def test_an_unknown_tool_name_fails_before_any_message(self):
        self.script(CREATE, greeting())
        code, output = self.run_cli(scenario(expect={"tools_not_called": ["book_apointment"]}))
        self.assertEqual(code, 1)
        self.assertIn("book_apointment", output)
        self.assertEqual(self.sent(MESSAGE), [])
        self.assertEqual(len(self.sent(END)), 1)

    def test_an_unknown_name_in_a_turn_script_is_caught(self):
        self.script(CREATE, greeting())
        code, output = self.run_cli(scenario(
            turns=[{"message": "a", "tool_results": {"calendr": {"status": "ok"}}}]))
        self.assertEqual(code, 1)
        self.assertIn("calendr", output)
        self.assertEqual(self.sent(MESSAGE), [])

    def test_reports_missing_variables(self):
        self.script(CREATE, greeting(missing=["plan"]))
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", '{"time": "10:00"}')]))
        self.assertIn("missing_variables: plan", self.run_cli(scenario())[1])


class DryRunTests(RunnerTestCase):
    def test_prints_the_plan_and_the_reply_ceiling_without_sending(self):
        code, output = self.run_cli(scenario(turns=[{"message": "a"}, {"message": "b"}]), live=False)
        self.assertEqual(code, 0, output)
        self.assertIn("at most 3 billed agent replies", output)
        self.assertIn("/chat/sessions/create", output)
        self.assertEqual(self.server.requests, [])

    def test_rejects_a_misspelled_expectation(self):
        code, output = self.run_cli(scenario(expect={"tool_called": []}), live=False)
        self.assertEqual(code, 2)
        self.assertIn("tool_called", output)

    def test_rejects_a_scenario_that_cannot_fail(self):
        code, output = self.run_cli(scenario(expect={}), live=False)
        self.assertEqual(code, 2)
        self.assertIn("expects nothing", output)

    def test_the_sample_scenarios_are_valid(self):
        with redirect_stdout(io.StringIO()):
            code = run_scenarios.main([str(Path(__file__).parent / "scenarios")])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
