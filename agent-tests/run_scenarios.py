# SPDX-License-Identifier: MIT

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DESCRIPTION = """Play scripted chats against your agent's latest edits and fail when it misbehaves.

Every chat runs in test mode: each tool returns what the scenario scripts, and
nothing reaches your webhooks. The end call and transfer tools still run, so the
agent can end the chat. Without --live the runner only validates the scenario
files and prints the requests it would send.

Exit codes: 0 all passed, 1 a scenario failed, 2 the run could not happen.
"""

RETRY_DELAY_SECONDS = 2
POLL_SECONDS = 2
TRANSPORT_ERRORS = (OSError, ValueError, http.client.HTTPException)
ATTEMPTS_ON_502 = 3
REQUEST_TIMEOUT_SECONDS = 90
COST_URL = "https://docs.omnidim.io/docs/chat-api#cost"

SCENARIO_KEYS = {"name", "custom_variables", "tool_results", "turns", "expect"}
TURN_KEYS = {"message", "tool_results", "expect"}
TURN_EXPECT_KEYS = {
    "tools_called", "tools_not_called", "reply_contains", "reply_not_contains",
    "ended_by", "transferred_to",
}
FINAL_EXPECT_KEYS = TURN_EXPECT_KEYS | {"extracted_variables"}
AGENT_ENDINGS = (None, "agent", "transfer", "turn_limit")
TOOL_ENDINGS = ("agent", "transfer")
STRAIGHT_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'"})


class AnalysisNotDone(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status: int, code: str, description: str, body: dict) -> None:
        super().__init__(f"{status} {code} {description}".strip())
        self.status = status
        self.code = code
        self.body = body

    @property
    def stops_the_run(self) -> bool:
        wrong_address = self.status == 404 and not self.code
        return self.status in (401, 402, 403) or self.status >= 500 or wrong_address or self.code == "agent_not_found"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def is_text_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def validate_expect(expect: object, allowed: set[str], where: str) -> None:
    require(isinstance(expect, dict), f"{where}: expect must be an object.")
    unknown = sorted(set(expect) - allowed)
    require(not unknown, f"{where}: unknown expectation {', '.join(unknown)}.")
    called = expect.get("tools_called", [])
    require(
        isinstance(called, list) and all(
            isinstance(item, dict) and isinstance(item.get("name"), str)
            and set(item) <= {"name", "args"} and isinstance(item.get("args", {}), dict)
            for item in called
        ),
        f'{where}: tools_called is a list of {{"name": ..., "args": {{...}}}}.',
    )
    for key in ("tools_not_called", "reply_contains", "reply_not_contains"):
        require(is_text_list(expect.get(key, [])), f"{where}: {key} is a list of non-empty strings.")
    require(expect.get("ended_by") in AGENT_ENDINGS, f"{where}: ended_by is agent, transfer, turn_limit or null.")
    require(isinstance(expect.get("extracted_variables", {}), dict), f"{where}: extracted_variables is an object.")
    empty = [key for key, value in expect.items() if value in ([], {})]
    empty += [f"args of {item['name']}" for item in called if item.get("args") == {}]
    require(not empty, f"{where}: {', '.join(empty)} is empty, so it can never fail.")


def validate_optional_expect(holder: dict, allowed: set[str], where: str) -> None:
    if "expect" in holder:
        validate_expect(holder["expect"], allowed, where)
        require(holder["expect"] != {}, f"{where}: expect is empty, so it can never fail.")


def validate_scenario(scenario: object, source: str) -> None:
    require(isinstance(scenario, dict), f"{source}: a scenario is a JSON object.")
    unknown = sorted(set(scenario) - SCENARIO_KEYS)
    require(not unknown, f"{source}: unknown key {', '.join(unknown)}.")
    require(isinstance(scenario.get("name"), str) and scenario["name"], f"{source}: name is required.")
    for key in ("custom_variables", "tool_results"):
        require(isinstance(scenario.get(key, {}), dict), f"{source}: {key} is an object.")
    turns = scenario.get("turns")
    require(isinstance(turns, list) and bool(turns), f"{source}: turns is a non-empty list.")
    for number, turn in enumerate(turns, start=1):
        where = f"{source} turn {number}"
        require(isinstance(turn, dict) and set(turn) <= TURN_KEYS, f"{where}: a turn has {sorted(TURN_KEYS)} only.")
        require(isinstance(turn.get("message"), str) and turn["message"].strip() != "", f"{where}: message is required.")
        require(isinstance(turn.get("tool_results", {}), dict), f"{where}: tool_results is an object.")
        validate_optional_expect(turn, TURN_EXPECT_KEYS, where)
    validate_optional_expect(scenario, FINAL_EXPECT_KEYS, source)
    require(
        "expect" in scenario or any("expect" in turn for turn in turns),
        f"{source}: the scenario expects nothing, so it can never catch a bad edit.",
    )


def load_scenarios(paths: list[Path]) -> list[dict]:
    files: list[Path] = []
    for path in paths:
        files.extend(sorted(path.glob("*.json")) if path.is_dir() else [path])
    require(bool(files), "No scenario files found.")
    scenarios = []
    for file in files:
        try:
            scenario = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{file.name}: {error}") from error
        validate_scenario(scenario, file.name)
        scenarios.append(scenario)
    return scenarios


def create_payload(scenario: dict, agent_id: object) -> dict:
    payload = {"agent_id": agent_id, "mode": "test"}
    for key in ("custom_variables", "tool_results"):
        if scenario.get(key):
            payload[key] = scenario[key]
    return payload


def message_payload(turn: dict) -> dict:
    payload = {"message": turn["message"]}
    if turn.get("tool_results"):
        payload["tool_results"] = turn["tool_results"]
    return payload


def needs_record(scenario: dict) -> bool:
    return bool(scenario.get("expect", {}).get("extracted_variables"))


def print_plan(scenarios: list[dict], agent_id: object, base_url: str) -> None:
    ceiling = 0
    for scenario in scenarios:
        replies = 1 + len(scenario["turns"])
        ceiling += replies
        requests = [{"request": f"POST {base_url}/chat/sessions/create", "payload": create_payload(scenario, agent_id)}]
        requests += [
            {"request": f"POST {base_url}/chat/sessions/SESSION_ID/message", "payload": message_payload(turn)}
            for turn in scenario["turns"]
        ]
        requests.append({"request": f"POST {base_url}/chat/sessions/SESSION_ID/end",
                         "when": "the agent has not ended the chat"})
        if needs_record(scenario):
            requests.append({"request": f"GET {base_url}/chat/sessions/SESSION_ID",
                             "when": "repeated until analysis_status is done"})
        print(json.dumps({"mode": "dry-run", "scenario": scenario["name"],
                          "max_billed_replies": replies, "requests": requests}, indent=2))
    files = "1 scenario file is" if len(scenarios) == 1 else f"{len(scenarios)} scenario files are"
    print(f"\n{files} valid. A live run makes at most "
          f"{ceiling} billed agent replies. Prices: {COST_URL}")


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url
        self.api_key = api_key

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        for attempt in range(1, ATTEMPTS_ON_502 + 1):
            try:
                return self.call_once(method, path, payload)
            except ApiError as error:
                if error.status != 502 or attempt == ATTEMPTS_ON_502:
                    raise
                time.sleep(RETRY_DELAY_SECONDS)
        raise AssertionError("unreachable")

    def call_once(self, method: str, path: str, payload: dict | None) -> dict:
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
                return json.loads(response.read())
        except HTTPError as error:
            try:
                body = json.loads(error.read())
                code, description = body.get("error", ""), body.get("error_description", "")
            except (ValueError, AttributeError):
                body, code, description = {}, "", ""
            raise ApiError(error.code, code, description, body) from error


def decoded_args(args: object) -> dict:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return args if isinstance(args, dict) else {}


def comparable(text: str) -> str:
    return text.translate(STRAIGHT_QUOTES).casefold()


def matches(expected: object, actual: object) -> bool:
    if isinstance(expected, str) and isinstance(actual, str):
        return comparable(expected.strip()) == comparable(actual.strip())
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(expected) == len(actual)
                and all(map(matches, expected, actual)))
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and matches(value, actual[key]) for key, value in expected.items()
        )
    return type(expected) is type(actual) and expected == actual


def matches_extracted(expected: object, actual: object) -> bool:
    if type(expected) in (int, float) and isinstance(actual, str):
        try:
            return float(actual) == expected
        except ValueError:
            return False
    return matches(expected, actual)


def check(expect: dict, turns: list[dict], extracted: dict | None = None) -> list[str]:
    calls = [call for turn in turns for call in turn.get("tool_calls") or []]
    called = [call.get("function_name") for call in calls]
    replies = [comparable(turn.get("reply") or "") for turn in turns]
    latest = turns[-1]
    failures = []
    for wanted in expect.get("tools_called", []):
        seen = [decoded_args(call.get("args")) for call in calls if call.get("function_name") == wanted["name"]]
        if not seen:
            failures.append(f"expected {wanted['name']} to be called, tools called: {called or 'none'}")
        elif not any(matches(wanted.get("args", {}), args) for args in seen):
            failures.append(f"{wanted['name']} expected args {json.dumps(wanted['args'])}, got {json.dumps(seen)}")
    failures += [f"{name} was called and must not be" for name in expect.get("tools_not_called", []) if name in called]
    for phrase in expect.get("reply_contains", []):
        if not any(comparable(phrase) in reply for reply in replies):
            failures.append(f"reply must contain {phrase!r}")
    for phrase in expect.get("reply_not_contains", []):
        if any(comparable(phrase) in reply for reply in replies):
            failures.append(f"reply must not contain {phrase!r}")
    for key in ("ended_by", "transferred_to"):
        if key in expect and latest.get(key) != expect[key]:
            failures.append(f"expected {key} {expect[key]!r}, got {latest.get(key)!r}")
    for key, value in expect.get("extracted_variables", {}).items():
        actual = (extracted or {}).get(key)
        if not matches_extracted(value, actual):
            failures.append(f"extracted variable {key} expected {value!r}, got {actual!r}")
    return failures


def has_ended(turn: dict) -> bool:
    return turn.get("status") == "ended" or bool(turn.get("should_end"))


def silence_failures(answer: dict) -> list[str]:
    ended_by_tool = has_ended(answer) and answer.get("ended_by") in TOOL_ENDINGS
    if (answer.get("reply") or "").strip() or ended_by_tool:
        return []
    return ["the reply was empty"]


def scripted_tools(scenario: dict) -> set[str]:
    names: set[str] = set(scenario.get("tool_results", {}))
    for turn in scenario["turns"]:
        names.update(turn.get("tool_results", {}))
    return names


def scripted_and_expected_tools(scenario: dict) -> set[str]:
    names = scripted_tools(scenario)
    expectations = [scenario.get("expect", {})] + [turn.get("expect", {}) for turn in scenario["turns"]]
    for expect in expectations:
        names.update(item["name"] for item in expect.get("tools_called", []))
        names.update(expect.get("tools_not_called", []))
    return names


def tool_problems(scenario: dict, tools: list[dict]) -> list[str]:
    known = {str(tool.get("name")) for tool in tools}
    unknown = sorted(scripted_and_expected_tools(scenario) - known)
    if unknown:
        return [f"unknown tool {', '.join(unknown)}. The agent has: {', '.join(sorted(known)) or 'none'}"]
    real = {str(tool.get("name")) for tool in tools if tool.get("runs_in_test")}
    return [
        f"{name} runs for real in a test chat, so its tool_results would be ignored. Remove them."
        for name in sorted(scripted_tools(scenario) & real)
    ]


class Chat:
    def __init__(self, api: Api) -> None:
        self.api = api
        self.session_id: int | None = None
        self.active = False
        self.turns: list[dict] = []

    def take(self, turn: dict) -> None:
        self.turns.append(turn)
        self.active = not has_ended(turn)

    def open(self, payload: dict) -> dict:
        turn = self.api.call("POST", "/chat/sessions/create", payload)
        self.session_id = turn.get("session_id")
        require(self.session_id is not None, "the response has no session_id")
        self.take(turn)
        return turn

    def send(self, payload: dict) -> dict:
        try:
            turn = self.api.call("POST", f"/chat/sessions/{self.session_id}/message", payload)
        except ApiError as error:
            if error.code == "session_ended":
                self.active = False
            raise
        self.take(turn)
        return turn

    def end(self) -> None:
        if self.active:
            self.api.call("POST", f"/chat/sessions/{self.session_id}/end")
            self.active = False

    def extracted_variables(self, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            session = self.api.call("GET", f"/chat/sessions/{self.session_id}")
            if session.get("analysis_status") == "done":
                records = (session.get("call_log") or {}).get("call_log_data") or [{}]
                return records[0].get("extracted_variables") or {}
            if time.monotonic() >= deadline:
                raise AnalysisNotDone(f"analysis was not done after {timeout:g} seconds")
            time.sleep(POLL_SECONDS)


def play(chat: Chat, scenario: dict, agent_id: int, analysis_timeout: float) -> list[str]:
    greeting = chat.open(create_payload(scenario, agent_id))
    briefing = greeting.get("briefing") or {}
    if briefing.get("missing_variables"):
        print(f"  warning: missing_variables: {', '.join(briefing['missing_variables'])}")
    problems = tool_problems(scenario, briefing.get("tools") or [])
    if problems:
        return problems

    failures = [f"greeting: {failure}" for failure in silence_failures(greeting)]
    for number, turn in enumerate(scenario["turns"], start=1):
        if not chat.active:
            left = len(scenario["turns"]) - number + 1
            failures.append(
                f"the agent ended the chat early (ended_by {chat.turns[-1].get('ended_by')!r}), {left} turn(s) not sent"
            )
            break
        answer = chat.send(message_payload(turn))
        found = silence_failures(answer) + check(turn.get("expect", {}), [answer])
        failures += [f"turn {number}: {failure}" for failure in found]

    expect = scenario.get("expect", {})
    extracted = None
    if needs_record(scenario):
        chat.end()
        extracted = chat.extracted_variables(analysis_timeout)
    return failures + check(expect, chat.turns, extracted)


def run_scenario(api: Api, scenario: dict, agent_id: int, analysis_timeout: float) -> bool:
    chat = Chat(api)
    print(f"RUN   {scenario['name']}")
    try:
        failures = play(chat, scenario, agent_id, analysis_timeout)
    except ApiError as error:
        if error.stops_the_run:
            raise
        failures = [f"API error: {error}"]
    except AnalysisNotDone as error:
        failures = [str(error)]
    finally:
        try:
            chat.end()
        except (ApiError, *TRANSPORT_ERRORS) as error:
            print(f"  warning: could not end session {chat.session_id}: {error}")

    print(f"{'FAIL' if failures else 'PASS'}  {scenario['name']}")
    for failure in failures:
        print(f"  {failure}")
    if failures:
        for turn in chat.turns:
            print(f"  agent said: {turn.get('reply')}")
    return not failures


def parse_agent_id(text: str | None) -> int | None:
    if not text:
        return None
    require(text.strip().isdecimal(), "The agent id must be a number.")
    return int(text)


def read_api_key() -> str:
    key = os.environ.get("OMNIDIM_API_KEY", "").strip()
    require(bool(key), "Set OMNIDIM_API_KEY before using --live.")
    require(all("!" <= character <= "~" for character in key),
            "OMNIDIM_API_KEY has a space, line break or other character a key cannot have.")
    return key


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", type=Path, default=[Path(__file__).parent / "scenarios"],
                        help="scenario files or folders (default: ./scenarios)")
    parser.add_argument("--live", action="store_true", help="run the chats. Each agent reply is billed")
    parser.add_argument("--agent-id", default=os.environ.get("OMNIDIM_AGENT_ID"), help="or set OMNIDIM_AGENT_ID")
    parser.add_argument("--analysis-timeout", type=float, default=60,
                        help="seconds to wait for extracted variables (default: 60)")
    options = parser.parse_args(arguments)
    base_url = os.environ.get("OMNIDIM_API_BASE_URL", "https://omnidim.io/api/v1").rstrip("/")

    try:
        scenarios = load_scenarios(options.paths)
        agent_id = parse_agent_id(options.agent_id)
        if not options.live:
            print_plan(scenarios, "YOUR_AGENT_ID" if agent_id is None else agent_id, base_url)
            return 0
        api_key = read_api_key()
        require(agent_id is not None, "Set --agent-id or OMNIDIM_AGENT_ID to your agent's numeric id.")
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    api = Api(base_url, api_key)
    passed = 0
    for scenario in scenarios:
        try:
            passed += run_scenario(api, scenario, agent_id, options.analysis_timeout)
        except (ApiError, *TRANSPORT_ERRORS) as error:
            print(f"Run stopped: {error}", file=sys.stderr)
            return 2
    print(f"\n{passed} passed, {len(scenarios) - passed} failed")
    return 0 if passed == len(scenarios) else 1


if __name__ == "__main__":
    raise SystemExit(main())
