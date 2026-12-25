# SPDX-License-Identifier: MIT

import argparse
import os
from pathlib import Path
from urllib.parse import urlencode

import server

MEDIA_HEADERS = {"IMAGE", "VIDEO", "DOCUMENT"}


def fetch_templates(number_id: int, transport) -> tuple[dict, str | None]:
    templates: dict = {}
    query = {"status": "approved", "limit": 100}
    while True:
        status, page, _ = transport("GET", f"/whatsapp/numbers/{number_id}/templates?{urlencode(query)}")
        if status != 200:
            return templates, f"Cannot list templates: {status} {page.get('code')}"
        templates.update({template["id"]: template for template in page["data"]})
        if not page.get("has_more") or not page.get("next_cursor"):
            return templates, None
        query["cursor"] = page["next_cursor"]


def number_problems(number: dict) -> list[str]:
    problems = []
    if number.get("status") != "active":
        restriction = number.get("account_restriction")
        problems.append(f"Number status is {number.get('status')}, not active" + (f" ({restriction})" if restriction else ""))
    if "template" not in (number.get("capabilities") or {}).get("types", []):
        problems.append("Number cannot send template messages")
    return problems


def rule_findings(status: str, rule: dict, template: dict | None) -> tuple[list[str], list[str]]:
    name = f"Rule {status}, template {rule['template_id']}"
    if not template or template.get("status") != "approved":
        return [f"{name}: not an approved template on this number. Sync templates if you just created it"], []
    problems, warnings = [], []
    params = rule.get("params", {})
    for field in template.get("fields", []):
        if field.get("required") and field["key"] not in params:
            problems.append(f"{name}: no param fills required field {field['key']} ({field.get('label')})")
    header = template.get("header") or {}
    if header.get("type") in MEDIA_HEADERS and not header.get("has_file"):
        problems.append(f"{name}: the {header['type'].lower()} header has no file. Upload it in the dashboard")
    for key, spec in params.items():
        if not spec.get("text") and not spec.get("default"):
            warnings.append(f"{name}: field {key} has no default, so a call without {spec['from']} sends nothing")
    return problems, warnings


def check(rules: dict, transport) -> tuple[list[str], list[str]]:
    number_id = rules["phone_number_id"]
    status, number, _ = transport("GET", f"/whatsapp/numbers/{number_id}")
    if status != 200:
        return [f"Cannot read number {number_id}: {status} {number.get('code')}"], []
    problems, warnings = number_problems(number), []
    if not number.get("agent_id"):
        warnings.append("No agent is attached to this number, so nobody answers the reply automatically")
    templates, error = fetch_templates(number_id, transport)
    if error:
        return [*problems, error], warnings
    for call_status, rule in rules["rules"].items():
        rule_problems, rule_warnings = rule_findings(call_status, rule, templates.get(rule["template_id"]))
        problems += rule_problems
        warnings += rule_warnings
    return problems, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the number and templates in rules.json. Sends only GET requests.")
    parser.parse_args()
    if not os.getenv("OMNIDIM_API_KEY"):
        raise SystemExit("Set OMNIDIM_API_KEY. The check reads your WhatsApp number and templates.")
    rules = server.load_rules(Path(os.getenv("RULES_FILE") or Path(__file__).with_name("rules.json")))
    problems, warnings = check(rules, server.api_request)
    for warning in warnings:
        print(f"WARNING  {warning}")
    for problem in problems:
        print(f"PROBLEM  {problem}")
    if problems:
        raise SystemExit(1)
    print("Setup is ready.")


if __name__ == "__main__":
    main()
