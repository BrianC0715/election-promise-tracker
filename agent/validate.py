"""Deterministic validation of LLM proposals. No AI judgement happens here.

There is no human review step: every proposal ends in one of these outcomes.

Outcomes
  reject    hard failure (fabricated/missing quote, unknown promise, bad date,
            duplicate, untrusted source, low confidence) or a change these rules never
            apply automatically (downgrade, unknown publication date, reviewer
            disagreement) -> discarded; attempted status changes are logged
  confirm   a media (tier B) report of a status change: it never changes the data by
            itself and waits until official documents confirm it (see
            apply.settle_confirmations), otherwise it is dropped and logged
  retry     the independent review could not run (quota, API error) -> judged again
            in the next daily run
  status    eligible to change the promise status by exactly one stage; a document
            that suggests a bigger jump only moves the promise one stage
  timeline  eligible to be added as evidence without changing the status
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from .collect import Item
from .common import STATUS_ORDER, normalize_text, parse_date, quote_in_text

MIN_QUOTE = 10
MAX_QUOTE = 400


@dataclass
class Verdict:
    kind: str  # reject | confirm | retry | status | timeline
    reasons: list[str] = field(default_factory=list)
    status_effect: str | None = None
    pre_term: bool = False
    evidence_date: str | None = None


def rank(status: str) -> int:
    return STATUS_ORDER.index(status)


def next_stage(status: str) -> str:
    return STATUS_ORDER[min(rank(status) + 1, len(STATUS_ORDER) - 1)]


def precheck(proposal: dict, mayor: dict, item: Item, today: dt.date, term_start: dt.date) -> Verdict:
    promise = next((p for p in mayor.get("promises", []) if p["id"] == proposal.get("promiseId")), None)
    if promise is None:
        return Verdict("reject", ["unknown promiseId"])
    proposed = proposal.get("proposedStatus")
    if proposed not in STATUS_ORDER:
        return Verdict("reject", ["invalid proposedStatus"])
    if proposal.get("confidence") == "low":
        return Verdict("reject", ["low confidence"])

    quote = proposal.get("quote") or ""
    qlen = len(normalize_text(quote))
    if not MIN_QUOTE <= qlen <= MAX_QUOTE:
        return Verdict("reject", [f"quote length {qlen} outside {MIN_QUOTE}-{MAX_QUOTE}"])
    if not quote_in_text(quote, f"{item.title}\n{item.text}"):
        return Verdict("reject", ["quote not found verbatim in source"])

    if not item.url.startswith(("http://", "https://")):
        return Verdict("reject", ["invalid url"])
    if item.tier not in ("A", "B"):
        return Verdict("reject", [f"untrusted source tier {item.tier}"])
    if any(e.get("url") == item.url for e in promise.get("evidence", [])):
        return Verdict("reject", ["duplicate evidence url"])

    cur, new = rank(promise["status"]), rank(proposed)
    pub = parse_date(item.date)
    ev = parse_date(proposal.get("eventDate"))
    date = pub or (ev if ev and ev <= today else None)
    if date is None:
        if new != cur:
            return Verdict("reject", ["publication date unknown"])
        return Verdict("reject", ["publication date unknown (no status change)"])
    if date > today:
        return Verdict("reject", ["evidence date in the future"])
    if date < today - dt.timedelta(days=400):
        return Verdict("reject", ["evidence too old"])
    pre_term = date < term_start
    if pre_term and not mayor.get("incumbent", False):
        # Before inauguration the city is still run by the previous administration.
        return Verdict("reject", ["before term start: previous administration"], pre_term=True)

    reasons: list[str] = []
    if pre_term or new == cur:
        kind, effect = "timeline", None
    elif new < cur:
        return Verdict("reject", [f"downgrade ({promise['status']} -> {proposed}) is never applied automatically"],
                       pre_term=pre_term)
    else:
        kind, effect = "status", next_stage(promise["status"])  # one stage per document, never more
        if new > cur + 1:
            reasons.append(f"capped at one stage ({promise['status']} -> {effect}, document suggests {proposed})")
        if effect == "COMPLETED" and proposal.get("confidence") != "high":
            return Verdict("reject", reasons + ["COMPLETED needs high confidence"], pre_term=pre_term)

    if item.tier == "B":
        if kind == "timeline":
            return Verdict("reject", ["media-only evidence is not published"], pre_term=pre_term)
        return Verdict("confirm", reasons + ["media report: waits for an official document"], effect, pre_term,
                       date.isoformat())
    return Verdict(kind, reasons, effect, pre_term, date.isoformat())


def finalize(verdict: Verdict, proposal: dict, review: dict | None) -> Verdict:
    """Combine deterministic precheck with the independent reviewer's opinion."""
    if verdict.kind not in ("status", "timeline"):
        return verdict
    if review is None:
        if verdict.kind == "status":
            return Verdict("retry", verdict.reasons + ["no independent review available"],
                           verdict.status_effect, verdict.pre_term, verdict.evidence_date)
        return Verdict("reject", ["timeline entry not reviewed"])
    supports = bool(review.get("supports"))
    agreed = review.get("agreedStatus")
    if verdict.kind == "status":
        effect = verdict.status_effect
        # Both models must agree the document proves at least the stage we apply; "已落實" needs exact agreement.
        if supports and agreed in STATUS_ORDER and (
                agreed == effect if effect == "COMPLETED" else rank(agreed) >= rank(effect)):
            return verdict
        why = "reviewer disagreed" if not supports else f"reviewer judged stage {agreed}"
        return Verdict("reject", verdict.reasons + [why], verdict.status_effect, verdict.pre_term,
                       verdict.evidence_date)
    # timeline
    if supports:
        return verdict
    return Verdict("reject", ["reviewer found it not relevant"])
