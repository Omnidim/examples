# SPDX-License-Identifier: MIT

import unittest

import check

RULES = {
    "phone_number_id": 111,
    "rules": {"no-answer": {"template_id": 1001, "params": {"1": {"text": "Example Dental"}}}},
}
NUMBER = {"id": 111, "status": "active", "agent_id": 5, "capabilities": {"types": ["text", "template"]}}
TEMPLATE = {"id": 1001, "status": "approved", "header": None, "fields": [{"key": "1", "required": True}]}


def api(number=NUMBER, templates=(TEMPLATE,), number_status=200):
    calls = []

    def transport(method, path, body=None, headers=None):
        calls.append((method, path))
        if "/templates" not in path:
            return number_status, number, {}
        second_page = "cursor=" in path
        page = templates[1:] if second_page else templates[:1]
        more = not second_page and len(templates) > 1
        return 200, {"data": list(page), "has_more": more, "next_cursor": "c2" if more else None}, {}

    transport.calls = calls
    return transport


class CheckTests(unittest.TestCase):
    def test_a_ready_setup_has_no_problems_and_only_reads(self):
        transport = api()
        self.assertEqual(check.check(RULES, transport), ([], []))
        self.assertEqual({method for method, _ in transport.calls}, {"GET"})

    def test_reports_a_number_that_cannot_send_templates(self):
        for change, word in (
            ({"status": "restricted"}, "restricted"),
            ({"status": "disconnected"}, "disconnected"),
            ({"capabilities": {"types": ["text"]}}, "template"),
        ):
            with self.subTest(change=change):
                problems, _ = check.check(RULES, api(number={**NUMBER, **change}))
                self.assertIn(word, " ".join(problems))

    def test_reports_an_unknown_number(self):
        problems, _ = check.check(RULES, api(number={"code": "number_not_found"}, number_status=404))
        self.assertIn("number_not_found", " ".join(problems))

    def test_warns_when_no_agent_will_answer_the_reply(self):
        problems, warnings = check.check(RULES, api(number={**NUMBER, "agent_id": None}))
        self.assertEqual(problems, [])
        self.assertIn("agent", " ".join(warnings))

    def test_reports_a_template_that_is_not_approved(self):
        for templates in ((), ({**TEMPLATE, "status": "pending"},)):
            with self.subTest(templates=templates):
                problems, _ = check.check(RULES, api(templates=templates))
                self.assertIn("1001", " ".join(problems))

    def test_finds_a_template_on_a_later_page(self):
        other = {**TEMPLATE, "id": 9}
        self.assertEqual(check.check(RULES, api(templates=(other, TEMPLATE))), ([], []))

    def test_reports_a_required_field_no_rule_fills(self):
        template = {**TEMPLATE, "fields": [{"key": "1", "required": True}, {"key": "2", "required": True}]}
        problems, _ = check.check(RULES, api(templates=(template,)))
        self.assertIn("field 2", " ".join(problems))

    def test_reports_a_media_header_without_its_file(self):
        template = {**TEMPLATE, "header": {"type": "IMAGE", "has_file": False}}
        problems, _ = check.check(RULES, api(templates=(template,)))
        self.assertIn("header", " ".join(problems))

    def test_warns_when_a_value_can_be_empty(self):
        rules = {**RULES, "rules": {"no-answer": {"template_id": 1001, "params": {"1": {"from": "metadata.name"}}}}}
        problems, warnings = check.check(rules, api())
        self.assertEqual(problems, [])
        self.assertIn("metadata.name", " ".join(warnings))


if __name__ == "__main__":
    unittest.main()
