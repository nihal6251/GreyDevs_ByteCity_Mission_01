import asyncio
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from app.ledger import RuleDecision, Session
from app.main import app, nights


CUSTOMER = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 300,
    "last_active_days": 0,
    "avg_monthly_out": 1000,
    "home_geo": "Dhaka",
}
PAYEE = {"account_id": "A-2", "bank": "Byte City Bank", "name": "Payee", "first_seen": None}
START_TIME = datetime.fromisoformat("2026-12-10T22:00:00+06:00")


def event(seq, event_type, *, session="test", **fields):
    ts = (START_TIME + timedelta(seconds=seq)).isoformat()
    return {
        "session_id": session, "seq": seq, "type": event_type, "ts": ts,
        "received_at": ts, **fields,
    }


def rules(default="APPROVE", entries=None):
    return {
        "version": "R-1",
        "default": {"decision": default, "reason": "NONE"},
        "rules": entries or [],
    }


def start(default="APPROVE", *, session="test", gap_ms=1500, capacity=2):
    return event(
        1, "SESSION_START", session=session,
        config={
            "night_start": START_TIME.isoformat(),
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": gap_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ],
            "rules": rules(default),
        },
    )


def transfer(seq, amount, *, session="test"):
    return event(
        seq, "TRANSFER", session=session, account_id="A-1", customer=CUSTOMER,
        amount=amount, rail="INTERNAL", counterparty=PAYEE, device_id="D-1", geo="Dhaka",
    )


async def decide(payload):
    return await post_body(json.dumps(payload).encode())


async def post_body(*chunks, delay=0):
    scope = {
        "type": "http", "method": "POST", "path": "/decide", "headers": [],
        "query_string": b"",
    }
    messages = []
    parts = iter(enumerate(chunks))

    async def receive():
        if delay:
            await asyncio.sleep(delay)
        index, chunk = next(parts)
        return {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return messages[0]["status"], json.loads(messages[1]["body"])


class NightWatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        nights.clear()

    async def test_early_requests_and_pending_duplicates_share_the_ordered_result(self):
        await decide(start())
        later = asyncio.create_task(decide(transfer(3, 50)))
        duplicate = asyncio.create_task(decide(transfer(3, 50)))
        await asyncio.sleep(0)
        self.assertFalse(later.done())
        self.assertEqual(await decide(transfer(3, 51)), (409, {"error": "PAYLOAD_MISMATCH"}))

        await decide(start(session="other"))
        self.assertEqual((await decide(transfer(2, 90, session="other")))[1]["balance_after"], 10)
        self.assertFalse(later.done())

        accepted = await decide(transfer(2, 70))
        rejected = await later
        self.assertEqual(accepted[1]["decision"], "APPROVE")
        self.assertEqual(rejected[1]["reason_codes"], ["INSUFFICIENT_FUNDS"])
        self.assertEqual(rejected[1]["balance_after"], 30)
        self.assertEqual(await duplicate, rejected)
        self.assertEqual(await decide(transfer(3, 50)), rejected)

    async def test_gap_expires_and_late_request_cannot_change_the_ledger(self):
        await decide(start(gap_ms=40))
        later = asyncio.create_task(decide(transfer(3, 30)))
        await asyncio.sleep(0)
        self.assertFalse(later.done())
        invalid = {**transfer(2, 10), "account_id": "A-unknown"}
        self.assertEqual(await decide(invalid), (400, {"error": "UNKNOWN_ACCOUNT"}))
        status, approved = await asyncio.wait_for(later, timeout=1)
        self.assertEqual((status, approved["balance_after"]), (200, 70))
        self.assertEqual(await decide(transfer(2, 10)), (409, {"error": "STALE_SEQ"}))
        self.assertEqual(set(nights["test"].session.history), {1, 3})

    async def test_invalid_event_leaves_sequence_available_for_replacement(self):
        await decide(start())
        later = asyncio.create_task(decide(transfer(3, 40)))
        await asyncio.sleep(0)
        invalid = {**transfer(2, 10), "amount": None}
        self.assertEqual(await decide(invalid), (400, {"error": "MISSING_FIELD"}))
        self.assertFalse(later.done())
        self.assertEqual((await decide(transfer(2, 10)))[1]["balance_after"], 90)
        self.assertEqual((await later)[1]["balance_after"], 50)

    async def test_verdicts_release_or_capture_and_do_not_return_hourly_capacity(self):
        await decide(start("HOLD"))
        self.assertEqual((await decide(transfer(2, 30)))[1]["decision"], "HOLD")
        self.assertEqual((await decide(transfer(3, 20)))[1]["balance_after"], 50)
        session = nights["test"].session
        self.assertEqual(session.balances["A-2"], 0)

        await decide(event(4, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        self.assertEqual(session.balances, {"A-1": 80, "A-2": 0})
        self.assertEqual(session.confirmed_fraud_payees, {"A-2"})
        await decide(event(5, "ANALYST_VERDICT", ref_seq=3, verdict="LEGIT"))
        await decide(event(6, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        self.assertEqual(session.balances, {"A-1": 80, "A-2": 20})

        fallback = (await decide(transfer(7, 10)))[1]
        self.assertEqual(fallback["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(session.balances, {"A-1": 70, "A-2": 30})

    async def test_frozen_account_can_receive_money_and_freeze_precedes_funds_check(self):
        await decide(start())
        freeze = RuleDecision(
            "DECLINE", ["ACCOUNT_TAKEOVER"], "The matching rule freezes the account.",
            matched_rules=["R-ATO"], freeze=True,
        )
        with patch.object(Session, "evaluate_rules", return_value=freeze):
            blocked = (await decide(transfer(2, 10)))[1]
        self.assertEqual(blocked["actions"], [{"type": "FREEZE", "account_id": "A-1"}])

        salary = event(3, "SALARY_CREDIT", account_id="A-1", amount=25, customer=CUSTOMER, source="Payroll")
        remittance = event(4, "REMITTANCE_IN", account_id="A-1", amount=15, customer=CUSTOMER, source_country="MY")
        self.assertEqual((await decide(salary))[1]["balance_after"], 125)
        self.assertEqual((await decide(remittance))[1]["balance_after"], 140)
        blocked = (await decide(transfer(5, 200)))[1]
        self.assertEqual(blocked["reason_codes"], ["ACCOUNT_FROZEN"])
        self.assertEqual(blocked["balance_after"], 140)

    async def test_other_debits_and_activity_events(self):
        await decide(start())
        ack = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        activities = [
            ("LOGIN", {"device_id": "D-1", "geo": "Dhaka", "success": False}),
            ("DEVICE_CHANGE", {"old_device_id": "D-1", "new_device_id": "D-2"}),
            ("SIM_SWAP", {}),
            ("PASSWORD_RESET", {"device_id": "D-2", "method": "CALL_CENTER"}),
            ("BENEFICIARY_ADD", {"beneficiary": {"account_id": "A-2", "bank": "Bank", "name": "Payee"}}),
        ]
        for seq, (kind, fields) in enumerate(activities, start=2):
            with self.subTest(kind=kind):
                self.assertEqual(await decide(event(seq, kind, customer=CUSTOMER, **fields)), (200, ack))

        debits = [
            ("BILL_PAY", {"biller_category": "ELECTRICITY"}),
            ("CARD_TXN", {
                "card_id": "CARD-1", "entry_mode": "ONLINE",
                "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            }),
            ("MFS_CASHOUT", {"agent_id": "AG-1", "geo": "Dhaka", "memo": "ক্যাশ"}),
        ]
        for seq, (kind, fields) in enumerate(debits, start=7):
            with self.subTest(kind=kind):
                status, answer = await decide(
                    event(seq, kind, customer=CUSTOMER, amount=10, account_id="A-1", **fields)
                )
                self.assertEqual((status, answer["decision"], answer["balance_after"]),
                                 (200, "APPROVE", 100 - (seq - 6) * 10))

        self.assertEqual(await decide(event(10, "SESSION_END")), (200, ack))
        self.assertEqual(list(nights["test"].session.history), list(range(1, 11)))

    async def test_rush_of_30_requests_cannot_overspend(self):
        await decide(start())
        seqs = range(31, 1, -1)
        answers = await asyncio.gather(*(decide(transfer(seq, 20)) for seq in seqs))
        approved = [seq for seq, (_, body) in zip(seqs, answers) if body["decision"] == "APPROVE"]
        self.assertEqual(approved, [6, 5, 4, 3, 2])
        self.assertEqual(nights["test"].session.balances, {"A-1": 0, "A-2": 100})

    async def test_rules_update_runs_in_order_and_failure_keeps_old_default(self):
        await decide(start())
        later = asyncio.create_task(decide(transfer(3, 10)))
        await asyncio.sleep(0)
        updated = await decide(event(2, "RULES_UPDATE", rules=rules("DECLINE")))
        self.assertEqual(updated[1]["decision"], "ACK")
        old_response = await later
        self.assertEqual(old_response[1]["decision"], "DECLINE")

        entries = [{"id": "R-2", "priority": 1, "enabled": True, "text": "An English rule."}]
        update = event(4, "RULES_UPDATE", rules=rules("APPROVE", entries))
        expected_error = (422, {"error": "COMPILATION_FAILED"})
        self.assertEqual(await decide(update), expected_error)
        self.assertEqual(await decide(update), expected_error)
        self.assertEqual((await decide(transfer(5, 10)))[1]["decision"], "DECLINE")
