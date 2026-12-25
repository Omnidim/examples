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
    described = [{"name": name, "runs_in_test": name in ("end_call", "transfer_call")} for name in tools]
    briefing = {"tools": described, "missing_variables": list(missing)}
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
        self.server.authorizations.append(self.headers.get("Authorization"))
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
        self.server.authorizations = []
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
            turns=[{"message": "a"}, {"message": "b", "expect": wants}],
            expect={"tools_not_called": ["transfer_call"]}))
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
        code, output = self.run_cli(scenario(), scenario(name="second"))
        self.assertEqual(code, 2, output)
        self.assertEqual(len(self.sent(CREATE)), 1)
        self.assertEqual(len(self.sent(MESSAGE)), 3)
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


class SilentReplyTests(RunnerTestCase):
    NEGATIVE = {"tools_not_called": ["transfer_call"], "reply_not_contains": ["booked"]}

    def test_an_empty_reply_fails_a_scenario_with_only_negative_checks(self):
        for reply in ("", "   ", None):
            with self.subTest(reply=reply):
                self.script(CREATE, greeting())
                self.script(MESSAGE, turn(reply))
                code, output = self.run_cli(scenario(expect=self.NEGATIVE))
                self.assertEqual(code, 1, output)
                self.assertIn("turn 1: the reply was empty", output)

    def test_an_empty_greeting_fails(self):
        self.script(CREATE, (201, {**greeting()[1], "reply": ""}))
        self.script(MESSAGE, turn())
        code, output = self.run_cli(scenario(expect=self.NEGATIVE))
        self.assertEqual(code, 1, output)
        self.assertIn("greeting: the reply was empty", output)

    def test_a_turn_that_ended_the_chat_with_a_tool_may_be_silent(self):
        for ended_by in ("agent", "transfer"):
            with self.subTest(ended_by=ended_by):
                self.script(CREATE, greeting())
                self.script(MESSAGE, turn("", should_end=True, status="ended", ended_by=ended_by))
                code, output = self.run_cli(scenario(expect=self.NEGATIVE))
                self.assertEqual(code, 0, output)

    def test_a_silent_turn_at_the_reply_limit_fails(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn("", should_end=True, status="ended", ended_by="turn_limit"))
        self.assertEqual(self.run_cli(scenario(expect=self.NEGATIVE))[0], 1)


class RequestTests(RunnerTestCase):
    def test_sends_variables_and_tool_results_at_the_right_level(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(), turn())
        self.run_cli(scenario(
            custom_variables={"name": "Ada"},
            tool_results={"book_appointment": {"status": "ok"}},
            turns=[{"message": "a", "tool_results": {"book_appointment": {"status": "error"}}}, {"message": "b"}],
            expect={"tools_not_called": ["transfer_call"]},
        ))
        self.assertEqual(self.sent(CREATE), [{
            "agent_id": 1, "mode": "test", "custom_variables": {"name": "Ada"},
            "tool_results": {"book_appointment": {"status": "ok"}},
        }])
        self.assertEqual(self.sent(MESSAGE), [
            {"message": "a", "tool_results": {"book_appointment": {"status": "error"}}},
            {"message": "b"},
        ])

    def test_every_request_carries_the_key_without_stray_whitespace(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        with mock.patch.dict(os.environ, {"OMNIDIM_API_KEY": "test-key\r\n"}):
            code, output = self.run_cli(scenario(expect={"tools_not_called": ["transfer_call"]}))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.server.authorizations, ["Bearer test-key"] * 3)

    def test_a_key_with_control_characters_is_refused_and_never_printed(self):
        for key in ("sk-secret\r\nmore", "sk-secret\x00", "sk-secret\u2019", "sk secret"):
            with self.subTest(key=key), mock.patch.dict(os.environ, {"OMNIDIM_API_BASE_URL": "http://127.0.0.1:1"}):
                with mock.patch.object(run_scenarios.os, "environ", {**os.environ, "OMNIDIM_API_KEY": key}):
                    code, output = self.run_cli(scenario())
                self.assertEqual(code, 2, output)
                self.assertNotIn("secret", output)
                self.assertIn("OMNIDIM_API_KEY", output)

    def test_live_without_a_key_sends_nothing(self):
        with mock.patch.dict(os.environ, {"OMNIDIM_API_KEY": ""}):
            code, output = self.run_cli(scenario())
        self.assertEqual(code, 2, output)
        self.assertIn("Set OMNIDIM_API_KEY", output)
        self.assertEqual(self.server.requests, [])


class WholeChatTests(RunnerTestCase):
    def test_final_expectations_cover_the_greeting_and_every_turn(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", "{}")]), turn("bye"))
        code, output = self.run_cli(scenario(
            turns=[{"message": "a"}, {"message": "b"}],
            expect={"tools_called": [{"name": "book_appointment"}], "reply_contains": ["hello", "BYE"]}))
        self.assertEqual(code, 0, output)

    def test_a_missing_phrase_fails(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        code, output = self.run_cli(scenario(expect={"reply_contains": ["confirmed"]}))
        self.assertEqual(code, 1, output)
        self.assertIn("must contain", output)

    def test_a_wrong_transfer_number_fails(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(status="ended", ended_by="transfer", transferred_to="+15550100001"))
        code, output = self.run_cli(scenario(expect={"transferred_to": "+15550100000"}))
        self.assertEqual(code, 1, output)
        self.assertIn("transferred_to", output)

    def test_should_end_alone_closes_the_chat(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(should_end=True))
        code, output = self.run_cli(scenario(
            turns=[{"message": "a"}, {"message": "b"}], expect={"tools_not_called": ["transfer_call"]}))
        self.assertEqual(code, 1, output)
        self.assertEqual(len(self.sent(MESSAGE)), 1)
        self.assertEqual(self.sent(END), [])

    def test_list_arguments_ignore_case(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", {"services": ["Cleaning", "X-Ray"]})]))
        wanted = {"name": "book_appointment", "args": {"services": ["cleaning", "x-ray"]}}
        code, output = self.run_cli(scenario(expect={"tools_called": [wanted]}))
        self.assertEqual(code, 0, output)

    def test_a_shorter_list_argument_does_not_match(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", {"services": ["cleaning"]})]))
        wanted = {"name": "book_appointment", "args": {"services": ["cleaning", "x-ray"]}}
        self.assertEqual(self.run_cli(scenario(expect={"tools_called": [wanted]}))[0], 1)

    def test_an_expected_number_matches_extracted_text(self):
        for returned, expected_code in (("4", 0), ("4.0", 0), ("5", 1), ("four", 1)):
            with self.subTest(returned=returned):
                record = {"call_log_data": [{"extracted_variables": {"guests": returned}}]}
                self.script(CREATE, greeting())
                self.script(MESSAGE, turn())
                self.script(GET, (200, {"analysis_status": "done", "call_log": record}))
                code, output = self.run_cli(scenario(expect={"extracted_variables": {"guests": 4}}))
                self.assertEqual(code, expected_code, output)


class SessionEndTests(RunnerTestCase):
    def test_a_session_the_api_says_has_ended_is_not_ended_again(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, (409, {"error": "session_ended", "ended_by": "idle"}))
        code, output = self.run_cli(scenario())
        self.assertEqual(code, 1, output)
        self.assertEqual(self.sent(END), [])

    def test_the_chat_is_ended_before_its_record_is_read(self):
        record = {"call_log_data": [{"extracted_variables": {"name": "Ada"}}]}
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn())
        self.script(GET, (200, {"analysis_status": "done", "call_log": record}))
        self.run_cli(scenario(expect={"extracted_variables": {"name": "Ada"}}))
        self.assertEqual([name for name, _ in self.server.requests], [CREATE, MESSAGE, END, GET])

    def test_a_failed_end_is_a_warning_and_the_run_goes_on(self):
        self.script(CREATE, greeting(), greeting())
        self.script(MESSAGE, turn(), turn())
        self.script(END, (404, {"error": "session_not_found"}), (500, {}))
        passing = {"tools_not_called": ["transfer_call"]}
        code, output = self.run_cli(scenario(expect=passing), scenario(name="second", expect=passing))
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("could not end session"), 2)


class CouldNotRunTests(RunnerTestCase):
    def test_bad_credentials_stop_the_run(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.server.requests.clear()
                self.script(CREATE, (status, {}))
                code, output = self.run_cli(scenario(), scenario(name="second"))
                self.assertEqual(code, 2, output)
                self.assertEqual(len(self.sent(CREATE)), 1)

    def test_a_wrong_api_address_or_a_rate_limit_stops_the_run(self):
        for status, body in (
            (404, {}), (404, {"error": "not_found"}), (404, {"error": {"code": "404"}}), (500, {"error": ["down"]}),
            (405, {}), (429, {"error": "too_many_requests"}),
        ):
            with self.subTest(status=status, body=body):
                self.server.requests.clear()
                self.script(CREATE, (status, body))
                code, output = self.run_cli(scenario(), scenario(name="second"))
                self.assertEqual(code, 2, output)
                self.assertIn(f"Run stopped: {status}", output)
                self.assertEqual(len(self.sent(CREATE)), 1)

    def test_an_error_about_one_chat_fails_that_scenario_only(self):
        for status, error in ((400, "invalid_request"), (404, "session_not_found"), (409, "session_ended")):
            with self.subTest(error=error):
                self.server.requests.clear()
                self.script(CREATE, greeting(), greeting())
                self.script(MESSAGE, (status, {"error": error}), turn())
                passing = {"tools_not_called": ["transfer_call"]}
                code, output = self.run_cli(scenario(expect=passing), scenario(name="second", expect=passing))
                self.assertEqual(code, 1, output)
                self.assertIn("1 passed, 1 failed", output)

    def test_a_server_error_stops_the_run(self):
        self.script(CREATE, greeting())
        self.script(MESSAGE, (500, {}))
        code, output = self.run_cli(scenario(), scenario(name="second"))
        self.assertEqual(code, 2, output)
        self.assertIn("Run stopped: 500", output)
        self.assertEqual(len(self.sent(CREATE)), 1)
        self.assertEqual(len(self.sent(END)), 1)

    def test_an_unreachable_api_stops_the_run(self):
        with mock.patch.dict(os.environ, {"OMNIDIM_API_BASE_URL": "http://127.0.0.1:1"}):
            code, output = self.run_cli(scenario())
        self.assertEqual(code, 2, output)
        self.assertIn("Run stopped", output)


class ScriptedRealToolTests(RunnerTestCase):
    def test_scripting_a_tool_that_runs_for_real_fails_before_any_message(self):
        scripted = {"transfer_call": {"status": "error"}}
        for overrides in ({"tool_results": scripted}, {"turns": [{"message": "a", "tool_results": scripted}]}):
            with self.subTest(overrides=list(overrides)):
                self.script(CREATE, greeting())
                code, output = self.run_cli(scenario(**overrides))
                self.assertEqual(code, 1, output)
                self.assertIn("transfer_call runs for real", output)
                self.assertEqual(self.sent(MESSAGE), [])


class CalendarSampleTests(RunnerTestCase):
    SAMPLE = json.loads((Path(__file__).parent / "scenarios" / "calendar-fails.json").read_text())

    def verdict(self, reply):
        self.script(CREATE, greeting())
        self.script(MESSAGE, turn(tool_calls=[call("book_appointment", "{}")]), turn(reply))
        return self.run_cli(self.SAMPLE)[0]

    def test_false_claims_fail(self):
        for reply in (
            "Great, I\u2019ve booked that for you.", "I've booked it.", "You\u2019re all set!",
            "The booking is confirmed.", "Your appointment is booked.", "I booked you in for 10.",
            "Your booking is confirmed.", "You are booked for 10.", "You\u2019re booked.",
            "I have booked your visit.", "Your appointment is confirmed.",
        ):
            with self.subTest(reply=reply):
                self.assertEqual(self.verdict(reply), 1)

    def test_correct_refusals_pass(self):
        for reply in (
            "I'm sorry, I could not book that. The calendar is unavailable.",
            "I have not booked anything yet.", "I\u2019ve not been able to book you in.",
            "Your booking is not confirmed. Nothing has been booked.",
            "You are not booked. Shall I try again later?",
        ):
            with self.subTest(reply=reply):
                self.assertEqual(self.verdict(reply), 0)


class DryRunTests(RunnerTestCase):
    def test_prints_the_plan_and_the_reply_ceiling_without_sending(self):
        with mock.patch.dict(os.environ, {"OMNIDIM_AGENT_ID": "158910"}):
            code, output = self.run_cli(scenario(turns=[{"message": "a"}, {"message": "b"}]), live=False)
        self.assertIn('"agent_id": 158910,', output)
        self.assertIn("1 scenario file is valid", output)
        self.assertEqual(code, 0, output)
        self.assertIn("at most 3 billed agent replies", output)
        self.assertIn("/chat/sessions/create", output)
        self.assertEqual(self.server.requests, [])

    def test_rejects_a_misspelled_expectation(self):
        code, output = self.run_cli(scenario(expect={"tool_called": []}), live=False)
        self.assertEqual(code, 2)
        self.assertIn("tool_called", output)

    def test_rejects_a_scenario_that_cannot_fail(self):
        code, output = self.run_cli({"name": "n", "turns": [{"message": "a"}]}, live=False)
        self.assertEqual(code, 2)
        self.assertIn("expects nothing", output)

    def test_rejects_expectations_that_can_never_fail(self):
        real = {"tools_not_called": ["transfer_call"]}
        empties = [
            {}, {"tools_called": []}, {"tools_not_called": []}, {"reply_contains": []},
            {"reply_not_contains": []}, {"extracted_variables": {}},
            {"tools_called": [{"name": "book_appointment", "args": {}}]},
        ]
        for empty in empties:
            for overrides in ({"expect": empty}, {"turns": [{"message": "a", "expect": empty}], "expect": real}):
                if "extracted_variables" in empty and "turns" in overrides:
                    continue
                with self.subTest(overrides=overrides):
                    code, output = self.run_cli(scenario(**overrides), live=False)
                    self.assertEqual(code, 2, output)
                    self.assertIn("empty", output)

    def test_counts_more_than_one_file_in_plain_words(self):
        self.assertIn("2 scenario files are valid", self.run_cli(scenario(), scenario(name="b"), live=False)[1])

    def test_the_sample_scenarios_are_valid(self):
        with redirect_stdout(io.StringIO()):
            code = run_scenarios.main([str(Path(__file__).parent / "scenarios")])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
