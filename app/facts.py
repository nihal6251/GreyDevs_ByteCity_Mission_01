from dataclasses import dataclass
from datetime import timedelta
from itertools import chain
from typing import Callable, Iterable

from .schemas import BeneficiaryAdd, Event, MoneyEvent, RemittanceIn, SalaryCredit, Transfer


EVENT_FIELDS = {
    "type", "amount", "account_id", "customer.id", "customer.segment",
    "customer.age_band", "customer.account_age_days", "customer.last_active_days",
    "customer.avg_monthly_out", "customer.home_geo", "geo", "device_id", "rail", "memo",
    "counterparty.account_id", "counterparty.bank", "counterparty.name",
    "counterparty.first_seen", "agent_id", "card_id", "merchant.id", "merchant.category",
    "merchant.country", "entry_mode", "biller_category", "source", "source_country",
    "success", "old_device_id", "new_device_id", "method", "beneficiary.account_id",
    "beneficiary.bank", "beneficiary.name", "ref_seq", "verdict",
}
BUILT_INS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}
OUTGOING = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
CARD = ("CARD_TXN",)
CASH = ("MFS_CASHOUT",)
LOGIN = ("LOGIN",)
TRANSFER = ("TRANSFER",)
RESET = ("PASSWORD_RESET",)
DEVICE_CHANGE = ("DEVICE_CHANGE",)
CUSTOMER = "customer.id"
ACCOUNT = "account_id"
DEVICE = "device_id"
PAYEE = "counterparty.account_id"


def event_field(event: Event, path: str) -> object:
    value: object = event
    for part in path.split("."):
        value = getattr(value, part, None)
    return value


def count_all(event: Event) -> bool:
    return True


def failed(event: Event) -> bool:
    return event_field(event, "success") is False


@dataclass(frozen=True)
class Feature:
    operation: str
    key: str
    types: tuple[str, ...]
    minutes: int | None = None
    value: str = "amount"
    include_current: bool = False
    accepts: Callable[[Event], bool] = count_all

    def calculate(self, event: Event, history: dict[int, Event]) -> object:
        key = event_field(event, self.key)
        if key is None:
            return None

        window = timedelta(minutes=self.minutes) if self.minutes is not None else None
        candidates: Iterable[Event] = reversed(history.values())
        if self.include_current:
            candidates = chain((event,), candidates)

        matches = self._matches(candidates, key, event, window)
        if self.operation == "latest":
            latest = next(matches, None)
            return event_field(latest, self.value) if latest is not None else None
        if self.operation == "minutes":
            latest = next(matches, None)
            return minutes_since(event, latest) if latest is not None else None
        if self.operation == "count":
            return sum(1 for _ in matches)

        values = (event_field(previous, self.value) for previous in matches)
        present = (value for value in values if value is not None)
        if self.operation == "distinct":
            return len({(type(value), value) for value in present})
        numbers = (value for value in present if type(value) is int)
        if self.operation == "sum":
            return sum(numbers)
        return max(numbers, default=None)

    def _matches(self, candidates, key, event, window):
        for candidate in candidates:
            if window is not None and event.ts - candidate.ts > window:
                break
            if (
                candidate.type in self.types
                and event_field(candidate, self.key) == key
                and self.accepts(candidate)
            ):
                yield candidate


def minutes_since(event: Event, earlier: Event) -> int:
    return (event.ts - earlier.ts) // timedelta(minutes=1)


FEATURES = {
    "f.agents_90m": Feature("distinct", ACCOUNT, CASH, 90, "agent_id", True),
    "f.bills_20m": Feature("count", ACCOUNT, ("BILL_PAY",), 20),
    "f.card_30m": Feature("count", "card_id", CARD, 30),
    "f.card_cnt_5m": Feature("count", "card_id", CARD, 5),
    "f.card_count_10m": Feature("count", "card_id", CARD, 10),
    "f.card_max_120m": Feature("max", "card_id", CARD, 120, include_current=True),
    "f.card_max_30m": Feature("max", "card_id", CARD, 30),
    "f.card_txn_15m": Feature("count", "card_id", CARD, 15),
    "f.cash_count_60m": Feature("count", CUSTOMER, CASH, 60),
    "f.cash_max_45m": Feature("max", ACCOUNT, CASH, 45),
    "f.cashouts_10m": Feature("count", ACCOUNT, CASH, 10),
    "f.cp_senders_30m": Feature("distinct", PAYEE, TRANSFER, 30, ACCOUNT, True),
    "f.cust_amt_60m": Feature("sum", CUSTOMER, ("TRANSFER", "LOGIN"), 60),
    "f.dev_big_60m": Feature(
        "count", DEVICE, ("TRANSFER", "MFS_CASHOUT"), 60,
        accepts=lambda event: event.amount >= 10000,
    ),
    "f.dev_fail_30m": Feature("count", DEVICE, LOGIN, 30, accepts=failed),
    "f.dev_people_60m": Feature("distinct", DEVICE, ("LOGIN", "TRANSFER"), 60, CUSTOMER),
    "f.devices_60m": Feature("distinct", CUSTOMER, LOGIN, 60, DEVICE),
    "f.failed_25m": Feature("count", CUSTOMER, LOGIN, 25, accepts=failed),
    "f.last_memo": Feature("latest", ACCOUNT, TRANSFER, value="memo"),
    "f.last_out_memo": Feature("latest", ACCOUNT, ("TRANSFER", "MFS_CASHOUT"), value="memo"),
    "f.last_reset_method": Feature("latest", CUSTOMER, RESET, value="method"),
    "f.mins_since_device_change": Feature("minutes", CUSTOMER, DEVICE_CHANGE),
    "f.mins_since_fail": Feature("minutes", CUSTOMER, LOGIN, accepts=failed),
    "f.mins_since_login": Feature(
        "minutes", CUSTOMER, LOGIN, accepts=lambda event: event_field(event, "success") is True
    ),
    "f.mins_since_out": Feature("minutes", ACCOUNT, OUTGOING),
    "f.mins_since_reset": Feature("minutes", CUSTOMER, RESET),
    "f.mins_since_sim_swap": Feature("minutes", CUSTOMER, ("SIM_SWAP",)),
    "f.new_device": Feature("latest", CUSTOMER, DEVICE_CHANGE, value="new_device_id"),
    "f.out_cnt_60m": Feature("count", ACCOUNT, OUTGOING, 60),
    "f.out_new_sum_90m": Feature(
        "sum", ACCOUNT, TRANSFER, 90,
        accepts=lambda event: event_field(event, "counterparty.first_seen") is None,
    ),
    "f.out_sum_30m_inc": Feature("sum", ACCOUNT, OUTGOING, 30, include_current=True),
    "f.payers_60m": Feature("distinct", PAYEE, TRANSFER, 60, ACCOUNT),
    "f.senders_15m": Feature("distinct", PAYEE, TRANSFER, 15, ACCOUNT, True),
    "f.senders_to_cp_60m": Feature("distinct", PAYEE, TRANSFER, 60, ACCOUNT, True),
    "f.small_card_10m": Feature(
        "count", "card_id", CARD, 10, accepts=lambda event: event.amount <= 100
    ),
    "f.tr_max_60m": Feature("max", ACCOUNT, TRANSFER, 60),
}
FEATURES.update({
    f"f.failed_logins_{window}m": Feature("count", CUSTOMER, LOGIN, window, accepts=failed)
    for window in (20, 30, 45, 60)
})
FEATURES.update({
    f"f.out_count_{window}m": Feature("count", ACCOUNT, OUTGOING, window)
    for window in (10, 15, 20, 25, 30)
})
FEATURES.update({
    f"f.out_sum_{window}m": Feature("sum", ACCOUNT, OUTGOING, window)
    for window in (15, 30, 60, 90)
})


@dataclass
class Facts:
    event: MoneyEvent
    history: dict[int, Event]
    balance: int
    fraud_payees: set[str]

    def read(self, keyword: str) -> object:
        if keyword.startswith("event."):
            path = keyword[6:]
            if path in EVENT_FIELDS:
                value = event_field(self.event, path)
                if path == "counterparty.first_seen" and value is not None:
                    return value.isoformat()
                return value
        if keyword in FEATURES:
            return FEATURES[keyword].calculate(self.event, self.history)
        if keyword in BUILT_INS:
            return self._read_builtin(keyword)
        return None

    def _read_builtin(self, keyword: str) -> object:
        event = self.event
        if isinstance(event, (SalaryCredit, RemittanceIn)):
            return None
        if keyword == "account.balance":
            return self.balance
        if keyword == "txn.hour":
            return event.ts.hour
        if keyword == "txn.geo_is_home":
            geo = event_field(event, "geo")
            return geo == event.customer.home_geo if geo is not None else None
        if keyword == "txn.amount_pct_of_monthly_avg":
            return event.amount * 100 // max(1, event.customer.avg_monthly_out)
        if not isinstance(event, Transfer):
            return None
        payee = event.counterparty
        if keyword == "counterparty.is_new":
            return payee.first_seen is None
        if keyword == "counterparty.first_seen_days":
            return (event.ts.date() - payee.first_seen).days if payee.first_seen else None
        if keyword == "counterparty.confirmed_fraud":
            return payee.account_id in self.fraud_payees
        for earlier in reversed(self.history.values()):
            if (
                isinstance(earlier, BeneficiaryAdd)
                and earlier.customer.id == event.customer.id
                and earlier.beneficiary.account_id == payee.account_id
            ):
                return minutes_since(event, earlier)
        return None
