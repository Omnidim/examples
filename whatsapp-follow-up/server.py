# SPDX-License-Identifier: MIT

import argparse
import hmac
import json
import os
import re
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "https://omnidim.io/api/v1"
INTERNATIONAL_NUMBER = re.compile(r"\+\d{8,15}")
TEMPORARY_STATUSES = {408, 425, 429}
CALL_STATUSES = ("completed", "no-answer", "busy", "failed", "voicemail_detected", "canceled")
EXAMPLE_SECRET = "replace-with-a-long-random-string"
HINTS = {
    "opted_out": "The customer opted out. Do not message them again.",
    "repeat_template": "This person already got this template in the last 24 hours.",
    "person_cap": "This person reached the weekly message limit.",
    "not_on_whatsapp": "This number is not on WhatsApp.",
    "template_not_found": "No approved template with that id on this number. Run check.py.",
    "missing_fields": "The rule does not fill every template field. Run check.py.",
    "template_header_missing": "Upload the template's header file in the dashboard.",
    "number_not_found": "Wrong phone_number_id. Run check.py.",
    "not_supported": "This number cannot send templates.",
    "idempotency_key_reused": "This call was already handled with a different request. Nothing was sent now.",
    "insufficient_balance": "Top up the wallet balance.",
}


def load_rules(path: Path) -> dict:
    rules = json.loads(path.read_text())
    if not isinstance(rules.get("phone_number_id"), int):
        raise ValueError("phone_number_id must be a number")
    for status, rule in rules["rules"].items():
        if status not in CALL_STATUSES:
            raise ValueError(f"rules.{status} is not a call_status. Use one of: {', '.join(CALL_STATUSES)}")
        if not isinstance(rule.get("template_id"), int):
            raise ValueError(f"rules.{status}.template_id must be a number")
        for key, spec in rule.get("params", {}).items():
            if not isinstance(spec, dict) or not (spec.get("text") or spec.get("from")):
                raise ValueError(f"rules.{status}.params.{key} needs \"from\" or \"text\"")
    return rules


def recipient(event: dict) -> str | None:
    field = {"outbound": "to_number", "inbound": "from_number"}.get(str(event.get("call_direction")))
    number = event.get(field) if field else None
    return number if isinstance(number, str) and INTERNATIONAL_NUMBER.fullmatch(number) else None


def payload_value(event: dict, path: str) -> str | None:
    value: object = event
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return str(value).strip() or None


def plan(event: dict, rules: dict) -> dict:
    if event.get("event") == "call.transfer_result":
        return {"skip": "transfer result, not a new call"}
    status = event.get("call_status")
    rule = rules["rules"].get(status) if isinstance(status, str) else None
    if not rule:
        return {"skip": f"no rule for call_status {status}"}
    retry = event.get("retry")
    if isinstance(retry, dict) and retry.get("will_retry") is True:
        return {"skip": "the campaign will retry this contact, so another call follows"}
    to = recipient(event)
    if not to:
        return {"skip": "no customer number in international format for this call_direction"}
    params = {}
    for key, spec in rule.get("params", {}).items():
        value = spec.get("text") or payload_value(event, spec["from"]) or spec.get("default")
        if not value:
            return {"skip": f"template field {key} is empty: payload has no {spec['from']} and the rule has no default"}
        params[key] = value
    return {
        "call_id": event["call_id"],
        "key": f"missed-call-follow-up-{event['call_id']}",
        "body": {
            "phone_number_id": rules["phone_number_id"],
            "to": to,
            "type": "template",
            "template": {"id": rule["template_id"], "params": params},
        },
    }


def base_url() -> str:
    return os.getenv("OMNIDIM_API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def api_request(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    request = Request(
        base_url() + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['OMNIDIM_API_KEY']}",
            "Content-Type": "application/json",
            **(headers or {}),
        },
        method=method,
    )
    try:
        response = urlopen(request, timeout=20)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {}
        return response.status, payload if isinstance(payload, dict) else {}, response.headers


def log(event: str, **fields: object) -> None:
    print(json.dumps({"event": event, **fields}), flush=True)


def deliver(send: dict, transport) -> tuple[int, dict]:
    call_id = send["call_id"]
    try:
        status, payload, headers = transport(
            "POST", "/whatsapp/messages", send["body"], {"Idempotency-Key": send["key"]}
        )
    except (OSError, HTTPException) as error:
        log("send_will_retry", callId=call_id, error=str(error))
        return 503, {"sent": False, "retry": True}
    if status in TEMPORARY_STATUSES or status >= 500:
        log("send_will_retry", callId=call_id, status=status, code=payload.get("code"),
            retryAfter=headers.get("Retry-After"))
        return 503, {"sent": False, "retry": True}
    if status == 201 and payload.get("status") != "failed":
        log("sent", callId=call_id, messageId=payload.get("id"))
        return 200, {"sent": True}
    if status == 201:
        failure = payload.get("failure") or {}
        reason = failure.get("code") or "message_failed"
        log("send_failed", callId=call_id, messageId=payload.get("id"), code=reason, reason=failure.get("reason"))
    else:
        reason = payload.get("code") or f"http_{status}"
        log("send_refused", callId=call_id, status=status, code=reason,
            reason=payload.get("error_description"), fields=payload.get("fields"), hint=HINTS.get(reason))
    return 200, {"sent": False, "reason": reason}


def make_server(rules: dict, secret: str, live: bool, transport, port: int = 0) -> ThreadingHTTPServer:
    webhook_path = f"/webhooks/omnidimension/{secret}".encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            found = self.path == "/healthz"
            self.send_json(HTTPStatus.OK if found else HTTPStatus.NOT_FOUND, {"ok": found})

        def do_POST(self) -> None:  # noqa: N802
            if not hmac.compare_digest(self.path.encode(), webhook_path):
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            try:
                event = json.loads(self.rfile.read(max(0, int(self.headers.get("Content-Length", "0")))))
            except ValueError:
                event = None
            if not isinstance(event, dict) or type(event.get("call_id")) is not int:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_post_call_payload"})
                return
            send = plan(event, rules)
            if "skip" in send:
                log("skipped", callId=event["call_id"], reason=send["skip"])
                self.send_json(HTTPStatus.OK, {"sent": False, "reason": send["skip"]})
            elif not live:
                log("dry_run", method="POST", url=f"{base_url()}/whatsapp/messages",
                    headers={"Authorization": "Bearer <OMNIDIM_API_KEY>", "Content-Type": "application/json",
                             "Idempotency-Key": send["key"]},
                    body=send["body"])
                self.send_json(HTTPStatus.OK, {"sent": False, "dryRun": True})
            else:
                self.send_json(*deliver(send, transport))

        def log_message(self, _format: str, *_args: object) -> None:
            return

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a WhatsApp template when a call is missed or reaches voicemail.")
    parser.add_argument("--live", action="store_true", help="send messages. Without it, each request is only logged")
    live = parser.parse_args().live
    secret = os.getenv("WEBHOOK_SECRET")
    if not secret or secret == EXAMPLE_SECRET:
        raise SystemExit("Set WEBHOOK_SECRET to your own long random string.")
    if live and not os.getenv("OMNIDIM_API_KEY"):
        raise SystemExit("Set OMNIDIM_API_KEY to send with --live.")
    rules = load_rules(Path(os.getenv("RULES_FILE") or Path(__file__).with_name("rules.json")))
    httpd = make_server(rules, secret, live, api_request, int(os.getenv("PORT", "8788")))
    mode = "LIVE" if live else "dry run"
    print(f"Listening on http://localhost:{httpd.server_port}/webhooks/omnidimension/<WEBHOOK_SECRET> ({mode})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
