import asyncio
import json
import unittest
from os import environ
from pathlib import Path

from app.facts import Facts
from app.main import nights
from app.rule_parser import Comparison, Group, compile_rule
from app.schemas import EVENT_MODELS, Rule

from test_night_watch import CUSTOMER, decide, event, rules, start, transfer


PRACTICE_FILE = Path(environ.get(
    "NIGHT_WATCH_NIGHT_0",
    Path(__file__).resolve().parents[2] / "problem_set" / "Night_Watch_Night_0.json",
))


def rule(text, *, rule_id="R-1", priority=1, enabled=True):
    return {"id": rule_id, "priority": priority, "enabled": enabled, "text": text}


def condition(text):
    speech = f"If {text}, hold it as mule activity and keep checking the rest."
    return compile_rule(Rule.model_validate(rule(speech))).condition


def typed_event(payload):
    return EVENT_MODELS[payload["type"]].model_validate(payload)


class RuleParserTests(unittest.TestCase):
    def test_nested_groups_and_enum_shortcuts(self):
        spoken = (
            'all of these: the customer is elderly, '
            'it is not the case that either the amount is less than 50 Taka '
            'or the payment memo is missing or null, '
            'and this event is a transfer'
        )
        self.assertEqual(condition(spoken), Group("all", (
            Comparison("event.customer.segment", "eq", "ELDERLY"),
            Group("not", (Group("any", (
                Comparison("event.amount", "lt", 50),
                Comparison("event.memo", "is_missing"),
            )),)),
            Comparison("event.type", "eq", "TRANSFER"),
        )))

    def test_lists_and_missing_use_strict_json_types(self):
        self.assertEqual(
            condition('event type is none of these: a transfer or a card payment'),
            Comparison("event.type", "not_in", ("TRANSFER", "CARD_TXN")),
        )
        self.assertFalse(condition("the payee is new equals the number 1").matches(
            {"counterparty.is_new": True}
        ))
        self.assertFalse(condition('the merchant country is none of these: "BD"').matches({}))
        self.assertTrue(condition('it is not the case that the merchant country is not equal to "BD"').matches({}))
        self.assertTrue(condition('the risk score is missing or null').matches({}))
        self.assertFalse(condition('the amount is one of an empty list of values, which is never true').matches(
            {"event.amount": 15}
        ))
        self.assertTrue(condition('all of an empty list of conditions are met, which is always true').matches({}))

    def test_quoted_text_preserves_case_and_unicode(self):
        self.assertFalse(condition('the last transfer memo is equal to "  CASH "').matches(
            {"f.last_memo": "  cash "}
        ))
        text_match = condition('the memo contains any of these, ignoring case: "Café", "বোনাস"')
        self.assertTrue(text_match.matches({"event.memo": "CAFE\u0301"}))
        self.assertTrue(text_match.matches({"event.memo": "বোনাস পাঠান"}))
        self.assertFalse(text_match.matches({"event.memo": 3}))


class FactTests(unittest.TestCase):
    def test_inclusive_window_uses_event_time_and_the_right_customer(self):
        earlier = [
            event(2, "LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=False),
            event(3, "LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=False),
            event(4, "LOGIN", customer={**CUSTOMER, "id": "C-other"}, device_id="D-1", geo="Dhaka", success=False),
        ]
        for payload, ts in zip(earlier, ("22:00:00", "22:00:01", "22:33:00"), strict=True):
            payload["ts"] = payload["received_at"] = f"2026-12-10T{ts}+06:00"
        current = transfer(5, 75)
        current["ts"] = current["received_at"] = "2026-12-10T22:45:01+06:00"
        source = Facts(
            typed_event(current), {payload["seq"]: typed_event(payload) for payload in earlier},
            95, {"A-2"},
        )
        self.assertEqual(source.read("f.failed_logins_45m"), 1)
        self.assertEqual(source.read("f.dev_fail_30m"), 1)
        self.assertEqual(source.read("f.out_sum_30m_inc"), 75)
        self.assertEqual(source.read("f.out_sum_30m"), 0)
        self.assertTrue(source.read("counterparty.confirmed_fraud"))
        self.assertEqual(source.read("txn.amount_pct_of_monthly_avg"), 7)
        self.assertEqual(source.read("account.balance"), 95)
        self.assertIsNone(source.read("f.card_cnt_5m"))
        self.assertIsNone(source.read("f.failed_logins_37m"))


class RuleIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        nights.clear()

    async def test_matches_in_priority_order_freezes_and_reports_unvisited_rule_facts(self):
        opening = start()
        opening["config"]["rules"] = rules(entries=[
            rule("If the hour is at least 0, approve it with no fraud reason and keep checking the rest.",
                 rule_id="Z", priority=20),
            rule("If the available balance is at least 100 Taka, decline it as an account takeover "
                 "and freeze the account, and don't check any further rules.", rule_id="B"),
            rule("If the amount is at least 1 Taka, hold it as mule activity and keep checking the rest.",
                 rule_id="A"),
            rule("Unparseable disabled rule", rule_id="D", enabled=False),
        ])
        self.assertEqual((await decide(opening))[1]["decision"], "ACK")
        status, answer = await decide(transfer(2, 10))
        self.assertEqual(status, 200)
        self.assertEqual(answer["matched_rules"], ["A", "B"])
        self.assertEqual(answer["reason_codes"], ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"])
        self.assertEqual(answer["facts"], {"account.balance": 100, "txn.hour": 22})
        self.assertEqual(answer["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(answer["balance_after"], 100)
        self.assertEqual((await decide(transfer(3, 1)))[1]["reason_codes"], ["ACCOUNT_FROZEN"])

    @unittest.skipUnless(PRACTICE_FILE.is_file(), "organizer's Night 0 file is unavailable")
    async def test_night_0_replays_all_responses_in_delivery_order(self):
        pack = json.loads(PRACTICE_FILE.read_text(encoding="utf-8"))
        records = {item["event"]["seq"]: item for item in pack["deliveries"]}
        waves = {min(wave["order"]): wave["order"] for wave in pack["waves"]}
        checked = set()

        async def deliver(seq):
            item = records[seq]
            self.assertEqual(
                await decide(item["event"]), (item["status"], item["body"]),
                f"response for event {seq}",
            )
            checked.add(seq)

        for seq in sorted(records):
            if seq in checked:
                continue
            if seq not in waves:
                await deliver(seq)
                continue
            tasks = []
            for wave_seq in waves[seq]:
                tasks.append(asyncio.create_task(deliver(wave_seq)))
                await asyncio.sleep(0)
            await asyncio.gather(*tasks)
        self.assertEqual(checked, records.keys())
