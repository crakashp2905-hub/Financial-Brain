"""Explicit classification of forward simulator inputs and execution assumptions."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class FidelityManifestError(ValueError):
    """The simulator fidelity manifest is incomplete or overstates its evidence."""


CLASSIFICATIONS = frozenset({"OBSERVED", "CALIBRATED", "CONSERVATIVE", "WHOLLY_SYNTHETIC"})
SCHEMA = "fb.simulator-fidelity-manifest.v1"


def build_simulator_fidelity_manifest(repository_root: Path) -> dict[str, Any]:
    """Build a reproducible, assumption-level manifest for the supported paper path."""
    root = Path(repository_root)
    entries = [
        {
            "id": "source_market_event",
            "classification": "OBSERVED",
            "applies_when": "A session carries a source-permitted MarketEvent with immutable payload evidence and event/receipt/availability clocks.",
            "evidence_sources": ["src/financial_brain/forward_edge/market_events.py",
                                "src/financial_brain/forward_edge/session_runner.py"],
            "limitations": ["Provider payload and clocks are preserved; this does not independently prove exchange-origin truth or provider completeness."],
        },
        {
            "id": "displayed_quote_and_depth",
            "classification": "OBSERVED",
            "applies_when": "An execution receipt cites the eligible observed quote and its displayed opposing levels.",
            "evidence_sources": ["src/financial_brain/forward_edge/execution_scenario.py",
                                "src/financial_brain/forward_edge/session_runner.py"],
            "limitations": ["Displayed liquidity can cancel or change before a real order reaches the exchange."],
        },
        {
            "id": "depth_matching_without_replenishment",
            "classification": "CONSERVATIVE",
            "applies_when": "The marketable limit simulator consumes only displayed, limit-feasible depth.",
            "evidence_sources": ["src/financial_brain/forward_edge/execution_scenario.py"],
            "limitations": ["Queue priority, replenishment and hidden liquidity are not modeled; a miss or partial fill is not an observed broker fill."],
        },
        {
            "id": "gap_and_ambiguous_intrabar_path",
            "classification": "CONSERVATIVE",
            "applies_when": "OHLC data cannot identify trigger order and the exit resolver applies adverse-first or unresolved treatment.",
            "evidence_sources": ["src/financial_brain/strategies/four_node/backtest.py"],
            "limitations": ["This is a deterministic adverse-path rule, not a calibrated probability of the intrabar path."],
        },
        {
            "id": "passive_queue_and_trade_through",
            "classification": "WHOLLY_SYNTHETIC",
            "applies_when": "A passive receipt is inferred from supplied post-eligibility trade-through prints.",
            "evidence_sources": ["src/financial_brain/forward_edge/execution_scenario.py",
                                "src/financial_brain/forward_edge/passive_queue.py"],
            "limitations": ["Queue position is unknown; trade-through simulation can be an optimistic upper bound and is not a brokerage execution."],
        },
        {
            "id": "latency_and_adverse_slippage_parameters",
            "classification": "WHOLLY_SYNTHETIC",
            "applies_when": "Caller-supplied latency or adverse-slippage parameters drive the paper fill scenario.",
            "evidence_sources": ["src/financial_brain/forward_edge/session_runner.py",
                                "src/financial_brain/forward_edge/simulator_invariants.py"],
            "limitations": ["Zero latency is tagged UNMODELED_ZERO_LATENCY; values are not calibrated to a verified broker-arrival sample."],
        },
        {
            "id": "configured_tariff_costs",
            "classification": "WHOLLY_SYNTHETIC",
            "applies_when": "A dated configured cost schedule is applied to simulated turnover.",
            "evidence_sources": ["src/financial_brain/forward_edge/cost_schedule.py",
                                "src/financial_brain/forward_edge/session_runner.py"],
            "limitations": ["Arithmetic is itemized and versioned; tariff authenticity, account-specific charges, taxes and actual exchange invoices require independent source verification."],
        },
        {
            "id": "historical_bar_execution_proxy",
            "classification": "CONSERVATIVE",
            "applies_when": "A replay uses bar-only data instead of quote/depth events.",
            "evidence_sources": ["src/financial_brain/forward_edge/execution.py"],
            "limitations": ["BAR_PROXY_SIM is not quote-level execution evidence and must remain separately reported."],
        },
        {
            "id": "paper_order_fill_and_brokerage_outcome",
            "classification": "WHOLLY_SYNTHETIC",
            "applies_when": "The ForwardSessionRunner creates a paper receipt from the local deterministic simulator.",
            "evidence_sources": ["src/financial_brain/forward_edge/session_runner.py",
                                "src/financial_brain/forward_edge/simulator_invariants.py"],
            "limitations": ["No broker order is submitted; every receipt states brokerage_execution_observed=false."],
        },
    ]
    calibration_register: list[dict[str, Any]] = []
    source_paths = sorted({relative for entry in entries for relative in entry["evidence_sources"]})
    source_hashes: dict[str, str] = {}
    for entry in entries:
        if entry.get("classification") not in CLASSIFICATIONS:
            raise FidelityManifestError(f"{entry.get('id')}: unknown fidelity classification")
        for relative in entry.get("evidence_sources", []):
            source_path = root / relative
            if not source_path.is_file():
                raise FidelityManifestError(f"{entry.get('id')}: evidence source does not exist: {relative}")
            # Git stores text sources with LF; canonicalize Windows worktree CRLF
            # so the published manifest reproduces identically on both CI OSes.
            source_bytes = source_path.read_bytes().replace(b"\r\n", b"\n")
            source_hashes[relative] = hashlib.sha256(source_bytes).hexdigest()
        if entry["classification"] == "CALIBRATED":
            raise FidelityManifestError("calibrated assumptions require an explicit calibration record")
    counts = {label: sum(row["classification"] == label for row in entries)
              for label in sorted(CLASSIFICATIONS)}
    body: dict[str, Any] = {
        "schema": SCHEMA,
        "scope": "Financial Brain ForwardSessionRunner paper/replay execution assumptions",
        "calibrated_assumptions": calibration_register,
        "calibrated_assumption_count": 0,
        "evidence_source_sha256": {path: source_hashes[path] for path in source_paths},
        "classification_counts": counts,
        "entries": entries,
        "global_limits": [
            "OBSERVED describes cited input evidence and does not imply complete or independently authenticated exchange data.",
            "No class of simulated paper fill is brokerage-executed evidence.",
            "Cost schedules, latency, slippage and fill probabilities remain uncalibrated unless a future record supplies held-out empirical support and source hashes.",
        ],
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    body["manifest_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return body


def verify_simulator_fidelity_manifest(path: Path, repository_root: Path) -> str:
    """Rebuild and compare a published manifest byte-for-byte."""
    actual = json.loads(Path(path).read_text(encoding="utf-8"))
    expected = build_simulator_fidelity_manifest(repository_root)
    if actual != expected:
        raise FidelityManifestError("published simulator fidelity manifest is stale or altered")
    return str(expected["manifest_sha256"])
