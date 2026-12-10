from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .facts import Facts
from .rule_engine import CompiledRuleset, RuleDecision
from .schemas import (
    AnalystVerdict,
    Event,
    MoneyEvent,
    RemittanceIn,
    Ruleset,
    RulesUpdate,
    SalaryCredit,
    SessionConfig,
    SessionStart,
    Transfer,
)


ResponseBody = dict[str, Any]
EventResult = tuple[int, ResponseBody]


def decision_body(decision: str, reason: str = "NONE") -> ResponseBody:
    return {
        "decision": decision,
        "reason_codes": [reason],
        "matched_rules": [],
        "actions": [],
    }


def internal_recipient(event: MoneyEvent) -> str | None:
    if isinstance(event, Transfer) and event.rail == "INTERNAL":
        return event.counterparty.account_id
    return None


@dataclass
class Session:
    config: SessionConfig
    balances: dict[str, int] = field(init=False)
    account_owners: dict[str, str] = field(init=False)
    ruleset: CompiledRuleset = field(init=False)
    history: dict[int, Event] = field(default_factory=dict)
    holds_by_hour: dict[datetime, int] = field(default_factory=dict)
    open_holds: dict[int, MoneyEvent] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    confirmed_fraud_payees: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.balances = {
            account.account_id: account.balance for account in self.config.accounts
        }
        self.account_owners = {
            account.account_id: account.customer_id for account in self.config.accounts
        }
        self.ruleset = CompiledRuleset(self.config.rules.default)

    def account_error(self, event: Event) -> str | None:
        if not isinstance(event, MoneyEvent):
            return None
        owner = self.account_owners.get(event.account_id)
        recipient = internal_recipient(event)
        if owner is None or (recipient is not None and recipient not in self.balances):
            return "UNKNOWN_ACCOUNT"
        if owner != event.customer.id or recipient == event.account_id:
            return "INVALID_FIELD"
        return None

    def apply(self, event: Event) -> EventResult:
        if isinstance(event, SessionStart):
            result = self.install_rules(event.config.rules)
        elif isinstance(event, RulesUpdate):
            result = self.install_rules(event.rules)
        elif isinstance(event, MoneyEvent):
            result = 200, self.apply_money(event)
        else:
            if isinstance(event, AnalystVerdict):
                self.apply_verdict(event)
            result = 200, decision_body("ACK")

        self.history[event.seq] = event
        return result

    def install_rules(self, ruleset: Ruleset) -> EventResult:
        try:
            compiled = CompiledRuleset.from_ruleset(ruleset)
        except (ValueError, RecursionError):
            return 422, {"error": "COMPILATION_FAILED"}
        self.ruleset = compiled
        return 200, decision_body("ACK")

    def evaluate_rules(self, event: MoneyEvent) -> RuleDecision:
        facts = Facts(
            event, self.history, self.balances[event.account_id], self.confirmed_fraud_payees
        )
        return self.ruleset.evaluate(facts)

    def apply_money(self, event: MoneyEvent) -> ResponseBody:
        account_id = event.account_id
        balance = self.balances[account_id]

        if isinstance(event, (SalaryCredit, RemittanceIn)):
            self.balances[account_id] += event.amount
            return {
                **decision_body("APPROVE"),
                "balance_after": self.balances[account_id],
                "explanation": "Incoming funds were credited to the account.",
            }

        if account_id in self.frozen_accounts:
            return {
                **decision_body("DECLINE", "ACCOUNT_FROZEN"),
                "balance_after": balance,
                "explanation": "The source account is frozen.",
            }

        if balance < event.amount:
            return {
                **decision_body("DECLINE", "INSUFFICIENT_FUNDS"),
                "balance_after": balance,
                "explanation": "The amount exceeds the available balance.",
            }

        rules = self.evaluate_rules(event)
        decision = rules.decision
        reason_codes = rules.reason_codes
        explanation = rules.explanation
        actions = []

        if decision == "HOLD":
            hour = event.ts.replace(minute=0, second=0)
            holds_used = self.holds_by_hour.get(hour, 0)
            if holds_used >= self.config.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                explanation = "The payment was approved because the hour's hold capacity was used up."
            else:
                self.holds_by_hour[hour] = holds_used + 1
                self.open_holds[event.seq] = event

        if decision == "DECLINE" and rules.freeze:
            self.frozen_accounts.add(account_id)
            actions.append({"type": "FREEZE", "account_id": account_id})

        if decision in ("APPROVE", "HOLD"):
            self.balances[account_id] -= event.amount
        if decision == "APPROVE":
            recipient = internal_recipient(event)
            if recipient is not None:
                self.balances[recipient] += event.amount

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": rules.matched_rules,
            "actions": actions,
            "balance_after": self.balances[account_id],
            "explanation": explanation,
            "facts": rules.facts,
        }

    def apply_verdict(self, event: AnalystVerdict) -> None:
        original = self.history.get(event.ref_seq)
        if event.verdict == "FRAUD" and isinstance(original, Transfer):
            self.confirmed_fraud_payees.add(original.counterparty.account_id)

        held = self.open_holds.pop(event.ref_seq, None)
        if held is None:
            return
        if event.verdict == "FRAUD":
            self.balances[held.account_id] += held.amount
            return
        recipient = internal_recipient(held)
        if recipient is not None:
            self.balances[recipient] += held.amount
