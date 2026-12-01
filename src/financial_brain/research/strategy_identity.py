"""Semantic, alias-independent identity for typed strategy programs."""
from __future__ import annotations

import hashlib
import json
import math

from financial_brain.research.strategy_grammar import (
    EventTrigger,
    StrategyGrammar,
    StrategyGrammarError,
)


def _number(value: float | int) -> float:
    normalized = float(value)
    if not math.isfinite(normalized):
        raise StrategyGrammarError("semantic identity cannot contain non-finite numbers")
    return 0.0 if normalized == 0 else normalized


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def semantic_strategy_body(grammar: StrategyGrammar) -> dict[str, object]:
    """Return canonical behavior identity, ignoring strategy/version and local node aliases.

    Unreferenced transforms and rationale text are dead declarations and do not change the
    trial identity. Transform dependencies are represented by recursive structural
    hashes, so declaration order and output aliases are immaterial.
    """
    if not isinstance(grammar, StrategyGrammar):
        raise StrategyGrammarError("semantic identity accepts only a typed StrategyGrammar")
    transforms = {row.output_id: row for row in grammar.feature_transforms}
    resolving: set[str] = set()
    nodes: dict[str, dict[str, object]] = {}
    cache: dict[str, str] = {}

    def raw_feature(feature_id: str) -> str:
        body: dict[str, object] = {"kind": "RAW_FEATURE", "feature": feature_id}
        digest = hashlib.sha256(_json(body).encode("utf-8")).hexdigest()
        nodes[digest] = body
        return digest

    def source_digest(feature_id: str) -> str:
        return resolve(feature_id) if feature_id in transforms else raw_feature(feature_id)

    def resolve(output_id: str) -> str:
        cached = cache.get(output_id)
        if cached is not None:
            return cached
        if output_id in resolving:
            raise StrategyGrammarError("semantic identity cannot include cyclic transform dependencies")
        transform = transforms.get(output_id)
        if transform is None:
            raise StrategyGrammarError(f"semantic identity references unknown transform {output_id!r}")
        resolving.add(output_id)
        if transform.kind.value == "IDENTITY" and not transform.parameters:
            digest = source_digest(transform.source_feature)
            cache[output_id] = digest
            resolving.remove(output_id)
            return digest
        kind = transform.kind.value
        lookback = transform.lookback_bars
        source_id = transform.source_feature
        if kind == "LAG" and not transform.parameters:
            flattened: set[str] = set()
            while source_id in transforms:
                if source_id in resolving or source_id in flattened:
                    raise StrategyGrammarError("semantic identity cannot include cyclic transform dependencies")
                flattened.add(source_id)
                previous = transforms[source_id]
                if previous.kind.value != "LAG" or previous.parameters:
                    break
                lookback += previous.lookback_bars
                source_id = previous.source_feature
        parameters = sorted(
            ((name, _number(value)) for name, value in transform.parameters),
            key=lambda pair: (pair[0], pair[1]),
        )
        body: dict[str, object] = {
            "kind": kind,
            "source_sha256": source_digest(source_id),
            "lookback_bars": lookback,
            "parameters": [[name, value] for name, value in parameters],
        }
        digest = hashlib.sha256(_json(body).encode("utf-8")).hexdigest()
        nodes[digest] = body
        cache[output_id] = digest
        resolving.remove(output_id)
        return digest

    def trigger_body(trigger: EventTrigger) -> dict[str, object]:
        return {
            "feature_sha256": resolve(trigger.feature_id),
            "comparison": trigger.comparison.value,
            "threshold": _number(trigger.threshold),
            "lookback_bars": trigger.lookback_bars,
        }

    return {
        "schema": "fb.strategy_trial_identity.v1",
        "instrument_scope": {
            "venues": sorted(grammar.instrument_scope.venues),
            "asset_classes": sorted(value.value for value in grammar.instrument_scope.asset_classes),
            "instrument_ids": sorted(grammar.instrument_scope.instrument_ids),
        },
        "lookback_bars": grammar.lookback_bars,
        "forecast_horizon_bars": grammar.forecast_horizon_bars,
        "event_trigger": trigger_body(grammar.event_trigger),
        "entry": {
            "trigger": trigger_body(grammar.entry.trigger),
            "order_action": grammar.entry.order_action.value,
        },
        "exit": {
            "trigger": trigger_body(grammar.exit.trigger),
            "max_holding_bars": grammar.exit.max_holding_bars,
            "order_action": grammar.exit.order_action.value,
        },
        "allowed_order_actions": sorted(action.value for action in grammar.allowed_order_actions),
        "transform_nodes": [
            {"sha256": digest, "body": nodes[digest]} for digest in sorted(nodes)
        ],
    }


def semantic_strategy_json(grammar: StrategyGrammar) -> str:
    return _json(semantic_strategy_body(grammar))


def semantic_strategy_sha256(grammar: StrategyGrammar) -> str:
    """Return the trial identity shared by semantically equivalent strategy graphs."""
    return hashlib.sha256(semantic_strategy_json(grammar).encode("utf-8")).hexdigest()


__all__ = ["semantic_strategy_body", "semantic_strategy_json", "semantic_strategy_sha256"]
