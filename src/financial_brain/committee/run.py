"""Investment committee (C16) on the tiered-model router - TradingAgents, made cheap.

TradingAgents (Tauric Research, Apache-2.0) runs analysts -> bull/bear debate -> trader
-> risk review with a frontier LLM in every seat. Here the seats are filled by cost:

1. **Dossier** (Tier 0) - facts only, each a cited ledger claim (``dossier.py``).
2. **Analysts** (local model, typed) - price, filings and governance analysts each see
   only their slice of the dossier and return bullish / bearish / neutral with a
   probability. This stance task is *not yet benchmarked*; stances are advisory inputs
   and are recorded as such.
3. **Debate** (local model, structured) - a bull and a bear each give up to three points,
   every point citing dossier fact ids. A point citing an id the dossier does not hold is
   dropped: the committee cannot invent evidence.
4. **Chair** (deterministic by default) - weighs the stances, refuses BUY when the
   constitution would, and drafts a Decision (``decisions/record.py``, state DRAFT,
   author ``agent:committee``) whose supporting and contrary evidence are the bull's and
   bear's cited facts. A frontier chair may later rewrite the thesis *text* when the owner
   enables cloud calls; the evidence ids and the action stay deterministic.

Nothing here approves anything: the lifecycle's rules (both sides, point-in-time
evidence, constitution at risk review, human approval) still apply to the draft.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from ..decisions import expected_value as ev
from ..decisions import record as dr
from ..features import analogues as an
from ..llm import backends, system1
from ..security import untrusted
from . import dossier as dz

MODEL = "llama3.1:8b"           # best measured local model on filing sentiment (F1 0.82)
STANCES = ["bullish", "bearish", "neutral"]
ANALYSTS = {"price": {"price", "market"}, "filings": {"filing"},
            "governance": {"governance", "constitution"}}
POINTS_SCHEMA = {"type": "object", "properties": {"points": {"type": "array", "maxItems": 3,
                 "items": {"type": "object", "properties": {
                     "claim": {"type": "string"},
                     "fact_ids": {"type": "array", "items": {"type": "string"}}},
                     "required": ["claim", "fact_ids"]}}}, "required": ["points"]}


@dataclass
class Result:
    isin: str
    world_state_version: str
    stances: dict = field(default_factory=dict)
    bull: list = field(default_factory=list)
    bear: list = field(default_factory=list)
    dropped_points: int = 0
    action: str = "WATCH"
    decision_id: str | None = None
    model: str = MODEL


def analyse(doss: dz.Dossier, role: str, kinds: set[str], model: str,
            decide=system1.ollama_decide) -> dict:
    facts = doss.render(kinds)
    if not facts:
        return {"stance": "neutral", "confidence": 0.0, "note": "no facts in this slice"}
    d = decide(model, f"You are the {role} analyst on an investment committee for an "
               f"Indian listed company ({doss.company}). From these facts only, is the "
               f"{role} picture for a long-term shareholder bullish, bearish or neutral?",
               facts, STANCES)
    return {"stance": d.label, "confidence": round(d.confidence, 4)}


def argue(doss: dz.Dossier, side: str, model: str, generate=backends.ollama) -> tuple[list, int]:
    # This path calls a free-form JSON backend directly rather than the typed model
    # router. Dossier facts can include external filing/news text, so reject hostile
    # material before it reaches the debate model.
    facts = untrusted.require_safe(doss.render(), source="committee dossier")
    c = generate(model, "You argue one side of an investment committee debate. Use only "
                 "the facts given; cite each point with the fact ids in square brackets "
                 "exactly as shown. Return JSON.",
                 f"Company: {doss.company}\nFacts:\n{facts}\n\nGive up to three "
                 f"{'reasons to BUY' if side == 'bull' else 'reasons NOT to buy'}, each "
                 "citing the fact ids that support it.", schema=POINTS_SCHEMA,
                 max_tokens=500)
    points = (c.parsed or {}).get("points", []) if c.parsed else []
    valid, dropped = [], 0
    for p in points:
        ids = [i.strip("[] ") for i in p.get("fact_ids", [])]
        ids = [i for i in ids if i in doss.ids()]
        if ids and p.get("claim"):
            valid.append({"claim": p["claim"][:300], "fact_ids": ids})
        else:
            dropped += 1
    return valid, dropped


def chair(doss: dz.Dossier, res: Result, constitution_ok: bool) -> str:
    score = sum((1 if s["stance"] == "bullish" else -1 if s["stance"] == "bearish" else 0)
                * s["confidence"] for s in res.stances.values())
    if score <= -0.5:
        return "AVOID"
    if score >= 0.5 and res.bull and res.bear and constitution_ok:
        return "BUY"
    return "WATCH"


def convene(con, isin: str, world_state_version: str, *, model: str = MODEL,
            constitution: dict | None = None, decide=system1.ollama_decide,
            generate=backends.ollama) -> Result:
    doss = dz.build(con, isin, world_state_version, constitution=constitution)
    res = Result(isin, world_state_version, model=model)
    for role, kinds in ANALYSTS.items():
        res.stances[role] = analyse(doss, role, kinds, model, decide)
    res.bull, d1 = argue(doss, "bull", model, generate)
    res.bear, d2 = argue(doss, "bear", model, generate)
    res.dropped_points = d1 + d2
    const_fact = next((f for f in doss.facts if f.kind == "constitution"), None)
    ok = bool(const_fact and const_fact.text.startswith("a BUY would pass"))
    res.action = chair(doss, res, ok)
    if res.bull and res.bear:
        checks = _checks(con, isin, doss)
        scenarios, sizing = _arithmetic(con, doss, checks) if res.action == "BUY" else ({}, {})
        sup = list(dict.fromkeys(i for p in res.bull for i in p["fact_ids"]))
        con_ = list(dict.fromkeys(i for p in res.bear for i in p["fact_ids"]))
        res.decision_id = dr.draft(con, dr.Decision(
            isin=isin, action=res.action, horizon_days=90,
            thesis=res.bull[0]["claim"] if res.action == "BUY" else
            f"{res.action}: " + (res.bear[0]["claim"] if res.action == "AVOID"
                                 else "evidence is mixed"),
            world_state_version=world_state_version, supporting_evidence=sup,
            contrary_evidence=con_, primary_uncertainty=res.bear[0]["claim"],
            invalidation_conditions=[f"if: {p['claim']}" for p in res.bear],
            invalidation_checks=checks,
            scenarios=scenarios, sizing=sizing,
            author="agent:committee"))
    con.execute("""INSERT INTO committee_runs (isin, world_state_version, model, result,
                   decision_id, run_at) VALUES (?,?,?,?,?,?)""",
                [isin, world_state_version, model, json.dumps(asdict(res)),
                 res.decision_id, datetime.now(timezone.utc)])
    return res


STOP_LOSS = 0.15            # a thesis that has lost this much has to be re-argued
EVENT_WINDOW_DAYS = 90      # the dossier's filing window: an older event is not this thesis
RED_FLAGS = ["INSOLVENCY", "AUDITOR_RESIGNATION", "PROMOTER_PLEDGE", "LEGAL_REGULATORY"]


def _checks(con, isin: str, doss) -> list[dict]:
    """Typed invalidation conditions a monitor can actually evaluate.

    The bear case is prose, and prose cannot be re-checked nightly. These three can be,
    and they are the ones that matter for a long thesis: it fell far from where we
    bought, a red-flag filing appeared, or a filing read adverse after the fact.
    """
    row = con.execute("""SELECT close_price FROM eod_prices WHERE isin = ?
                         AND business_date <= ? AND close_price IS NOT NULL
                         ORDER BY business_date DESC LIMIT 1""",
                      [isin, doss.as_of.date() if hasattr(doss.as_of, "date") else doss.as_of]
                      ).fetchone()
    checks: list[dict] = [{"check": "event_of_type", "types": RED_FLAGS},
                          {"check": "adverse_tone"}]
    if row and row[0]:
        ref = float(row[0])
        checks.insert(0, {"check": "drawdown_from", "reference": round(ref, 2),
                          "pct": STOP_LOSS})
    return checks


def _arithmetic(con, doss, checks: list[dict]) -> tuple[dict, dict]:
    """The two numbers the committee used to leave blank: a distribution, and a size.

    Scoring its own record showed the committee at **0% on arithmetic and 30% on sizing**
    across 25 closed trades - it argued both sides well, named what would prove it wrong,
    and then bought a flat 3% of the book with nothing behind the figure. Both gaps are
    closed from things already on the table rather than from a model's opinion:

    * the **distribution** is what followed this event type historically, point in time
      (``features/analogues``). No comparable history means no scenarios, which fails the
      risk review's arithmetic and becomes a NO TRADE - the right default;
    * the **size** is set by the distance to the drawdown check that is already the
      thesis's invalidation, so the position loses the risk budget exactly when the
      thesis is declared wrong.
    """
    as_of = doss.as_of.date() if hasattr(doss.as_of, "date") else doss.as_of
    # The event has to be a *live* one. A high-materiality filing from three years ago
    # says nothing about today's thesis, and borrowing its distribution would be the
    # same mistake as borrowing a stale calibration.
    row = con.execute("""SELECT event_type FROM announcements
                         WHERE isin = ? AND event_type IS NOT NULL
                           AND materiality = 'high'
                           AND business_date <= ?
                           AND business_date >= ? - INTERVAL (?) DAY
                         ORDER BY business_date DESC LIMIT 1""",
                      [doss.isin, as_of, as_of, EVENT_WINDOW_DAYS]).fetchone()
    scenarios = (an.cached(con, row[0], as_of, build=False) if row else None) or {}

    sizing: dict = {}
    draw = next((c for c in checks if c.get("check") == "drawdown_from"), None)
    if draw:
        entry = float(draw["reference"])
        sizing = {"entry": round(entry, 2),
                  "invalidation": round(entry * (1 - float(draw["pct"])), 2),
                  "risk_budget": ev.DEFAULT_RISK_BUDGET,
                  "basis": "distance to the drawdown invalidation, not a flat weight"}
    if scenarios:
        sizing["analogue"] = {"event_type": row[0], "as_of": str(as_of)}
    return scenarios, sizing
