import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00", value
    ):
        raise ValueError("Expected a whole-second Bangladesh timestamp")
    return datetime.fromisoformat(value)


def parse_date(value: object) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected a calendar date")
    return date.fromisoformat(value)


Timestamp = Annotated[datetime, BeforeValidator(parse_timestamp)]
CalendarDate = Annotated[date, BeforeValidator(parse_date)]
PositiveInt = Annotated[int, Field(gt=0)]
NonnegativeInt = Annotated[int, Field(ge=0)]
Decision = Literal["APPROVE", "HOLD", "DECLINE"]
Reason = Literal[
    "NONE",
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
]


class RequestModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class Event(RequestModel):
    session_id: str
    seq: PositiveInt
    type: str
    ts: Timestamp
    received_at: Timestamp

    @model_validator(mode="after")
    def check_timestamps(self) -> "Event":
        if self.received_at < self.ts:
            raise ValueError("received_at precedes ts")
        return self


class RuleDefault(RequestModel):
    decision: Decision
    reason: Reason


class Rule(RequestModel):
    id: str
    priority: int
    enabled: bool
    text: str


class Ruleset(RequestModel):
    version: str
    default: RuleDefault
    rules: list[Rule]


class Account(RequestModel):
    account_id: str
    customer_id: str
    balance: NonnegativeInt


class SessionConfig(RequestModel):
    night_start: Timestamp
    night_end: Timestamp
    hold_capacity_per_hour: NonnegativeInt
    gap_timeout_ms: Annotated[int, Field(gt=0, le=1500)]
    accounts: list[Account]
    rules: Ruleset

    @model_validator(mode="after")
    def check_configuration(self) -> "SessionConfig":
        if self.night_end < self.night_start:
            raise ValueError("night_end precedes night_start")
        if len({account.account_id for account in self.accounts}) != len(self.accounts):
            raise ValueError("Duplicate opening account")
        if len({account.customer_id for account in self.accounts}) != len(self.accounts):
            raise ValueError("A customer has more than one opening account")
        return self


class SessionStart(Event):
    type: Literal["SESSION_START"]
    seq: Annotated[int, Field(ge=1, le=1)]
    config: SessionConfig


class SessionEnd(Event):
    type: Literal["SESSION_END"]


class Customer(RequestModel):
    id: str
    segment: Literal["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"]
    age_band: Literal["18-25", "26-35", "36-45", "46-59", "60+"]
    account_age_days: NonnegativeInt
    last_active_days: NonnegativeInt
    avg_monthly_out: NonnegativeInt
    home_geo: str


class Counterparty(RequestModel):
    account_id: str
    bank: str
    name: str
    first_seen: CalendarDate | None


class CustomerEvent(Event):
    customer: Customer


class MoneyEvent(CustomerEvent):
    account_id: str
    amount: PositiveInt


class Transfer(MoneyEvent):
    type: Literal["TRANSFER"]
    rail: Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
    device_id: str
    geo: str
    counterparty: Counterparty
    memo: str | None = None


class SalaryCredit(MoneyEvent):
    type: Literal["SALARY_CREDIT"]
    source: str


class RemittanceIn(MoneyEvent):
    type: Literal["REMITTANCE_IN"]
    source_country: str


class BillPay(MoneyEvent):
    type: Literal["BILL_PAY"]
    biller_category: str


class Merchant(RequestModel):
    id: str
    category: str
    country: str


class CardTransaction(MoneyEvent):
    type: Literal["CARD_TXN"]
    card_id: str
    merchant: Merchant
    entry_mode: Literal["ONLINE", "POS"]


class MFSCashout(MoneyEvent):
    type: Literal["MFS_CASHOUT"]
    agent_id: str
    geo: str
    memo: str | None = None


class Login(CustomerEvent):
    type: Literal["LOGIN"]
    device_id: str
    geo: str
    success: bool


class DeviceChange(CustomerEvent):
    type: Literal["DEVICE_CHANGE"]
    old_device_id: str
    new_device_id: str


class SIMSwap(CustomerEvent):
    type: Literal["SIM_SWAP"]


class PasswordReset(CustomerEvent):
    type: Literal["PASSWORD_RESET"]
    device_id: str
    method: str


class Beneficiary(RequestModel):
    account_id: str
    bank: str
    name: str


class BeneficiaryAdd(CustomerEvent):
    type: Literal["BENEFICIARY_ADD"]
    beneficiary: Beneficiary


class AnalystVerdict(Event):
    type: Literal["ANALYST_VERDICT"]
    ref_seq: PositiveInt
    verdict: Literal["FRAUD", "LEGIT"]


class RulesUpdate(Event):
    type: Literal["RULES_UPDATE"]
    rules: Ruleset


EVENT_MODELS: dict[str, type[Event]] = {
    "ANALYST_VERDICT": AnalystVerdict,
    "BENEFICIARY_ADD": BeneficiaryAdd,
    "BILL_PAY": BillPay,
    "CARD_TXN": CardTransaction,
    "DEVICE_CHANGE": DeviceChange,
    "LOGIN": Login,
    "MFS_CASHOUT": MFSCashout,
    "PASSWORD_RESET": PasswordReset,
    "REMITTANCE_IN": RemittanceIn,
    "RULES_UPDATE": RulesUpdate,
    "SALARY_CREDIT": SalaryCredit,
    "SESSION_END": SessionEnd,
    "SESSION_START": SessionStart,
    "SIM_SWAP": SIMSwap,
    "TRANSFER": Transfer,
}
