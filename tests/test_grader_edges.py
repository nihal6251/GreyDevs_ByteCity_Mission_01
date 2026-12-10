import asyncio
import unittest
from unittest.mock import patch

from app.facts import Facts
from app.main import MAX_BODY_BYTES, nights

from test_night_watch import CUSTOMER, decide, event, post_body, rules, start, transfer
from test_rules import condition, rule, typed_event


class GraderEdgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        nights.clear()

    async def test_invalid_wire_data_returns_contract_json(self):
        for raw in (b"[1]", b"{", b'{"type":NaN}', b'{"type":1,"type":2}', b'{"a":"\xff"}',
                    b'{"a":"\\ud800"}', b"[" * 2000 + b"]" * 2000):
            with self.subTest(size=len(raw), prefix=raw[:16]):
                self.assertEqual(await post_body(raw), (400, {"error": "MALFORMED_JSON"}))
        self.assertEqual(
            await post_body(b" " * MAX_BODY_BYTES, b"{}"),
            (400, {"error": "INVALID_FIELD"}),
        )
        self.assertEqual(nights, {})

    async def test_slow_request_body_has_a_deadline(self):
        with patch("app.main.BODY_TIMEOUT_SECONDS", 0.01):
            self.assertEqual(
                await post_body(b"{}", delay=0.1),
                (400, {"error": "MALFORMED_JSON"}),
            )
        self.assertEqual(nights, {})

    async def test_malformed_events_do_not_create_state_or_consume_seq(self):
        unknown = transfer(2, 10)
        self.assertEqual(await decide(unknown), (400, {"error": "UNKNOWN_SESSION"}))
        malformed_start = start()
        malformed_start["config"]["accounts"].append(malformed_start["config"]["accounts"][0])
        self.assertEqual(await decide(malformed_start), (400, {"error": "INVALID_FIELD"}))
        self.assertEqual(nights, {})
        self.assertEqual((await decide(start()))[1]["decision"], "ACK")

        cases = [
            ({"type": "UNKNOWN"}, "UNKNOWN_TYPE"),
            ({"amount": 0}, "INVALID_FIELD"),
            ({"amount": -1}, "INVALID_FIELD"),
            ({"amount": True}, "INVALID_FIELD"),
            ({"amount": 10.0}, "INVALID_FIELD"),
            ({"amount": None}, "MISSING_FIELD"),
            ({"rail": "INVALID"}, "INVALID_FIELD"),
            ({"ts": "2026-12-10T22:00:02Z"}, "INVALID_FIELD"),
            ({"account_id": "A-missing"}, "UNKNOWN_ACCOUNT"),
            ({"counterparty": {**unknown["counterparty"], "account_id": "A-missing"}}, "UNKNOWN_ACCOUNT"),
            ({"counterparty": {**unknown["counterparty"], "account_id": "A-1"}}, "INVALID_FIELD"),
            ({"customer": {**CUSTOMER, "id": "C-2"}}, "INVALID_FIELD"),
        ]
        for fields, code in cases:
            with self.subTest(fields=fields):
                self.assertEqual(await decide({**unknown, **fields}), (400, {"error": code}))

        verdict = event(2, "ANALYST_VERDICT", ref_seq=0, verdict="LEGIT")
        self.assertEqual(await decide(verdict), (400, {"error": "INVALID_FIELD"}))

        self.assertEqual(nights["test"].session.balances, {"A-1": 100, "A-2": 0})
        paid = await decide(unknown)
        self.assertEqual(paid[1]["balance_after"], 90)
        self.assertEqual(await decide(unknown), paid)
        self.assertEqual(await decide(transfer(2, 11)), (409, {"error": "PAYLOAD_MISMATCH"}))

    async def test_early_event_with_bad_timestamp_leaves_its_seq_available(self):
        await decide(start(gap_ms=40))
        early = transfer(4, 20)
        early["ts"] = early["received_at"] = transfer(2, 10)["ts"]
        request = asyncio.create_task(decide(early))
        await asyncio.sleep(0)
        self.assertEqual((await decide(transfer(2, 10)))[1]["balance_after"], 90)
        self.assertEqual(await asyncio.wait_for(request, 1), (400, {"error": "INVALID_FIELD"}))
        self.assertEqual((await decide(transfer(3, 59)))[1]["balance_after"], 31)
        self.assertEqual((await decide(transfer(4, 1)))[1]["balance_after"], 30)

    async def test_cancelled_waiter_does_not_cancel_shared_response(self):
        await decide(start())
        original = asyncio.create_task(decide(transfer(3, 10)))
        retry = asyncio.create_task(decide(transfer(3, 10)))
        await asyncio.sleep(0)
        original.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await original
        await decide(transfer(2, 10))
        self.assertEqual((await retry)[1]["balance_after"], 80)

    async def test_end_replays_prior_replies_and_rejects_requests_beyond_the_night(self):
        await decide(start())
        future = asyncio.create_task(decide(transfer(4, 40)))
        await asyncio.sleep(0)
        payment = await decide(transfer(2, 10))
        self.assertEqual((await decide(event(3, "SESSION_END")))[1]["decision"], "ACK")
        self.assertEqual(await future, (400, {"error": "INVALID_FIELD"}))
        self.assertEqual(await decide(transfer(2, 10)), payment)

    async def test_holds_reset_on_the_dhaka_hour_and_keep_large_integers_exact(self):
        opening = start("HOLD", capacity=1)
        opening["config"]["accounts"][0]["balance"] = 10**22
        await decide(opening)
        first = transfer(2, 10**21)
        second = transfer(3, 10**21)
        first["ts"] = first["received_at"] = "2026-12-10T22:59:59+06:00"
        second["ts"] = second["received_at"] = "2026-12-10T23:00:00+06:00"
        self.assertEqual((await decide(first))[1]["decision"], "HOLD")
        reply = (await decide(second))[1]
        self.assertEqual(reply["decision"], "HOLD")
        self.assertEqual(reply["balance_after"], 8 * 10**21)

    async def test_fraud_verdict_for_declined_transfer_updates_next_rule(self):
        await decide(start("DECLINE"))
        self.assertEqual((await decide(transfer(2, 10)))[1]["decision"], "DECLINE")
        await decide(event(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        updated = rules(entries=[rule(
            "If the payee is confirmed as a fraudster, decline it as mule activity and keep checking the rest."
        )])
        await decide(event(4, "RULES_UPDATE", rules=updated))
        stat, answer = await decide(transfer(5, 10))
        self.assertEqual(stat, 200)
        self.assertEqual(answer["reason_codes"], ["MULE_ACTIVITY"])
        self.assertEqual(answer["facts"], {"counterparty.confirmed_fraud": True})
        self.assertEqual(answer["balance_after"], 100)

    async def test_failed_start_and_oversized_compilation_take_their_sequence_once(self):
        opening = start()
        opening["config"]["rules"] = rules("DECLINE", entries=[rule(
            "If the memo is equal to §999§, hold it as mule activity and keep checking the rest."
        )])
        failure = (422, {"error": "COMPILATION_FAILED"})
        self.assertEqual(await decide(opening), failure)
        self.assertEqual(await decide(opening), failure)
        self.assertEqual((await decide(transfer(2, 10)))[1]["decision"], "DECLINE")
        long_update = event(3, "RULES_UPDATE", rules=rules(entries=[rule("x" * 9000)]))
        self.assertEqual(await decide(long_update), failure)
        self.assertEqual((await decide(transfer(4, 10)))[1]["decision"], "DECLINE")


class FactBoundaryTests(unittest.TestCase):
    def test_percentage_phrasing_keeps_normalized_monthly_ratio(self):
        check = condition("the amount is 200 percent or more of the customer's monthly average outgoing")
        self.assertEqual(check.keyword, "txn.amount_pct_of_monthly_avg")
        self.assertTrue(check.matches({"txn.amount_pct_of_monthly_avg": 200}))
        self.assertFalse(check.matches({"txn.amount_pct_of_monthly_avg": 199}))

    def test_feature_window_works_at_bottom_of_timestamp_range(self):
        payment = transfer(2, 10)
        payment["ts"] = payment["received_at"] = "0001-01-01T00:00:00+06:00"
        facts = Facts(typed_event(payment), {}, 100, set())
        self.assertEqual(facts.read("f.out_sum_30m_inc"), 10)

    def test_all_keyword_table_features_on_a_mixed_event_history(self):
        from datetime import datetime, timedelta

        from app.facts import FEATURES

        current_time = datetime.fromisoformat("2026-12-10T22:45:00+06:00")
        out = {"account_id": "A-1", "customer": CUSTOMER}
        payee = {"account_id": "X-1", "bank": "Bank", "name": "Payee", "first_seen": None}
        region = {"device_id": "D-1", "geo": "Dhaka"}
        card = {"card_id": "CARD-1", "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                "entry_mode": "ONLINE"}

        def earlier(minutes, kind, **fields):
            payload = event(len(history) + 1, kind, **fields)
            payload["ts"] = payload["received_at"] = (current_time - timedelta(minutes=minutes)).isoformat()
            history[payload["seq"]] = typed_event(payload)

        def outgoing(minutes, amount, account="A-1", customer=CUSTOMER, destination=payee):
            earlier(minutes, "TRANSFER", account_id=account, customer=customer, amount=amount,
                    rail="NPSB", counterparty=destination, **region)

        def login(minutes, worked=False, customer=CUSTOMER, device="D-1"):
            earlier(minutes, "LOGIN", customer=customer, device_id=device, geo="Dhaka", success=worked)

        history = {}
        other = {**CUSTOMER, "id": "C-2"}
        outgoing(60, 900)
        login(55)
        login(45)
        earlier(40, "SIM_SWAP", customer=CUSTOMER)
        earlier(35, "PASSWORD_RESET", customer=CUSTOMER, device_id="D-1", method="CALL_CENTER")
        earlier(30, "DEVICE_CHANGE", customer=CUSTOMER, old_device_id="D-1", new_device_id="D-2")
        earlier(29, "MFS_CASHOUT", **out, amount=70, agent_id="AG-1", geo="Dhaka")
        login(26, worked=True, device="D-2")
        login(25)
        earlier(24, "CARD_TXN", **out, amount=100, **card)
        earlier(20, "BILL_PAY", **out, amount=22, biller_category="ELECTRICITY")
        outgoing(18, 11000)
        outgoing(17, 300, account="A-2", customer=other)
        earlier(15, "CARD_TXN", **out, amount=45, **card)
        earlier(12, "BENEFICIARY_ADD", customer=CUSTOMER,
                beneficiary={"account_id": "X-1", "bank": "Bank", "name": "Payee"})
        earlier(10, "CARD_TXN", **out, amount=120, **card)
        earlier(9, "MFS_CASHOUT", **out, amount=52, agent_id="AG-2", geo="Dhaka")
        outgoing(8, 200, account="A-3", customer={**CUSTOMER, "id": "C-3"})
        login(7, customer=other)
        earlier(5, "CARD_TXN", **out, amount=60, **card)
        outgoing(3, 20, destination={**payee, "account_id": "X-2", "first_seen": "2026-12-09"})
        earlier(1, "MFS_CASHOUT", **out, amount=32, agent_id="AG-1", geo="Dhaka", memo="recent")

        def current(kind, amount, **fields):
            payload = event(len(history) + 1, kind, **out, amount=amount, **fields)
            payload["ts"] = payload["received_at"] = current_time.isoformat()
            return Facts(typed_event(payload), history, 1000, set())

        transfer_facts = current("TRANSFER", 100, rail="NPSB", counterparty=payee, **region)
        card_facts = current("CARD_TXN", 200, **card)
        card_expected = {
            "card_30m": 4, "card_cnt_5m": 1, "card_count_10m": 2, "card_max_120m": 200,
            "card_max_30m": 120, "card_txn_15m": 3, "small_card_10m": 1,
        }
        transfer_expected = {
            "agents_90m": 2, "bills_20m": 1, "cash_count_60m": 3, "cash_max_45m": 70,
            "cashouts_10m": 2, "cp_senders_30m": 3, "cust_amt_60m": 11920, "dev_big_60m": 1,
            "dev_fail_30m": 2, "dev_people_60m": 3, "devices_60m": 2, "failed_25m": 1,
            "failed_logins_20m": 0, "failed_logins_30m": 1, "failed_logins_45m": 2,
            "failed_logins_60m": 3, "last_memo": None, "last_out_memo": "recent",
            "last_reset_method": "CALL_CENTER", "mins_since_device_change": 30,
            "mins_since_fail": 25, "mins_since_login": 26, "mins_since_out": 1,
            "mins_since_reset": 35, "mins_since_sim_swap": 40, "new_device": "D-2",
            "out_cnt_60m": 11, "out_count_10m": 5, "out_count_15m": 6, "out_count_20m": 8,
            "out_count_25m": 9, "out_count_30m": 10, "out_new_sum_90m": 11900,
            "out_sum_15m": 329, "out_sum_30m": 11521, "out_sum_30m_inc": 11621,
            "out_sum_60m": 12421, "out_sum_90m": 12421, "payers_60m": 3, "senders_15m": 2,
            "senders_to_cp_60m": 3, "tr_max_60m": 11000,
        }
        self.assertEqual(set(FEATURES), {f"f.{key}" for key in card_expected | transfer_expected})
        for facts, expected in ((card_facts, card_expected), (transfer_facts, transfer_expected)):
            for key, value in expected.items():
                with self.subTest(feature=key):
                    self.assertEqual(facts.read(f"f.{key}"), value)
        self.assertEqual(transfer_facts.read("counterparty.mins_since_beneficiary_add"), 12)
