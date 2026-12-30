# SPDX-License-Identifier: MIT

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server

RULES = {
    "phone_number_id": 111,
    "rules": {
        "no-answer": {
            "template_id": 1001,
            "params": {"1": {"from": "metadata.name", "default": "there"}, "2": {"text": "Example Dental"}},
        },
        "busy": {"template_id": 1002, "params": {"1": {"from": "extra_data.name"}}},
    },
}
OUTBOUND = {
    "call_id": 7,
    "call_direction": "outbound",
    "call_status": "no-answer",
    "from_number": "+15550000001",
    "to_number": "+15550000002",
    "phone_number": "+15550000001",
    "metadata": {"name": "Demo"},
}
SECRET = "test-secret"


class FakeApi:
    def __init__(self, status=201, body=None, error=None):
        self.status, self.body, self.error = status, body or {"id": 1, "status": "pending"}, error
        self.calls = []

    def __call__(self, method, path, body=None, headers=None):
        self.calls.append((method, path, body, headers))
        if self.error:
            raise self.error
        return self.status, self.body, {"Retry-After": "1800"} if self.status == 429 else {}


def quietly(function, *args):
    with contextlib.redirect_stdout(io.StringIO()) as output:
        result = function(*args)
    return result, output.getvalue()


class PlanTests(unittest.TestCase):
    def test_outbound_call_messages_the_number_we_dialed(self):
        self.assertEqual(server.plan(OUTBOUND, RULES)["body"]["to"], "+15550000002")

    def test_inbound_call_messages_the_caller(self):
        event = {**OUTBOUND, "call_direction": "inbound"}
        self.assertEqual(server.plan(event, RULES)["body"]["to"], "+15550000001")

    def test_unknown_direction_or_local_format_number_sends_nothing(self):
        for change in ({"call_direction": False}, {"to_number": "5550000002"}, {"to_number": False}):
            with self.subTest(change=change):
                self.assertIn("skip", server.plan({**OUTBOUND, **change}, RULES))

    def test_builds_the_template_send_keyed_on_the_call_id(self):
        self.assertEqual(
            server.plan(OUTBOUND, RULES),
            {
                "call_id": 7,
                "key": "missed-call-follow-up-7",
                "body": {
                    "phone_number_id": 111,
                    "to": "+15550000002",
                    "type": "template",
                    "template": {"id": 1001, "params": {"1": "Demo", "2": "Example Dental"}},
                },
            },
        )

    def test_default_fills_a_value_the_payload_leaves_empty(self):
        for metadata in (None, {}, {"name": ""}, {"name": False}):
            with self.subTest(metadata=metadata):
                body = server.plan({**OUTBOUND, "metadata": metadata}, RULES)["body"]
                self.assertEqual(body["template"]["params"]["1"], "there")

    def test_value_without_default_that_is_missing_sends_nothing(self):
        planned = server.plan({**OUTBOUND, "call_status": "busy"}, RULES)
        self.assertNotIn("body", planned)
        self.assertIn("extra_data.name", planned["skip"])

    def test_status_without_a_rule_sends_nothing(self):
        for status in ("completed", None):
            with self.subTest(status=status):
                self.assertNotIn("body", server.plan({**OUTBOUND, "call_status": status}, RULES))

    def test_campaign_call_that_will_be_retried_sends_nothing(self):
        planned = server.plan({**OUTBOUND, "retry": {"will_retry": True}}, RULES)
        self.assertNotIn("body", planned)
        self.assertIn("another call follows", planned["skip"])

    def test_campaign_call_without_a_certain_retry_still_sends(self):
        for retry in ({"will_retry": "pending"}, {"will_retry": False}, {}, None):
            with self.subTest(retry=retry):
                self.assertIn("body", server.plan({**OUTBOUND, "retry": retry}, RULES))

    def test_transfer_result_message_sends_nothing(self):
        self.assertNotIn("body", server.plan({**OUTBOUND, "event": "call.transfer_result"}, RULES))


class DeliverTests(unittest.TestCase):
    send = {"call_id": 7, "key": "missed-call-follow-up-7", "body": {"to": "+15550000002"}}

    def answer(self, api):
        return quietly(server.deliver, self.send, api)

    def test_posts_with_the_idempotency_key(self):
        api = FakeApi()
        (status, payload), _ = self.answer(api)
        self.assertEqual((status, payload["sent"]), (200, True))
        self.assertEqual(
            api.calls,
            [("POST", "/whatsapp/messages", self.send["body"], {"Idempotency-Key": "missed-call-follow-up-7"})],
        )

    def test_temporary_failure_asks_for_a_webhook_retry(self):
        for api in [FakeApi(status, {"code": "x"}) for status in (408, 425, 429, 500, 502, 503, 504)] + [FakeApi(error=OSError("down"))]:
            with self.subTest(status=api.status, error=api.error):
                (status, payload), _ = self.answer(api)
                self.assertEqual((status, payload["sent"]), (503, False))

    def test_truncated_answer_is_logged_and_retried(self):
        (status, payload), log = self.answer(FakeApi(error=IncompleteRead(b"{")))
        self.assertEqual((status, payload["sent"]), (503, False))
        self.assertEqual(json.loads(log)["event"], "send_will_retry")

    def test_held_send_logs_how_long_to_wait(self):
        _, log = self.answer(FakeApi(429, {"code": "ramp"}))
        self.assertEqual(json.loads(log)["retryAfter"], "1800")

    def test_refusal_logs_what_to_do(self):
        _, log = self.answer(FakeApi(409, {"code": "opted_out"}))
        self.assertIn("Do not message them again", json.loads(log)["hint"])

    def test_permanent_refusal_is_logged_and_not_retried(self):
        for status, code in ((400, "missing_fields"), (402, "insufficient_balance"), (404, "template_not_found"),
                             (409, "opted_out"), (409, "repeat_template"), (409, "idempotency_key_reused")):
            with self.subTest(code=code):
                (answered, payload), log = self.answer(FakeApi(status, {"code": code}))
                self.assertEqual((answered, payload["sent"], payload["reason"]), (200, False, code))
                self.assertIn(code, log)

    def test_created_but_failed_message_is_not_reported_as_sent(self):
        body = {"id": 9, "status": "failed", "failure": {"code": "131026", "reason": "Could not be delivered"}}
        (status, payload), log = self.answer(FakeApi(201, body))
        self.assertEqual((status, payload["sent"], payload["reason"]), (200, False, "131026"))
        self.assertIn("Could not be delivered", log)


class ServerTests(unittest.TestCase):
    def post(self, path, event, live=True, api=None):
        api = api or FakeApi()
        httpd = server.make_server(RULES, SECRET, live, api)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        request = Request(f"http://127.0.0.1:{httpd.server_port}{path}", data=json.dumps(event).encode(), method="POST")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                with urlopen(request) as response:
                    status = response.status
            except HTTPError as error:
                status = error.code
                error.close()
        return status, api, output.getvalue()

    def test_wrong_secret_is_not_found_and_sends_nothing(self):
        for path in ("/webhooks/omnidimension", "/webhooks/omnidimension/wrong", f"/webhooks/omnidimension/{SECRET}x"):
            with self.subTest(path=path):
                status, api, _ = self.post(path, OUTBOUND)
                self.assertEqual((status, api.calls), (404, []))

    def test_dry_run_logs_the_request_and_sends_nothing(self):
        status, api, log = self.post(f"/webhooks/omnidimension/{SECRET}", OUTBOUND, live=False)
        self.assertEqual((status, api.calls), (200, []))
        logged = json.loads(log)
        self.assertEqual(logged["headers"]["Idempotency-Key"], "missed-call-follow-up-7")
        self.assertEqual(logged["body"]["to"], "+15550000002")

    def test_live_passes_a_temporary_failure_on_as_503(self):
        status, api, _ = self.post(f"/webhooks/omnidimension/{SECRET}", OUTBOUND, api=FakeApi(503, {}))
        self.assertEqual((status, len(api.calls)), (503, 1))

    def test_payload_without_a_call_id_is_rejected(self):
        for event in ([], {"call_status": "no-answer"}, {**OUTBOUND, "call_id": True}):
            with self.subTest(event=event):
                status, api, _ = self.post(f"/webhooks/omnidimension/{SECRET}", event)
                self.assertEqual((status, api.calls), (400, []))


class LoopbackTests(unittest.TestCase):
    def test_listens_on_loopback_only(self):
        httpd = server.make_server(RULES, SECRET, False, FakeApi())
        self.addCleanup(httpd.server_close)
        self.assertEqual(httpd.server_address[0], "127.0.0.1")


class MainTests(unittest.TestCase):
    def run_main(self, arguments, environment):
        api = FakeApi()

        def serve_one_fixture(httpd):
            def post():
                url = f"http://127.0.0.1:{httpd.server_port}/webhooks/omnidimension/{environment['WEBHOOK_SECRET']}"
                with urlopen(Request(url, data=json.dumps(OUTBOUND).encode(), method="POST")) as response:
                    response.read()

            client = threading.Thread(target=post)
            client.start()
            httpd.handle_request()
            client.join()
            httpd.server_close()

        with (
            mock.patch.dict(os.environ, {"PORT": "0", "OMNIDIM_API_KEY": "test-key", **environment}, clear=True),
            mock.patch.object(sys, "argv", ["server.py", *arguments]),
            mock.patch.object(server, "api_request", api),
            mock.patch.object(ThreadingHTTPServer, "serve_forever", serve_one_fixture),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            server.main()
        return api

    def test_without_live_nothing_is_sent(self):
        self.assertEqual(self.run_main([], {"WEBHOOK_SECRET": SECRET}).calls, [])

    def test_live_sends(self):
        self.assertEqual(len(self.run_main(["--live"], {"WEBHOOK_SECRET": SECRET}).calls), 1)

    def test_missing_or_example_secret_stops_the_start(self):
        for environment in ({}, {"WEBHOOK_SECRET": ""}, {"WEBHOOK_SECRET": "replace-with-a-long-random-string"}):
            with self.subTest(environment=environment):
                self.assert_start_refused(environment)

    def assert_start_refused(self, environment):
        with (
            mock.patch.object(ThreadingHTTPServer, "serve_forever") as serve,
            mock.patch.dict(os.environ, {"PORT": "0", **environment}, clear=True),
            mock.patch.object(sys, "argv", ["server.py"]),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            server.main()
        serve.assert_not_called()


class LoadRulesTests(unittest.TestCase):
    statuses = ("completed", "no-answer", "busy", "failed", "voicemail_detected", "canceled")

    def load(self, *statuses):
        rules = {"phone_number_id": 111, "rules": {status: {"template_id": 1} for status in statuses}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.json"
            path.write_text(json.dumps(rules))
            return server.load_rules(path)

    def test_accepts_every_documented_call_status(self):
        self.assertEqual(tuple(self.load(*self.statuses)["rules"]), self.statuses)

    def test_rejects_a_status_that_never_arrives_and_names_the_valid_ones(self):
        for wrong in ("no_answer", "voicemail"):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ValueError) as caught:
                    self.load(wrong)
                for status in (wrong, *self.statuses):
                    self.assertIn(status, str(caught.exception))


class ApiRequestTests(unittest.TestCase):
    def test_sends_the_key_and_returns_error_bodies(self):
        seen = {}

        class Api(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.update(path=self.path, auth=self.headers["Authorization"], key=self.headers["Idempotency-Key"])
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                reply = json.dumps({"code": "opted_out"}).encode()
                self.send_response(409)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *_args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        environment = {"OMNIDIM_API_BASE_URL": f"http://127.0.0.1:{httpd.server_port}/api/v1", "OMNIDIM_API_KEY": "test-key"}
        with mock.patch.dict(os.environ, environment):
            status, body, _ = server.api_request("POST", "/whatsapp/messages", {"to": "x"}, {"Idempotency-Key": "k"})
        self.assertEqual((status, body), (409, {"code": "opted_out"}))
        self.assertEqual(seen, {"path": "/api/v1/whatsapp/messages", "auth": "Bearer test-key", "key": "k", "body": {"to": "x"}})


if __name__ == "__main__":
    unittest.main()
