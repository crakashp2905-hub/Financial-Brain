"""Forward decision custody (FE-0045 .. FE-0054): schedules, manifests, pre-entry recording, session denominators, bundles.

Builds on ``custody.py`` (receipt classification) and ``market_data.py`` (snapshot hashes). No provider is contacted;
with no independent receipts configured every decision is LOCAL_ONLY, which is never a formal claim.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from financial_brain.forward_edge.custody import CustodyStatus, Receipt, TrustRoot, classify_custody

_SHA = re.compile(r"^[0-9a-f]{64}$")


class CustodyError(ValueError):
    pass


def _utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise CustodyError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


# ---- FE-0045 frozen, nonoverlapping cohort schedule ----

@dataclass(frozen=True)
class Cohort:
    cohort_id: str
    start: str  # ISO date, inclusive
    end: str    # ISO date, inclusive


@dataclass(frozen=True)
class CohortSchedule:
    charter_sha256: str
    cohorts: tuple[Cohort, ...]

    def __post_init__(self) -> None:
        if not _SHA.match(self.charter_sha256):
            raise CustodyError("schedule must name its charter hash")
        ordered = sorted(self.cohorts, key=lambda c: c.start)
        if tuple(ordered) != self.cohorts:
            raise CustodyError("cohorts must be sorted by start date")
        for a, b in zip(self.cohorts, self.cohorts[1:]):
            if b.start <= a.end:
                raise CustodyError(f"cohorts {a.cohort_id} and {b.cohort_id} overlap")
        if len({c.cohort_id for c in self.cohorts}) != len(self.cohorts):
            raise CustodyError("cohort ids must be unique")

    def sha256(self) -> str:
        return hashlib.sha256(_canon({"charter": self.charter_sha256,
                                      "cohorts": [[c.cohort_id, c.start, c.end] for c in self.cohorts]})).hexdigest()


def assert_schedule_unchanged(schedule: CohortSchedule, pinned_sha256: str, *, observations_started: bool) -> None:
    if schedule.sha256() != pinned_sha256:
        if observations_started:
            raise CustodyError("schedule changed after observations began: a new prospective clock is required")
        raise CustodyError("schedule differs from its pin")


# ---- FE-0046 canonical decision manifest ----

MANIFEST_FIELDS = ("session_id", "strategy_version_sha256", "snapshot_sha256", "decision_at_utc",
                   "entry_earliest_at_utc", "side", "instrument_id", "intended_quantity", "risk_policy_sha256",
                   "benchmark_id", "evidence_tier", "expected_tail_loss_fraction",
                   "tail_loss_uncertainty_half_width")
SIDES = frozenset({"BUY", "SELL", "NONE"})
TIERS = frozenset({"SHADOW", "LOCAL_PAPER", "INDEPENDENT_FORWARD"})


@dataclass(frozen=True)
class DecisionManifest:
    session_id: str
    strategy_version_sha256: str
    snapshot_sha256: str
    decision_at_utc: str
    entry_earliest_at_utc: str
    side: str
    instrument_id: str
    intended_quantity: int
    risk_policy_sha256: str
    benchmark_id: str
    evidence_tier: str
    expected_tail_loss_fraction: str
    tail_loss_uncertainty_half_width: str

    def __post_init__(self) -> None:
        for name in ("strategy_version_sha256", "snapshot_sha256", "risk_policy_sha256"):
            if not _SHA.match(getattr(self, name)):
                raise CustodyError(f"{name} must be sha256 hex")
        if self.side not in SIDES:
            raise CustodyError("side must be BUY, SELL or NONE")
        if self.evidence_tier not in TIERS:
            raise CustodyError("unknown evidence tier")
        if type(self.intended_quantity) is not int or self.intended_quantity < 0:
            raise CustodyError("quantity must be a non-negative integer (no floats in manifests)")
        tail_loss = _fraction(self.expected_tail_loss_fraction, "expected tail-loss fraction")
        tail_uncertainty = _fraction(self.tail_loss_uncertainty_half_width,
                                     "tail-loss uncertainty half-width")
        if not 0 <= tail_loss <= 1 or not 0 <= tail_uncertainty <= 1:
            raise CustodyError("tail-loss estimate and uncertainty must be fractions in [0, 1]")
        if tail_loss + tail_uncertainty > 1:
            raise CustodyError("tail-loss estimate plus uncertainty cannot exceed one")
        d = _utc(datetime.fromisoformat(self.decision_at_utc), "decision")
        e = _utc(datetime.fromisoformat(self.entry_earliest_at_utc), "entry")
        if d >= e:
            raise CustodyError("decision must precede the earliest entry time")

    def canonical(self) -> bytes:
        return _canon({k: getattr(self, k) for k in MANIFEST_FIELDS})

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()

    @property
    def decision_utc(self) -> datetime:
        return _utc(datetime.fromisoformat(self.decision_at_utc), "decision")

    @property
    def entry_utc(self) -> datetime:
        return _utc(datetime.fromisoformat(self.entry_earliest_at_utc), "entry")


_FRACTION = re.compile(r"^(?:0(?:\.[0-9]+)?|1(?:\.0+)?)$")


def _fraction(value: str, label: str):
    """Parse bounded risk fractions without floating-point serialization drift."""
    from decimal import Decimal, InvalidOperation

    if not isinstance(value, str) or not _FRACTION.fullmatch(value):
        raise CustodyError(f"{label} must be a decimal fraction string in [0, 1]")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise CustodyError(f"invalid {label}") from exc
    if not parsed.is_finite() or not 0 <= parsed <= 1:
        raise CustodyError(f"{label} must be finite and in [0, 1]")
    return parsed


# ---- FE-0048 record before entry, FE-0049 persist every session outcome ----

SESSION_OUTCOMES = frozenset({"SUBMITTED", "WITHHELD", "ABSTAINED", "NO_SIGNAL", "UNSUCCESSFUL"})


class ManifestJournal:
    """Append-only. A manifest must be recorded strictly before its earliest entry; no overwrite, no edit."""

    def __init__(self) -> None:
        self._manifests: dict[str, DecisionManifest] = {}
        self._recorded_at: dict[str, datetime] = {}
        self._receipts: dict[str, Receipt] = {}
        self._sessions: dict[str, str] = {}

    def record(self, manifest: DecisionManifest, *, recorded_at_utc: datetime) -> str:
        recorded = _utc(recorded_at_utc, "recorded_at")
        if manifest.session_id in self._manifests:
            raise CustodyError("session already recorded: overwrite is forbidden")
        if recorded >= manifest.entry_utc:
            raise CustodyError("manifest recorded at or after its earliest entry time")
        if recorded < manifest.decision_utc:
            raise CustodyError("manifest recorded before its decision time")
        self._manifests[manifest.session_id] = manifest
        self._recorded_at[manifest.session_id] = recorded
        return manifest.sha256()

    def attach_receipt(self, session_id: str, receipt: Receipt) -> None:
        if session_id not in self._manifests:
            raise CustodyError("no manifest for session")
        if session_id in self._receipts:
            raise CustodyError("receipt already attached")
        self._receipts[session_id] = receipt

    def outcome(self, session_id: str, outcome: str) -> None:
        if outcome not in SESSION_OUTCOMES:
            raise CustodyError("unknown session outcome")
        if session_id in self._sessions:
            raise CustodyError("session outcome already recorded")
        self._sessions[session_id] = outcome

    def status(self, session_id: str, trust_roots: dict[tuple[str, str], TrustRoot]) -> CustodyStatus:
        m = self._manifests[session_id]
        return classify_custody(manifest_sha256=m.sha256(), decision_at_utc=m.decision_utc,
                                entry_earliest_at_utc=m.entry_utc, receipt=self._receipts.get(session_id),
                                trust_roots=trust_roots)

    def denominator(self, schedule_sessions: list[str]) -> dict[str, int]:
        """Every scheduled session counts, including zero-signal and unsuccessful ones."""
        counts: dict[str, int] = {o: 0 for o in sorted(SESSION_OUTCOMES)}
        counts["UNRECORDED"] = 0
        for sid in schedule_sessions:
            counts[self._sessions.get(sid, "UNRECORDED")] += 1
        counts["SCHEDULED"] = len(schedule_sessions)
        return counts

    def verified_session_ids(self, trust_roots: dict[tuple[str, str], TrustRoot]) -> set[str]:
        """Only sessions whose custody is VERIFIED count toward a formal forward claim (FE-0051 analogue)."""
        return {sid for sid in self._manifests
                if self.status(sid, trust_roots) is CustodyStatus.VERIFIED}

    def manifests(self) -> list[DecisionManifest]:
        return [self._manifests[k] for k in sorted(self._manifests)]


# ---- FE-0054 attestation bundle export and offline verification ----

def export_bundle(journal: ManifestJournal, schedule: CohortSchedule, out: Path,
                  *, sessions: list[str]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    rows = [json.loads(m.canonical().decode("utf-8")) | {"manifest_sha256": m.sha256(),
                                                          "recorded_at_utc": journal._recorded_at[m.session_id].isoformat()}
            for m in journal.manifests()]
    files["manifests.jsonl"] = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    files["schedule.json"] = json.dumps({"charter_sha256": schedule.charter_sha256,
                                         "cohorts": [[c.cohort_id, c.start, c.end] for c in schedule.cohorts],
                                         "schedule_sha256": schedule.sha256()}, sort_keys=True) + "\n"
    files["denominator.json"] = json.dumps(journal.denominator(sessions), sort_keys=True) + "\n"
    index = {}
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        index[name] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (out / "index.json").write_text(json.dumps(index, sort_keys=True, indent=1) + "\n", encoding="utf-8", newline="\n")
    return index


def verify_bundle(bundle: Path) -> list[str]:
    """Recompute every file digest and every manifest digest from the bytes on disk. Returns problems (empty = ok)."""
    problems = []
    index = json.loads((bundle / "index.json").read_text(encoding="utf-8"))
    for name, expected in sorted(index.items()):
        path = bundle / name
        if not path.exists():
            problems.append(f"missing {name}")
            continue
        text = path.read_text(encoding="utf-8")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != expected:
            problems.append(f"digest mismatch {name}")
    manifests = bundle / "manifests.jsonl"
    if manifests.exists():
        for line in manifests.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            digest = row.pop("manifest_sha256", None)
            row.pop("recorded_at_utc", None)
            if hashlib.sha256(_canon(row)).hexdigest() != digest:
                problems.append(f"manifest digest mismatch {row.get('session_id')}")
    return problems
