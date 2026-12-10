"""Offline advisory ticket routing using a supervised multinomial Naive Bayes model."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from math import exp, log
import re
from types import MappingProxyType
from typing import Literal
import unicodedata


Route = Literal["billing", "reliability", "privacy", "abstain"]
ROUTES = ("billing", "reliability", "privacy")
LEGACY_VERSION = "ticket-nb-1"
MODEL_VERSION = "ticket-nb-2"
MIN_SCORE = 0.60
STOP = frozenset("a an and are as can do for from had has have i in is it me my of on our please that the this to was we with would you your".split())

# Development inputs are public, synthetic, and immutable after model release.
LEGACY_TRAINING = MappingProxyType({
    "billing": (
        "Refund a duplicate charge on my invoice", "Issue a credit for an incorrect payment",
        "Billing team: card payment was declined", "Correct the invoice amount and tax",
        "Subscription price increased at renewal", "Receipt for card payment is missing",
        "Can you cancel the subscription and refund the charge", "Reverse duplicate payment",
    ),
    "reliability": (
        "Reliability incident: requests return error messages", "The service outage caused downtime",
        "App crashes during startup", "API timeout on every request", "Downloads are slow and stall",
        "The server returns error code 503", "Worker startup fails after deployment",
        "Intermittent outage and failed requests",
    ),
    "privacy": (
        "Export personal data under GDPR", "Privacy team: erase personal records",
        "Withdraw consent to process my data", "Delete my profile under the right to erasure",
        "Data retention period for analytics", "How do I access my personal records",
        "Change consent preferences and policy", "Erase records after retention period",
    ),
})

# Keep the previous corpus addressable so an operator can roll a promoted model
# back to its original decision function after upgrading the application.
_EXTRA = {
    "billing": (
        "Billed twice for a single purchase by debit card",
        "The monthly bill lists two identical charges on the statement",
        "Invoiced the wrong fee for our subscription",
        "Charged again despite a completed refund",
    ),
    "reliability": (
        "Screen stuck loading without showing the dashboard",
        "A spinning indicator persists on every attempt to sign in",
        "The loading wheel spins endlessly instead of opening the workspace",
        "A file upload hangs and never completes",
    ),
    "privacy": (
        "Right to be forgotten request for customer account data",
        "A data subject requests a copy of information held about them",
        "Forget a closed account and erase its identifiable information",
        "Request deletion of personal information held by the provider",
    ),
}
TRAINING = MappingProxyType({route: (*LEGACY_TRAINING[route], *_EXTRA[route]) for route in ROUTES})
CORPORA = MappingProxyType({LEGACY_VERSION: LEGACY_TRAINING, MODEL_VERSION: TRAINING})


@dataclass(frozen=True)
class Ticket:
    text: str

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 4096:
            raise ValueError("ticket must contain between 1 and 4096 characters")


@dataclass(frozen=True)
class Decision:
    route: Route
    score: float
    evidence: tuple[str, ...]
    version: str = MODEL_VERSION


def tokens(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return [word for word in re.findall(r"[a-z0-9]+", normalized) if word not in STOP]


def train_model(training):
    counts = {route: Counter(word for doc in docs for word in tokens(doc)) for route, docs in training.items()}
    vocab = frozenset(word for count in counts.values() for word in count)
    totals = {route: sum(count.values()) + len(vocab) for route, count in counts.items()}
    doc_count = sum(len(docs) for docs in training.values())
    priors = {route: log(len(training[route]) / doc_count) for route in ROUTES}
    return counts, vocab, totals, priors


@lru_cache(maxsize=1)
def _model():
    return train_model(TRAINING)


def classify(ticket: Ticket) -> Decision:
    return classify_with_model(ticket, _model(), version=MODEL_VERSION)


def classify_with_model(ticket: Ticket, model, *, version) -> Decision:
    if not isinstance(ticket, Ticket):
        raise TypeError("expected Ticket")
    counts, vocab, totals, priors = model
    # Clip repetitions; one repeated word must not amplify a weak request.
    evidence = tuple(sorted(set(tokens(ticket.text)) & vocab))
    if not evidence:
        return Decision("abstain", 0.0, (), version)
    logits = {
        route: priors[route] + sum(log((counts[route][word] + 1) / totals[route]) for word in evidence)
        for route in ROUTES
    }
    best = max(ROUTES, key=logits.get)
    weight_sum = sum(exp(score - logits[best]) for score in logits.values())
    score = 1 / weight_sum
    return Decision(best if score >= MIN_SCORE else "abstain", score, evidence, version)


def literal_baseline(ticket: Ticket) -> Route:
    named = set(tokens(ticket.text)).intersection(ROUTES)
    return named.pop() if len(named) == 1 else "abstain"
