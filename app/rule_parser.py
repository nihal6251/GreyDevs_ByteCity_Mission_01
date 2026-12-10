import json
import re
import unicodedata
from dataclasses import dataclass
from time import monotonic
from typing import Iterator

from .rule_keywords import MODES, RAILS, SEGMENTS, enum_value, lookup_fact
from .schemas import Decision, Reason, Rule


class CompilationError(ValueError):
    pass


@dataclass(frozen=True)
class Comparison:
    keyword: str | None
    operator: str
    value: object = None

    def keywords(self) -> Iterator[str]:
        if self.keyword is not None:
            yield self.keyword

    def matches(self, facts: dict[str, object]) -> bool:
        actual = facts.get(self.keyword) if self.keyword else None
        if self.operator == "is_missing":
            return actual is None
        if actual is None:
            return False
        if self.operator in ("eq", "neq"):
            if type(actual) is not type(self.value):
                return False
            return (actual == self.value) == (self.operator == "eq")
        if self.operator in ("in", "not_in"):
            found = any(type(actual) is type(value) and actual == value for value in self.value)
            return found == (self.operator == "in")
        if self.operator == "contains_any":
            if not isinstance(actual, str):
                return False
            normalized = normalize_case(actual)
            return any(normalize_case(value) in normalized for value in self.value)
        if type(actual) is not int or type(self.value) is not int:
            return False
        if self.operator == "lt":
            return actual < self.value
        if self.operator == "lte":
            return actual <= self.value
        if self.operator == "gt":
            return actual > self.value
        return actual >= self.value


def normalize_case(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


@dataclass(frozen=True)
class Group:
    operator: str
    children: tuple["Condition", ...]

    def keywords(self) -> Iterator[str]:
        for child in self.children:
            yield from child.keywords()

    def matches(self, facts: dict[str, object]) -> bool:
        if self.operator == "all":
            return all(child.matches(facts) for child in self.children)
        if self.operator == "any":
            return any(child.matches(facts) for child in self.children)
        return not self.children[0].matches(facts)


Condition = Comparison | Group


@dataclass(frozen=True)
class CompiledRule:
    id: str
    condition: Condition
    decision: Decision
    reason: Reason
    freeze: bool
    stop: bool


OUTCOMES = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "no fraud reason": "NONE",
}
ACTION = re.compile(r"\b(approve|hold|decline)(?=\s+(?:it\b|the (?:payment|transaction|event|transfer)\b|for the analysts\b|as\b|with\b))")
REASON = re.compile(r"\bas\s+(?:an? )?(account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b|\b(with no fraud reason)\b")
STOP = re.compile(r"\b(?:don't|do not) check any further rules\b")
CONTINUE = re.compile(r"\bkeep checking the rest\b")
FREEZE = re.compile(r"\bfreeze the account\b")
TRIGGER = re.compile(r"\b(?:if|when(?:ever)?|provided that|in the event that|because)\b")
TRAILER = re.compile(r"(?:[.,;]\s*|\band\s+)(?:(?:once|if|when) (?:that|it|this) matches?,?\s*)?(?:and\s+)?(?:don't|do not) check any further rules\b|"
                     r"(?:[.,;]\s*|\band\s+)(?:(?:once|if|when) (?:that|it|this) matches?,?\s*)?(?:and\s+)?keep checking the rest\b")


def normalize(text: str) -> str:
    text = text.lower().replace("’", "'").replace("–", "-").replace("−", "-")
    return re.sub(r"\s+", " ", text).strip()


MAX_RULE_CHARACTERS = 8192
COMPILATION_BUDGET_SECONDS = 2


def compile_rule(rule: Rule, deadline: float | None = None) -> CompiledRule:
    if deadline is None:
        deadline = monotonic() + COMPILATION_BUDGET_SECONDS
    if len(rule.text) > MAX_RULE_CHARACTERS or monotonic() >= deadline:
        raise CompilationError(f"Compilation budget exceeded for rule {rule.id}")
    values: list[str] = []

    def protect(match: re.Match[str]) -> str:
        quoted = match.group(0)
        try:
            value = json.loads('"' + quoted[1:-1] + '"')
        except ValueError:
            value = quoted[1:-1]
        value.encode("utf-8")
        values.append(value)
        return f"§{len(values) - 1}§"

    text = normalize(re.sub(r'"(?:\\.|[^"\\])*"|“[^”]*”', protect, rule.text))
    action = ACTION.search(text)
    reason = REASON.search(text)
    stop = STOP.search(text)
    keep_checking = CONTINUE.search(text)
    if action is None or reason is None or bool(stop) == bool(keep_checking):
        raise CompilationError(f"Incomplete outcome in rule {rule.id}")

    before = text[:action.start()].strip(" ,.;:")
    if before and before != "then":
        condition_text = re.sub(r"\bthen\s*$", "", before).strip(" ,.;:")
    else:
        after = text[action.end():]
        trigger = TRIGGER.search(after)
        if trigger is None:
            raise CompilationError(f"Missing condition in rule {rule.id}")
        condition_text = TRAILER.split(after[trigger.end():], maxsplit=1)[0]
    condition_text = re.sub(r"^(?:if|when(?:ever)?|provided that|in the event that|because)\s+", "", condition_text)

    condition = ConditionParser(values, deadline).parse(condition_text)
    if condition is None:
        raise CompilationError(f"Unsupported condition in rule {rule.id}")
    outcome = action.group(1).upper()
    return CompiledRule(
        rule.id, condition, outcome, OUTCOMES[reason.group(1) or "no fraud reason"],
        outcome == "DECLINE" and FREEZE.search(text) is not None,
        stop is not None,
    )


INVALID = object()
QUOTED = re.compile(r"§(\d+)§")
INTEGER = r"(?<![\w§-])-?[0-9]+(?![\w§])"
PREFIX_NUMBER = re.compile(
    r"\b(no more than|at most|at least|no less than|more than|less than)\s+"
    r"(?:the number\s+)?" + "(" + INTEGER + ")"
)
POSTFIX_NUMBER = re.compile(
    "(" + INTEGER + r")\s*(?:taka|(?:full )?minutes?|days?|times?|percent|%)?"
    r"\s*(?:ago\s+)?or\s+(more|less)\b"
)
NUMERIC_OPERATORS = {
    "at least": "gte", "no less than": "gte", "no more than": "lte", "at most": "lte",
    "more than": "gt", "less than": "lt",
}
EQUALITY = re.compile(
    r"\b(is not equal to|does not equal|is something other than|is equal to|equals?|is|was|are)\s+"
)
LIST_OPERATOR = re.compile(
    r"\b(contains any of these\s*,?\s*ignoring case|is one of|is none of)\b\s*:?\s*"
)
SEP = re.compile(r"\(|\)|,\s*(?:\b(?:and|or)\b\s*)?|;\s*|\s+\b(?:and|or)\b\s+")
MISSING = re.compile(r"\bis missing or null\b$")
NOT = re.compile(r"^it is not the case that\s+")
SPOKEN_NUMBER = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
SPOKEN_GROUP = re.compile(
    r"^(" + "|".join(SPOKEN_NUMBER) + r"|\d+) (?:things|conditions)(?: [^:]+)?:\s*"
)
GROUP_PREFIXES = (
    (re.compile(r"^both\s+"), "all", 2),
    (re.compile(r"^either\s+"), "any", 2),
    (re.compile(r"^all of (?:these|the following)(?: conditions)?\s*:?\s*"), "all", None),
    (re.compile(r"^any (?:one )?of (?:these|the following)(?: conditions)?\s*:?\s*"), "any", None),
)


def clean_condition(text: str) -> str:
    text = text.strip(" \t,.;:")
    text = re.sub(r"^(?:on top of both of those|on top of all of those|in addition|also)\s+", "", text)
    text = re.sub(r"^(?:and|or)\s+", "", text)
    if text.startswith("(") and text.endswith(")"):
        depth = 0
        for index, char in enumerate(text):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    if index == len(text) - 1:
                        return clean_condition(text[1:-1])
                    break
    return text


def dividers(fragment: str, operator: str) -> Iterator[tuple[int, int]]:
    """Find connectors outside parentheses and outside comparison phrases."""
    depth = 0
    for match in SEP.finditer(fragment):
        separator = match.group(0).strip()
        if separator == "(":
            depth += 1
        elif separator == ")":
            depth -= 1
        elif depth == 0:
            word = separator.strip(",; ")
            if word == "or" and re.match(r"(?:more|less|older|younger|null)\b", fragment[match.end():]):
                continue
            if word in ("", operator):
                yield match.start(), match.end()


def is_feature_filter(prefix: str) -> bool:
    return bool(re.search(
        r"\b(?:payments?|transactions?|charges?|purchases?|transfers?|cash[ -]?outs?)"
        r"\s+(?:of|for|with (?:an? )?amount(?: of)?)\s*$"
        r"|\b(?:each|whose amounts?(?: (?:is|are|was|were))?)\s*$",
        prefix,
    ))


def has_spoken_pause(separator: str) -> bool:
    return "," in separator or ";" in separator


class ConditionParser:
    def __init__(self, strings: list[str], deadline: float):
        self.strings = strings
        self.deadline = deadline
        self.parsed: dict[str, Condition | None] = {}

    def parse(self, fragment: str) -> Condition | None:
        if monotonic() >= self.deadline:
            raise CompilationError("Compilation budget exceeded")
        fragment = clean_condition(fragment)
        if fragment not in self.parsed:
            self.parsed[fragment] = self._parse(fragment)
        return self.parsed[fragment]

    def _parse(self, fragment: str) -> Condition | None:
        if not fragment:
            return None
        if re.fullmatch(r"all of an empty list of conditions(?: are met)?(?:,? which is always true)?", fragment):
            return Group("all", ())
        if re.fullmatch(r"any (?:one )?of an empty list of conditions(?: is met)?(?:,? which is never true)?", fragment):
            return Group("any", ())
        negation = NOT.match(fragment)
        if negation:
            child = self.parse(fragment[negation.end():])
            return Group("not", (child,)) if child is not None else None
        for pattern, operator, size in GROUP_PREFIXES:
            prefix = pattern.match(fragment)
            if prefix:
                return self.group(fragment[prefix.end():], operator, size)
        spoken = SPOKEN_GROUP.match(fragment)
        if spoken:
            word = spoken.group(1)
            size = int(word) if word.isdigit() else SPOKEN_NUMBER[word]
            if size > 0:
                return self.group(fragment[spoken.end():], "all", size)
            return None

        if LIST_OPERATOR.search(fragment):
            whole_list = self.leaf(fragment)
            if whole_list is not None:
                return whole_list

        for operator, word in (("all", "and"), ("any", "or")):
            for start, end in dividers(fragment, word):
                left = self.parse(fragment[:start])
                if left is None:
                    continue
                right = self.parse(fragment[end:])
                if right is not None:
                    children = (left, right)
                    if isinstance(right, Group) and right.operator == operator:
                        children = (left, *right.children)
                    return Group(operator, children)
        return self.leaf(fragment)

    def group(self, fragment: str, operator: str, size: int | None) -> Group | None:
        word = "and" if operator == "all" else "or"
        if size == 1:
            child = self.parse(fragment)
            return Group(operator, (child,)) if child is not None else None

        divs = list(dividers(fragment, word))
        # A spoken comma can close a nested phrase before the next outer item.
        divs.sort(key=lambda bounds: not has_spoken_pause(fragment[bounds[0]:bounds[1]]))
        if size == 2:
            divs.sort(key=lambda bounds: word not in fragment[bounds[0]:bounds[1]])
        for start, end in divs:
            left = self.parse(fragment[:start])
            if left is None:
                continue
            if size is None:
                tail = fragment[end:]
                if any(has_spoken_pause(tail[a:b]) for a, b in dividers(tail, word)):
                    right = self.group(tail, operator, None)
                else:
                    right = self.parse(tail)
                if right is not None:
                    if isinstance(right, Group) and right.operator == operator:
                        return Group(operator, (left, *right.children))
                    return Group(operator, (left, right))
            else:
                remainder = self.group(fragment[end:], operator, size - 1)
                if remainder is not None:
                    return Group(operator, (left, *remainder.children))
        if size is None:
            child = self.parse(fragment)
            return Group(operator, (child,)) if child is not None else None
        return None

    def leaf(self, fragment: str) -> Comparison | None:
        missing = MISSING.search(fragment)
        if missing:
            return Comparison(lookup_fact(fragment[:missing.start()]), "is_missing")

        list_operator = LIST_OPERATOR.search(fragment)
        if list_operator:
            subject = fragment[:list_operator.start()]
            if any(dividers(subject, "and")) or any(dividers(subject, "or")):
                return None
            keyword = lookup_fact(subject)
            operator = {"is one of": "in", "is none of": "not_in"}.get(
                list_operator.group(1), "contains_any"
            )
            value = self.parse_list(fragment[list_operator.end():], keyword)
            if value is INVALID or (operator == "contains_any" and any(not isinstance(v, str) for v in value)):
                return None
            return Comparison(keyword, operator, value)

        for equality in EQUALITY.finditer(fragment):
            subject = fragment[:equality.start()].strip()
            if not subject:
                continue
            keyword = lookup_fact(subject)
            if keyword is None:
                if re.fullmatch(r"(?:this|the) (?:event|transaction|payment)|this|it", subject):
                    keyword = "event.type"
                elif re.fullmatch(r"(?:the |this )?customer", subject):
                    keyword = "event.customer.segment"
            value = self.parse_value(fragment[equality.end():], keyword)
            if value is not INVALID:
                operator = "neq" if equality.group(1) in (
                    "is not equal to", "does not equal", "is something other than"
                ) else "eq"
                return Comparison(keyword, operator, value)

        current = self.implicit(fragment)
        if current is not None:
            return current

        thresholds = []
        for match in PREFIX_NUMBER.finditer(fragment):
            thresholds.append((match.start(), match.end(), NUMERIC_OPERATORS[match[1]], int(match[2])))
        for match in POSTFIX_NUMBER.finditer(fragment):
            thresholds.append((match.start(), match.end(), "gte" if match[2] == "more" else "lte", int(match[1])))
        if thresholds:
            start, end, operator, value = max(
                thresholds, key=lambda match: (not is_feature_filter(fragment[:match[0]]), match[0])
            )
            # Keep qualifiers on the quantity while removing the comparison amount.
            prefix = re.sub(r"\b(?:is|was|are|equals?)\s*$", "", fragment[:start]).strip()
            subject = f"{prefix} {fragment[end:].strip()}".strip()
            full_keyword = lookup_fact(fragment)
            if full_keyword == "txn.amount_pct_of_monthly_avg":
                keyword = full_keyword
            else:
                keyword = lookup_fact(subject) or full_keyword or lookup_fact(prefix)
            return Comparison(keyword, operator, value)
        return None

    def parse_value(self, text: str, keyword: str | None) -> object:
        text = text.strip(" \t,.;:")
        text = re.sub(r"^(?:the )?(?:number|string|boolean|value)\s+", "", text)
        quoted = QUOTED.fullmatch(text)
        if quoted:
            index = int(quoted.group(1))
            return self.strings[index] if index < len(self.strings) else INVALID
        if text in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[text]
        number = re.fullmatch(
            "(" + INTEGER + r")\s*(?:taka|minutes?|days?|times?|percent|%|hours?)?", text
        )
        if number:
            return int(number.group(1))
        enum = enum_value(text, keyword)
        return enum if enum is not None else INVALID

    def parse_list(self, text: str, keyword: str | None) -> object:
        text = re.sub(r"^(?:these|the following)\s*:?\s*", "", text)
        if re.fullmatch(r"(?:an? )?empty list(?: of values)?(?:,? which is (?:never|always) true)?", text):
            return ()
        text = text.strip(" []()")
        pieces = re.split(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", text)
        values = tuple(self.parse_value(piece, keyword) for piece in pieces)
        if values and all(value is not INVALID for value in values):
            return values
        return INVALID

    def implicit(self, fragment: str) -> Comparison | None:
        if re.search(r"\b(?:customer(?:'s)? age(?: band)?|aged|customers? aged)\b", fragment):
            age = re.search(r"\b(?:18\s*(?:-|to)\s*25|26\s*(?:-|to)\s*35|36\s*(?:-|to)\s*45|46\s*(?:-|to)\s*59|60\s*(?:\+|or more|or older))$", fragment)
            if age:
                return Comparison("event.customer.age_band", "eq", enum_value(age[0], "event.customer.age_band"))

        segment = re.fullmatch(
            r"(?:(?:the |this )?customer (?:is|belongs to) (?:a |an |the )?)?"
            r"(student|salaried|business|elderly|expat family|expatriate family|general)(?: customers?| segment)?",
            fragment,
        )
        if segment:
            return Comparison("event.customer.segment", "eq", SEGMENTS[segment[1]])
        rail = re.search(r"(?:\bsent (?:via|by|through|over)|\b(?:uses|using)|\bon (?:the )?)\s+(npsb|beftn|rtgs|internal)(?: rail)?$", fragment)
        if rail:
            return Comparison("event.rail", "eq", RAILS[rail[1]])
        mode = re.search(r"\bcard (?:payment|transaction|purchase) (?:is|was made|was|made)\s+(online|pos|point[ -]of[ -]sale)$", fragment)
        if mode:
            mode_value = mode[1].replace("-", " ")
            return Comparison("event.entry_mode", "eq", MODES[mode_value])

        keyword = lookup_fact(fragment)
        explicit_boolean = keyword in (
            "counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home",
        )
        if explicit_boolean and not (PREFIX_NUMBER.search(fragment) or POSTFIX_NUMBER.search(fragment)):
            negative = re.search(r"\b(?:not new|already paid|not confirmed|different from|outside|away from|not (?:in|at|from))\b", fragment)
            return Comparison(keyword, "eq", negative is None)

        event_type = re.fullmatch(
            r"(?:(?:this|it|(?:this|the) (?:event|payment|transaction)) (?:is|was) |it's )?(?:a |an )?(.+)",
            fragment,
        )
        kind = enum_value(event_type[1], "event.type") if event_type else None
        if kind:
            return Comparison("event.type", "eq", kind)
        return None
