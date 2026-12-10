import json
from dataclasses import dataclass, field
from time import monotonic

from .facts import Facts
from .rule_parser import COMPILATION_BUDGET_SECONDS, CompiledRule, compile_rule
from .schemas import Decision, RuleDefault, Ruleset


SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


@dataclass
class RuleDecision:
    decision: Decision
    reason_codes: list[str]
    explanation: str
    matched_rules: list[str] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)
    freeze: bool = False


@dataclass(frozen=True)
class CompiledRuleset:
    default: RuleDefault
    rules: tuple[CompiledRule, ...] = ()
    keywords: tuple[str, ...] = ()

    @classmethod
    def from_ruleset(cls, ruleset: Ruleset) -> "CompiledRuleset":
        ordered = sorted(ruleset.rules, key=lambda rule: (rule.priority, rule.id))
        deadline = monotonic() + COMPILATION_BUDGET_SECONDS
        rules = tuple(compile_rule(rule, deadline) for rule in ordered if rule.enabled)
        keywords = tuple(dict.fromkeys(
            keyword for rule in rules for keyword in rule.condition.keywords()
        ))
        return cls(ruleset.default, rules, keywords)

    def evaluate(self, source: Facts) -> RuleDecision:
        values = {keyword: source.read(keyword) for keyword in self.keywords}
        facts = {keyword: value for keyword, value in values.items() if not keyword.startswith("event.")}
        matches: list[CompiledRule] = []
        for rule in self.rules:
            if rule.condition.matches(values):
                matches.append(rule)
                if rule.stop:
                    break

        if not matches:
            return RuleDecision(
                self.default.decision, [self.default.reason],
                f"The ruleset default is {self.default.decision} with reason {self.default.reason}.",
                facts=facts,
            )

        decision = max(matches, key=lambda rule: SEVERITY[rule.decision]).decision
        reasons = list(dict.fromkeys(rule.reason for rule in matches if rule.reason != "NONE"))
        reasons = reasons or ["NONE"]
        matched_ids = [rule.id for rule in matches]
        explanation = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
        if facts:
            evidence = ", ".join(
                f"{keyword}={json.dumps(value, ensure_ascii=False)}" for keyword, value in facts.items()
            )
            explanation += f"; facts: {evidence}"
        return RuleDecision(
            decision, reasons, explanation + ".", matched_ids, facts,
            freeze=any(rule.freeze for rule in matches),
        )
