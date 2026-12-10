import re

from .facts import FEATURES


EVENT_NAMES = {
    "LOGIN": r"log[ -]?in|log[ -]?on",
    "DEVICE_CHANGE": r"device change",
    "SIM_SWAP": r"sim swap",
    "PASSWORD_RESET": r"password reset",
    "BENEFICIARY_ADD": r"beneficiary add(?:ition)?|add(?:ing|ed)? (?:a |the )?(?:payee|beneficiary)",
    "TRANSFER": r"(?:money |bank )?transfer",
    "MFS_CASHOUT": r"(?:mfs |mobile money )?cash[ -]?out",
    "CARD_TXN": r"card (?:payment|transaction|purchase|charge)",
    "BILL_PAY": r"bill (?:payment|pay)",
    "SALARY_CREDIT": r"salary (?:credit|deposit)",
    "REMITTANCE_IN": r"(?:incoming )?remittance",
    "ANALYST_VERDICT": r"analyst(?:'s)? verdict",
}

NAMED_FIELDS = (
    ("event.counterparty.first_seen", r"(?:payee|recipient).*(?:first.seen date|first paid date)|date .*first paid"),
    ("event.counterparty.account_id", r"(?:payee|recipient|counterparty)(?:'s)? account (?:id|identifier|number)"),
    ("event.counterparty.bank", r"(?:payee|recipient|counterparty)(?:'s)? bank|(?:receiving|destination) bank"),
    ("event.counterparty.name", r"(?:payee|recipient|counterparty)(?:'s)? name"),
    ("event.beneficiary.account_id", r"beneficiary(?:'s)? account (?:id|identifier|number)"),
    ("event.beneficiary.bank", r"beneficiary(?:'s)? bank"),
    ("event.beneficiary.name", r"beneficiary(?:'s)? name"),
    ("event.customer.account_age_days", r"account.*(?:age|days (?:or (?:more|less) )?old)|days since .*account .*opened|account (?:older|younger|was opened)|account has been open"),
    ("event.customer.last_active_days", r"days.*(?:inactive|dormant|last active)|last active.*days|(?:inactive|dormant|not been active).*days|days since .*last activ"),
    ("event.customer.avg_monthly_out", r"(?:monthly (?:average|avg)|average monthly).*(?:outgoing|spend|outflow)|(?:average|typical) monthly outgoing"),
    ("event.customer.home_geo", r"(?:customer(?:'s)? )?(?:home|usual) (?:city|district|location|geo)"),
    ("event.customer.age_band", r"age (?:band|group|range)|\baged?\b"),
    ("event.customer.segment", r"segment|customer (?:group|category|classification|type)"),
    ("event.customer.id", r"customer(?:'s)? (?:id|identifier|number)"),
    ("event.merchant.category", r"merchant(?:'s)? (?:category|sector|type)|what the merchant sells"),
    ("event.merchant.country", r"merchant(?:'s)? country|country of the merchant|country where the merchant"),
    ("event.merchant.id", r"merchant(?:'s)? (?:id|identifier|number)"),
    ("event.biller_category", r"(?:biller|bill)(?:'s)? (?:category|type)|kind of bill"),
    ("event.entry_mode", r"(?:card(?:'s)? )?entry mode|how the card was used|card (?:payment )?mode"),
    ("event.source_country", r"source country|remittance(?:'s)? (?:source|origin) country|country .*remittance"),
    ("event.source", r"(?:salary|payroll) (?:credit )?source|salary payer|who paid the salary|employer"),
    ("event.old_device_id", r"(?:previous|old) device(?: (?:id|identifier))?"),
    ("event.new_device_id", r"new device(?: (?:id|identifier))?"),
    ("event.method", r"(?:password )?reset method|how .*password .*reset"),
    ("event.device_id", r"device(?:'s)? (?:id|identifier|number)|device used"),
    ("event.agent_id", r"(?:cash.out )?agent(?:'s)? (?:id|identifier|number)"),
    ("event.card_id", r"card(?:'s)? (?:id|identifier|number)"),
    ("event.ref_seq", r"(?:referenced|reference) (?:seq|event number|sequence number)|sequence number .*verdict"),
    ("event.verdict", r"verdict|analyst(?:'s)? finding"),
    ("event.rail", r"\brail\b|how (?:the )?transfer was sent|transfer (?:network|channel)"),
    ("event.memo", r"\bmemo\b|\bpayment note\b|free.text (?:note|description)"),
    ("event.geo", r"\bgeo\b|(?:transaction|payment|event)(?:'s)? (?:city|location|district)|(?:city|location|district) (?:of|where)|(?:transaction|payment|event) was made"),
    ("event.success", r"login (?:success|result|worked|succeeded)|whether .*log.?in .*work"),
    ("event.account_id", r"\baccount(?:'s)? (?:id|identifier|number)\b"),
    ("event.type", r"(?:transaction|payment|event)(?:'s)? (?:type|kind)"),
    ("event.amount", r"\bamount\b|\b(?:taka|transaction value|payment value|transfer value)\b"),
)

SEGMENTS = {
    "student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
    "elderly": "ELDERLY", "expat family": "EXPAT_FAMILY", "expatriate family": "EXPAT_FAMILY",
    "general": "GENERAL",
}
RAILS = {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL", "within the bank": "INTERNAL"}
MODES = {"online": "ONLINE", "pos": "POS", "point of sale": "POS", "point-of-sale": "POS"}


def enum_value(phrase: str, keyword: str | None) -> str | None:
    clean = re.sub(r"^(?:a|an|the)\s+", "", phrase)
    clean = re.sub(r"\s+(?:customers?|segment|rail)$", "", clean)
    options = {
        "event.customer.segment": SEGMENTS,
        "event.rail": RAILS,
        "event.entry_mode": MODES,
        "event.verdict": {"fraud": "FRAUD", "legit": "LEGIT", "legitimate": "LEGIT"},
    }
    if keyword in options:
        return options[keyword].get(clean)
    if keyword == "event.customer.age_band":
        age = re.sub(r"^(?:aged?|ages|age band)\s+", "", clean)
        age = re.sub(r"\s+(?:or more|or older|and older)$", "+", age)
        age = re.sub(r"\s+(?:to|through)\s+", "-", age)
        age = re.sub(r"\s*[-–]\s*", "-", age)
        return age if age in {"18-25", "26-35", "36-45", "46-59", "60+"} else None
    if keyword == "event.type":
        return next(
            (name for name, expression in EVENT_NAMES.items() if re.fullmatch(expression + "s?", clean)),
            None,
        )
    if keyword is None:
        for name in (*options, "event.customer.age_band", "event.type"):
            found = enum_value(clean, name)
            if found is not None:
                return found
    return None


WINDOW = re.compile(
    r"\b(?:last|past|previous|preceding|prior)\s+(\d+)[ -]minutes?\b"
    r"|\b(\d+)[ -]minutes?\s+(?:before|prior to|leading up to|preceding|ending)"
    r"|\b(\d+)-minute\s+(?:window|period)\b"
)
INCLUDES_CURRENT = re.compile(
    r"\b(?:includ\w*|count\w*)\s+(?:this\b|the current\b|the present\b|the event itself\b)|"
    r"\b(?:this (?:one|event|payment|transfer|cash.out)|the current \w+) (?:included|counts)\b"
)
EXCLUDES_CURRENT = re.compile(
    r"\b(?:exclud\w*|without|not count\w*|not includ\w*)\s+(?:this\b|the current\b|the present\b)|"
    r"\b(?:this (?:one|event|payment|transfer)|the current \w+) (?:does not|doesn't) count\b"
)


def window_feature(phrase: str, window: int) -> str | None:
    cash = bool(re.search(r"cash[ -]?outs?", phrase))
    card = bool(re.search(r"card (?:transaction|payment|charge|purchase)s?", phrase))
    bill = bool(re.search(r"bill (?:payment|pay)s?", phrase))
    transfer = bool(re.search(r"\btransfers?\b", phrase))
    login = bool(re.search(r"log[ -]?ins?|log(?:ged)? in", phrase))
    outgoing = cash and card and bill and transfer
    distinct = bool(re.search(r"\b(?:distinct|different|unique|separate)\b", phrase))
    maximum = bool(re.search(r"\b(?:largest|biggest|highest|max(?:imum)?|greatest)\b", phrase))
    total = bool(re.search(r"\b(?:sum|total (?:amount|value|taka|outgoing|transferred)|total of .*?(?:amount|value)|combined (?:amount|value))\b", phrase))
    by_device = bool(re.search(r"(?:same|this|current|one) device|device used (?:here|for this)", phrase))
    excludes = bool(EXCLUDES_CURRENT.search(phrase))
    includes = not excludes and bool(INCLUDES_CURRENT.search(phrase))
    name = None

    if outgoing:
        if total:
            name = "out_sum_30m_inc" if includes else f"out_sum_{window}m"
            if includes and window != 30:
                return None
        elif not maximum:
            name = "out_cnt_60m" if window == 60 else f"out_count_{window}m"
    elif login and re.search(r"\b(?:fail(?:s|ed|ures?)?|unsuccessful)\b", phrase):
        name = "dev_fail_30m" if by_device else f"failed_logins_{window}m"
        if by_device and window != 30:
            return None
        if not by_device and window == 25:
            name = "failed_25m"
    elif distinct and login and transfer and by_device and re.search(r"customers?|people", phrase):
        if window == 60:
            name = "dev_people_60m"
    elif distinct and login and re.search(r"\bdevices\b", phrase):
        if window == 60:
            name = "devices_60m"
    elif distinct and cash and re.search(r"\bagents?\b", phrase):
        if window == 90:
            name = "agents_90m"
    elif distinct and transfer and re.search(r"payee|recipient|receiv|destination", phrase):
        if window == 60:
            name = "senders_to_cp_60m" if includes else "payers_60m"
        else:
            name = {15: "senders_15m", 30: "cp_senders_30m"}.get(window)
    elif total and transfer and login and window == 60:
        name = "cust_amt_60m"
    elif total and transfer and window == 90 and re.search(r"\b(?:new|never paid|first.time)\b", phrase):
        name = "out_new_sum_90m"
    elif transfer and cash and by_device and window == 60 and re.search(r"\b10000\b", phrase):
        name = "dev_big_60m"
    elif card:
        if maximum:
            name = {30: "card_max_30m", 120: "card_max_120m"}.get(window)
        elif window == 10 and re.search(r"\bsmall\b|\b(?:at most|no more than)\s+100\b|\b100\s*(?:taka\s*)?or less\b", phrase):
            name = "small_card_10m"
        else:
            name = {5: "card_cnt_5m", 10: "card_count_10m", 15: "card_txn_15m", 30: "card_30m"}.get(window)
    elif cash:
        if maximum and window == 45:
            name = "cash_max_45m"
        elif not maximum:
            name = {10: "cashouts_10m", 60: "cash_count_60m"}.get(window)
    elif bill and window == 20 and not (total or maximum):
        name = "bills_20m"
    elif transfer and maximum and window == 60:
        name = "tr_max_60m"

    keyword = f"f.{name}"
    feature = FEATURES.get(keyword)
    if feature and not ((includes and not feature.include_current) or (excludes and feature.include_current)):
        return keyword
    return None


def lookup_fact(phrase: str) -> str | None:
    if re.search(r"\b(?:risk score|risk rating|fraud score)\b", phrase):
        return None
    elapsed = re.search(r"\b(?:since|ago|elapsed|minutes? from|how long)\b", phrase)
    if elapsed and re.search(r"(?:added|saved|addition|adding).*(?:beneficiary|payee)|(?:beneficiary|payee).*(?:added|saved)|beneficiary add", phrase):
        return "counterparty.mins_since_beneficiary_add"

    window_match = WINDOW.search(phrase)
    if window_match:
        window = int(next(group for group in window_match.groups() if group is not None))
        return window_feature(phrase, window)
    if elapsed or re.search(r"\b(?:latest|last|most recent)\b", phrase):
        if re.search(r"\bsim\b.*\bswap|\bswap.*\bsim\b", phrase):
            return "f.mins_since_sim_swap"
        if re.search(r"\bpassword reset|\breset (?:their |the )?password", phrase):
            return "f.last_reset_method" if "method" in phrase else "f.mins_since_reset"
        if re.search(r"\bdevice change|chang\w+ (?:their |the )?device|moved .*new device", phrase):
            return "f.new_device" if re.search(r"\bnew device (?:id|identifier)|\bto which device", phrase) else "f.mins_since_device_change"
        if re.search(r"\b(?:login|log in|logged in)\b", phrase):
            if re.search(r"\bfail|unsuccessful", phrase):
                return "f.mins_since_fail"
            if re.search(r"\bsuccess|logged in", phrase):
                return "f.mins_since_login"
        if "outgoing" in phrase and elapsed:
            return "f.mins_since_out"
        if "memo" in phrase and re.search(r"\btransfer", phrase):
            return "f.last_out_memo" if re.search(r"cash[ -]?out", phrase) else "f.last_memo"

    if re.search(r"\b(?:percent|percentage)\b|%", phrase) and re.search(r"month.*(?:avg|average)|average.*month", phrase):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\b(?:confirmed|identified|flagged|known)\b.*\b(?:fraud(?:ster|ulent)?|analysts)\b|"
                 r"\b(?:fraud(?:ster|ulent)?|analysts)\b.*\b(?:confirmed|identified)\b", phrase):
        return "counterparty.confirmed_fraud"
    if re.search(r"first (?:paid|payment)|first seen", phrase) and re.search(r"\bdays?\b|\bago\b", phrase):
        return "counterparty.first_seen_days"
    if re.search(r"\b(?:payee|recipient|counterparty)\b", phrase) and re.search(
        r"\b(?:new|never (?:been )?paid|not (?:been )?paid before|first.time)\b", phrase
    ):
        return "counterparty.is_new"
    if re.search(r"\b(?:available|spendable) balance\b|what .*could .*spend|balance (?:before|of)", phrase):
        return "account.balance"
    if re.search(r"\b(?:dhaka (?:clock|time|hour)|(?:local|transaction|payment|the|this) hour|hour (?:in|of)|hour .*dhaka|hour of day)\b", phrase):
        return "txn.hour"
    if re.search(r"\b(?:matches?|same as|equals?|different from|outside|away from|in|at|from)\b.*\b(?:their|customer(?:'s)?) (?:home|usual) (?:city|district|location|geo)\b", phrase):
        return "txn.geo_is_home"
    if phrase.strip() in ("balance", "account balance", "this account's balance", "the account's balance"):
        return "account.balance"
    if phrase.strip() in ("hour", "the hour", "the hour on the dhaka clock"):
        return "txn.hour"
    return next((keyword for keyword, pattern in NAMED_FIELDS if re.search(pattern, phrase)), None)
