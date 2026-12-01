"""Run the intraday paper engine through a trading day - live from Kite quotes, or as a replay of a past day's
minute candles - and keep the evidence.

    live     polls Kite's read-only quote endpoint every ``POLL_SECONDS`` from 09:15 to 15:30 IST, sets the
             opening range from the quote's own day high and low at 09:30, feeds every polled price to the
             engine, attempts to flatten at 15:15 and writes the day's report. Exits on its own on a holiday (no trade
             printed today by 09:25) and if the Kite session is missing or expires.
    replay   the same engine fed a past day's exact one-minute candles (open, then the bar's extremes in
             the order its direction implies, then the close). Labelled ``replay`` everywhere: it uses rules
             fixed in advance, but it is not the same evidence as a decision taken before the price existed.

Everything is written to ``data/paper_live.duckdb`` - its own file, so a day-long run never locks the research
database - as each trade opens and closes, so a crash loses nothing. There is no order code here and no path
to a broker: the only Kite calls are quotes and candles.
"""
from __future__ import annotations

import json
import hashlib
import inspect
import logging
import marshal
import re
import time as _time
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from . import board as BD
from . import intraday as I
from .capabilities import PaperCapability, require as require_paper_capability
from .capability_admission import (
    DataRequirement,
    InstrumentCapabilityEvidence,
    evaluate_paper_admission,
)
from ..costs.calculator import bucket_for

IST = timezone(timedelta(hours=5, minutes=30))
POLL_SECONDS = 20
LEDGER = Path("data") / "paper_live.duckdb"
REPORTS = Path("data") / "paper_reports"
UNIVERSE_SIZE = 200
OPEN, CLOSE = time(9, 15), time(15, 30)
HOLIDAY_CHECK = time(9, 25)

#: What the pre-registered backtest said each strategy should earn, net, per trade (bp of notional). Live and
#: replay results are compared to these; a strategy is not "learned" from noise, it is checked against them.
BACKTEST_NET_BP = {"ORB": -18.0, "GAP": None}

log = logging.getLogger("paper_intraday")

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    trade_id VARCHAR, mode VARCHAR, version VARCHAR, day VARCHAR, strategy VARCHAR, symbol VARCHAR, side VARCHAR,
    qty INTEGER, entry_ts VARCHAR, entry_px DOUBLE, stop DOUBLE, target DOUBLE, exit_ts VARCHAR, exit_px DOUBLE,
    exit_reason VARCHAR, gross_pnl DOUBLE, costs DOUBLE, net_pnl DOUBLE, r_multiple DOUBLE, bucket VARCHAR,
    PRIMARY KEY (trade_id, mode));
CREATE TABLE IF NOT EXISTS runs (day VARCHAR, mode VARCHAR, version VARCHAR, started VARCHAR, finished VARCHAR,
    status VARCHAR, symbols INTEGER, polls INTEGER, note VARCHAR, PRIMARY KEY (day, mode));
"""


EXTRA_COLUMNS = (("entry_decision_px", "DOUBLE"), ("exit_decision_px", "DOUBLE"), ("spread_bp", "DOUBLE"),
                 ("shortfall_bp", "DOUBLE"), ("mkt_ret", "DOUBLE"), ("daily_up", "BOOLEAN"), ("gap", "DOUBLE"),
                 ("or_width", "DOUBLE"), ("entry_minute", "INTEGER"), ("entry_vwap", "DOUBLE"), ("exit_vwap", "DOUBLE"),
                  ("entry_walk_bp", "DOUBLE"), ("entry_price_basis", "VARCHAR"), ("exit_price_basis", "VARCHAR"))


def cohort_path(base: Path, cohort: str | None, strategies, rules: dict[str, I.StrategyRule] | None) -> tuple[Path, str]:
    """Keep strategy variants in separate ledgers instead of overwriting `(day, mode)`.

    The digest identifies the declared rule versions and strategy selection. A
    changed implementation must receive a new declared version by the caller.
    """
    selected = tuple(strategies)
    extra = rules or {}
    if extra and (not cohort or any(extra[k].version == "unversioned" for k in extra)):
        raise ValueError("custom paper rules require a cohort name and explicit rule versions")
    if cohort is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", cohort):
        raise ValueError("invalid paper cohort name")
    unknown = set(selected) - set(I.STRATEGIES) - set(extra)
    if unknown:
        raise ValueError(f"unregistered paper strategies: {', '.join(sorted(unknown))}")
    manifest = {"engine": I.VERSION, "strategies": selected,
                "rules": {k: extra[k].version for k in sorted(extra)}}
    fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:12]
    if cohort is None:
        return base, fingerprint
    return base.with_name(f"{base.stem}-{cohort}-{fingerprint}{base.suffix}"), fingerprint


def _intraday_capability_requirements(strategies, rules) -> tuple[PaperCapability, ...]:
    result = []
    for strategy in strategies:
        name = str(strategy)
        upper = name.upper()
        if upper == "ORB":
            result.append(require_paper_capability("intraday_orb"))
        elif upper == "GAP":
            result.append(require_paper_capability("intraday_gap"))
        else:
            capability = require_paper_capability("intraday_custom_rules")
            rule = (rules or {}).get(name)
            required = set(capability.requires)
            if rule is not None:
                required.update(rule.requires)
            result.append(replace(capability, requires=tuple(sorted(required))))
    return tuple(result)


def live_operational_context(*, day: str, n: int, poll: int, strategies, rules,
                             cohort: str | None, permission, symbols: list[str],
                             ledger_path: Path,
                             capability_evidence: tuple[InstrumentCapabilityEvidence, ...] = ()) -> dict[str, str]:
    """Build exact source/config digests required by the legacy live-paper approval plan."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or type(n) is not int or n < 1 \
            or type(poll) is not int or poll < 1:
        raise ValueError("live paper day, universe size, and poll interval are invalid")
    rule_body = {}
    for name, rule in sorted((rules or {}).items()):
        code = getattr(rule.signal, "__code__", None)
        if code is None:
            try:
                code_bytes = inspect.getsource(rule.signal).encode("utf-8")
            except (OSError, TypeError) as exc:
                raise ValueError(f"custom paper rule {name} has no hashable implementation") from exc
        else:
            code_bytes = marshal.dumps(code)
        rule_body[name] = {"version": rule.version, "code_sha256": hashlib.sha256(code_bytes).hexdigest(),
                           "requires": list(rule.requires)}
    engine_code = Path(I.__file__).read_bytes()
    runner_code = Path(__file__).read_bytes()
    strategy_payload = {"engine_version": I.VERSION, "engine_source_sha256": hashlib.sha256(engine_code).hexdigest(),
                        "strategies": list(strategies), "custom_rules": rule_body}
    strategy_sha256 = hashlib.sha256(json.dumps(
        strategy_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()
    permission_body = {
        "source_id": permission.source_id,
        "use": permission.use.value,
        "status": permission.status.value,
        "effective_from": permission.effective_from.isoformat() if permission.effective_from else None,
        "effective_through": permission.effective_through.isoformat() if permission.effective_through else None,
        "evidence_ref": permission.evidence_ref,
        "reviewer": permission.reviewer,
    }
    universe_sha256 = hashlib.sha256(json.dumps(sorted(set(symbols)), separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8")).hexdigest()
    capability_body = sorted((row.as_dict() for row in capability_evidence),
                             key=lambda row: (row["instrument_id"], row["capability"], row["source_id"]))
    capability_evidence_sha256 = hashlib.sha256(json.dumps(
        capability_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()
    config_body = {
        "schema": "fb.legacy_intraday_live_config.v1", "day": day, "n": n, "poll_seconds": poll,
        "cohort": cohort, "cohort_fingerprint": cohort_path(ledger_path, cohort, strategies, rules)[1],
        "strategy_sha256": strategy_sha256, "runner_source_sha256": hashlib.sha256(runner_code).hexdigest(),
        "universe_sha256": universe_sha256, "data_permission": permission_body,
        "instrument_capability_evidence_sha256": capability_evidence_sha256,
        "cost_model": I.CostModel().as_dict(), "require_observed_quote": True,
        "engine_account_default_inr": I.ACCOUNT_INR, "engine_risk_default_fraction": I.RISK_PER_TRADE,
        "engine_max_weight": I.MAX_WEIGHT, "engine_max_gross": I.MAX_GROSS,
    }
    config_sha256 = hashlib.sha256(json.dumps(
        config_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()
    session_id = f"legacy-intraday-live:{day}:{config_body['cohort_fingerprint']}"
    return {"session_id": session_id, "run_config_sha256": config_sha256,
            "strategy_sha256": strategy_sha256, "universe_sha256": universe_sha256,
            "instrument_capability_evidence_sha256": capability_evidence_sha256}


def _authorize_legacy_live(plan, *, expected: dict[str, str], approval_path: Path | None,
                           actor_keys, now: datetime) -> dict[str, str] | None:
    from ..forward_edge.approvals import ApprovalReceiptStore
    from ..forward_edge.operational_authorization import (
        OperationalAuthorizationError, PaperOperationalPlan, authorize_paper_session,
    )

    if not isinstance(plan, PaperOperationalPlan) or approval_path is None or not actor_keys:
        return None
    plan_bindings = ("session_id", "run_config_sha256", "strategy_sha256")
    if any(getattr(plan, key) != expected.get(key) for key in plan_bindings):
        return None
    if plan.capital_source_kind != "PAPER_LEDGER":
        return None
    if plan.session_start_utc.astimezone(IST).date().isoformat() != now.astimezone(IST).date().isoformat():
        return None
    if plan.session_end_utc.astimezone(IST).date().isoformat() != now.astimezone(IST).date().isoformat():
        return None
    if (plan.session_start_utc.astimezone(IST).time().replace(tzinfo=None) != OPEN
            or plan.session_end_utc.astimezone(IST).time().replace(tzinfo=None) != CLOSE):
        return None
    store = ApprovalReceiptStore(approval_path, trusted_actor_keys=actor_keys)
    try:
        result = authorize_paper_session(plan, approvals=store, now=now)
    except OperationalAuthorizationError:
        return None
    finally:
        store.close()
    if not result.authorized:
        return None
    return {"plan_id": plan.plan_id, "scope_sha256": result.scope_sha256,
            "approval_actor_id": result.actor_id or "", "approval_expires_at_utc": result.approval_expires_at_utc or "",
            "capital_source_sha256": result.capital_source_sha256}


def apply_champion_financial_breach(governance, *, plan_id: str, trigger: str,
                                    snapshot: dict, data_permission_sha256: str,
                                    now: datetime):
    """Persist a loss/drawdown breach from the live paper engine into champion SAFE_HOLD."""
    from ..forward_edge.champion_governance import (
        ChampionGovernanceError,
        FinancialSafetySnapshot,
    )

    if trigger not in {"DAILY_LOSS_LIMIT", "DRAWDOWN_LIMIT"}:
        raise ValueError("unsupported paper financial safety trigger")
    if not isinstance(snapshot, dict) or snapshot.get("marks_complete") is not True:
        raise ValueError("financial rollback requires a complete marked paper-account snapshot")
    if (not isinstance(data_permission_sha256, str) or len(data_permission_sha256) != 64
            or any(char not in "0123456789abcdef" for char in data_permission_sha256)):
        raise ValueError("financial rollback requires a bound data-permission digest")
    try:
        snapshot_digest = hashlib.sha256(json.dumps({
            "engine_snapshot_sha256": snapshot["snapshot_sha256"],
            "data_permission_sha256": data_permission_sha256,
        }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        evidence = FinancialSafetySnapshot(
            snapshot_sha256=snapshot_digest,
            session_net_pnl_inr=float(snapshot["session_net_pnl_inr"]),
            session_loss_limit_inr=float(snapshot["daily_loss_limit_inr"]),
            peak_to_valley_drawdown_inr=float(snapshot["peak_to_valley_drawdown_inr"]),
            drawdown_limit_inr=float(snapshot["drawdown_limit_inr"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("paper financial safety snapshot is malformed") from exc
    if evidence.breach_trigger != trigger:
        raise ValueError("paper financial safety snapshot does not prove its trigger")
    transition_id = "paper-financial-breach-" + hashlib.sha256(
        f"{plan_id}|{trigger}|{evidence.snapshot_sha256}".encode("utf-8")).hexdigest()[:32]
    for event in governance.events():
        if event.get("transition_id") == transition_id:
            if (event.get("trigger") != trigger
                    or event.get("evidence_manifest_sha256") != evidence.snapshot_sha256):
                raise ChampionGovernanceError("financial rollback transition ID conflicts with prior evidence")
            return governance.state()
    return governance.automatic_rollback(
        transition_id=transition_id, trigger=trigger, now=now,
        active_order_count=0, unknown_order_count=0, financial_snapshot=evidence)


def apply_champion_operational_breach(governance, *, plan_id: str, trigger: str,
                                      evidence_sha256: str, now: datetime):
    """Persist an operational hard-stop, such as repeated Kite quote failures, in SAFE_HOLD."""
    from ..forward_edge.champion_governance import ChampionGovernanceError

    if trigger not in {"DRIFT", "OUTAGE", "ACCOUNTING_MISMATCH", "MANUAL_PAUSE"}:
        raise ValueError("unsupported paper operational safety trigger")
    if (not isinstance(evidence_sha256, str) or len(evidence_sha256) != 64
            or any(char not in "0123456789abcdef" for char in evidence_sha256)):
        raise ValueError("operational rollback requires a lowercase evidence SHA-256")
    transition_id = "paper-operational-breach-" + hashlib.sha256(
        f"{plan_id}|{trigger}|{evidence_sha256}".encode("utf-8")).hexdigest()[:32]
    for event in governance.events():
        if event.get("transition_id") == transition_id:
            if (event.get("trigger") != trigger
                    or event.get("evidence_manifest_sha256") != evidence_sha256):
                raise ChampionGovernanceError("operational rollback transition ID conflicts with prior evidence")
            return governance.state()
    return governance.automatic_rollback(
        transition_id=transition_id, trigger=trigger, now=now,
        active_order_count=0, unknown_order_count=0,
        evidence_manifest_sha256=evidence_sha256)


def _data_permission_digest(permission) -> str:
    permission_body = {
        "source_id": permission.source_id, "use": permission.use.value,
        "status": permission.status.value,
        "effective_from": permission.effective_from.isoformat() if permission.effective_from else None,
        "effective_through": permission.effective_through.isoformat()
            if permission.effective_through else None,
        "evidence_ref": permission.evidence_ref, "reviewer": permission.reviewer,
    }
    return hashlib.sha256(json.dumps(
        permission_body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def ledger(path: Path = LEDGER):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    for name, typ in EXTRA_COLUMNS:                     # added after the first live day; old rows read NULL
        con.execute(f"ALTER TABLE trades ADD COLUMN IF NOT EXISTS {name} {typ}")
    return con


def daily_up(before: date, *, research_path: Path | None = None) -> bool | None:
    """Nifty 500 above its 20-session average at the last close before ``before`` - context only."""
    try:
        con = duckdb.connect(str(research_path or Path("data/financial_brain.duckdb")), read_only=True)
    except Exception:                                   # noqa: BLE001 - a locked research DB leaves it unknown
        return None
    try:
        rows = con.execute("""SELECT close_level FROM index_levels_canonical
                              WHERE index_name = 'Nifty 500' AND variant = 'PRICE' AND business_date < ?
                              ORDER BY business_date DESC LIMIT 20""", [before]).fetchall()
    except duckdb.Error:
        return None
    finally:
        con.close()
    if len(rows) < 20:
        return None
    return bool(rows[0][0] > sum(r[0] for r in rows) / 20)


def save(con, t: I.Trade, mode: str) -> None:
    con.execute("""INSERT OR REPLACE INTO trades (trade_id, mode, version, day, strategy, symbol, side, qty, entry_ts,
                   entry_px, stop, target, exit_ts, exit_px, exit_reason, gross_pnl, costs, net_pnl, r_multiple, bucket,
                   entry_decision_px, exit_decision_px, spread_bp, shortfall_bp, mkt_ret, daily_up, gap, or_width,
                   entry_minute, entry_vwap, exit_vwap, entry_walk_bp, entry_price_basis, exit_price_basis)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [t.trade_id, mode, t.version, t.day, t.strategy, t.symbol, t.side, t.qty, t.entry_ts, t.entry_px,
                 t.stop, t.target, t.exit_ts, t.exit_px, t.exit_reason, t.gross_pnl, t.costs, t.net_pnl,
                 t.r_multiple, t.bucket, t.entry_decision_px, t.exit_decision_px, t.spread_bp, t.shortfall_bp,
                 t.mkt_ret, t.daily_up, t.gap, t.or_width, t.entry_minute, t.entry_vwap, t.exit_vwap,
                 t.entry_walk_bp, t.entry_price_basis, t.exit_price_basis])


def record_run(con, day: str, mode: str, **kw) -> None:
    con.execute("""INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?)""",
                [day, mode, kw.get("version", I.VERSION), kw.get("started"), kw.get("finished"), kw.get("status"),
                 kw.get("symbols", 0), kw.get("polls", 0), kw.get("note")])


def daily_view(before: date | None = None, *, research_path: Path | None = None):
    """Every scanner's opportunities at the latest feature date (strictly before ``before`` when given, so a
    replayed day's board sees only what was known that morning), reduced to each name's best, from the research
    database read briefly. Returns (board frame, as_of, research connection); Nones if it cannot be read - the
    board is then skipped, not faked."""
    from ..opportunity import scanners as S
    try:
        rcon = duckdb.connect(str(research_path or Path("data/financial_brain.duckdb")), read_only=True)
    except Exception as e:                              # noqa: BLE001 - a locked research DB skips the board
        log.warning("daily view unavailable: %s", str(e)[:120])
        return None, None, None
    try:
        row = (rcon.execute("SELECT MAX(business_date) FROM features WHERE business_date < ?", [before]).fetchone()
               if before else rcon.execute("SELECT MAX(business_date) FROM features").fetchone())
        asof = row[0] if row else None
        if asof is None:
            log.info("daily view skipped: no eligible feature date")
            rcon.close()
            return None, None, None
        cs = S.cross_section(rcon, asof)
        events = {r[0] for r in rcon.execute("""
            SELECT DISTINCT l.lineage FROM announcements a JOIN security_lineage l ON l.isin = a.isin
            WHERE a.business_date BETWEEN ?::DATE - INTERVAL 1 DAY AND ? AND a.materiality <> 'LOW'""",
                                             [asof, asof]).fetchall()}
        opps = S.scan(cs, asof, events=events)
        best = S.best_per_name(opps)
        frame = pd.DataFrame({"ticker": best["ticker"], "z": best["features"].map(lambda f: f.get("z", 0.0)),
                              "alpha": best["expected_return"], "cost": best["cost"], "net": best["expected_net"],
                              "vol_60": best["features"].map(lambda f: f.get("vol_60")), "adv20": best["liquidity"],
                              "type": best["type"], "horizon": best["horizon"], "evidence": best["evidence"]})
        frame.attrs["opportunities"] = opps
        return frame, asof, rcon
    except Exception as e:                              # noqa: BLE001
        log.warning("daily view failed: %s", str(e)[:160])
        rcon.close()
        return None, None, None


def _has_board(con) -> bool:
    return bool(con.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'board'").fetchone()[0])


def post_board(con, day: str, mode: str, quotes: dict, daily, asof) -> str | None:
    if daily is None:
        return None
    try:
        b = BD.build(quotes, daily, features_as_of=asof)
    except BD.BoardError as e:
        log.warning("no board: %s", e)
        return None
    BD.save(con, b, day, mode)
    REPORTS.mkdir(parents=True, exist_ok=True)
    text = BD.render(b, day)
    (REPORTS / f"{day}-board-{mode}.md").write_text(text, encoding="utf-8")
    return text


def universe(n: int = UNIVERSE_SIZE, *, research_path: Path | None = None) -> list[dict]:
    """The n most liquid NSE names by recent turnover, from the research database, read-only and briefly."""
    from ..ingest import kite_minute as KM
    con = duckdb.connect(str(research_path or Path("data/financial_brain.duckdb")), read_only=True)
    try:
        return KM.liquid_universe(con, n)
    finally:
        con.close()


# --------------------------------------------------------------------------- live
LATE_START = time(9, 32)


def opening_from_candles(symbols, day: date, *, candles_fn, token_fn) -> dict[str, tuple]:
    """The exact 09:15-09:29 open, high and low from minute candles - for a run that starts after 09:30, when the
    quote's day high and low already include later trading and would be the wrong range."""
    out = {}
    for sym in symbols:
        tok = token_fn(sym)
        if tok is None:
            continue
        bars = candles_fn(tok, datetime.combine(day, time(9, 15)), datetime.combine(day, time(9, 29)), interval="minute")
        rng = [b for b in bars if b["ts"][11:16] < "09:30"]
        if len(rng) >= 10:
            out[sym] = (float(rng[0]["open"]), max(float(b["high"]) for b in rng), min(float(b["low"]) for b in rng))
    return out


def run_live(*, n: int = UNIVERSE_SIZE, poll: int = POLL_SECONDS, quote_fn=None, now_fn=None,
             sleep_fn=_time.sleep, path: Path = LEDGER, max_failures: int = 90, candles_fn=None,
             token_fn=None, daily_fn=None, strategies=I.STRATEGIES,
             rules: dict[str, I.StrategyRule] | None = None, cohort: str | None = None,
             clock=None, data_permission=None, operational_plan=None,
             instrument_capability_evidence=None,
             operational_approval_path: Path | None = None, operational_actor_keys=None,
             champion_governance_store=None) -> dict:
    from ..providers import kite_data as kd
    from ..forward_edge.clock import ClockProvider, SystemClock
    from ..forward_edge.data_permissions import DataPermission, DataUse
    from ..forward_edge.operational_authorization import OperationalAuthorizationError, PaperOperationalPlan

    if clock is not None and now_fn is not None:
        raise ValueError("pass either clock or legacy now_fn, not both")
    clock_provider: ClockProvider = clock or SystemClock()
    quote_fn = quote_fn or kd.quote
    now_fn = now_fn or (lambda: clock_provider.now().astimezone(IST))
    now = now_fn()
    day = now.date().isoformat()
    if now.time() > CLOSE or now.weekday() >= 5:
        return {"day": day, "status": "not_a_session", "why": "after the close or a weekend: nothing recorded"}
    try:
        permission = (DataPermission.from_dict(data_permission) if isinstance(data_permission, dict)
                      else data_permission)
    except (KeyError, TypeError, ValueError) as exc:
        return {"day": day, "status": "rights_blocked", "reason": f"invalid data permission: {exc}",
                "quote_requests": 0, "broker_orders": False}
    if (not isinstance(permission, DataPermission)
            or not permission.allows(source_id="KITE_CONNECT_READ_ONLY",
                                     use=DataUse.PAPER_SIMULATION, on=now.date())):
        return {"day": day, "status": "rights_blocked",
                "reason": "a current KITE_CONNECT_READ_ONLY PAPER_SIMULATION permission is required",
                "quote_requests": 0, "broker_orders": False}
    if champion_governance_store is not None:
        try:
            champion_governance_store.state()
        except Exception as exc:  # noqa: BLE001 - unverified governance means no paper run starts
            return {"day": day, "status": "champion_governance_blocked", "reason": str(exc),
                    "quote_requests": 0, "broker_orders": False}
    path, fingerprint = cohort_path(path, cohort, strategies, rules)
    uni = universe(n)
    syms = [u["tradingsymbol"] for u in uni]
    try:
        evidence = tuple(
            row if isinstance(row, InstrumentCapabilityEvidence)
            else InstrumentCapabilityEvidence.from_dict(row)
            for row in (instrument_capability_evidence or ())
        )
        capabilities = _intraday_capability_requirements(strategies, rules)
        admission_results = tuple(
            evaluate_paper_admission(
                strategy=capability,
                requirements=tuple(DataRequirement(required, permission.source_id, permission.use)
                                   for required in capability.requires),
                instrument_ids=tuple(syms), on=now.date(), permissions=(permission,),
                capabilities=evidence,
            )
            for capability in capabilities
        )
    except (TypeError, ValueError, KeyError) as exc:
        return {"day": day, "status": "capability_blocked", "reason": str(exc),
                "quote_requests": 0, "broker_orders": False}
    if isinstance(operational_plan, dict):
        try:
            operational_plan = PaperOperationalPlan.from_dict(operational_plan)
        except OperationalAuthorizationError as exc:
            return {"day": day, "status": "operational_authorization_blocked", "reason": str(exc),
                    "quote_requests": 0, "broker_orders": False}
    try:
        operational_context = live_operational_context(
            day=day, n=n, poll=poll, strategies=strategies, rules=rules, cohort=cohort,
            permission=permission, symbols=syms, ledger_path=path, capability_evidence=evidence)
    except (TypeError, ValueError, OSError) as exc:
        return {"day": day, "status": "operational_authorization_blocked", "reason": str(exc),
                "quote_requests": 0, "broker_orders": False}
    if any(not result.admitted for result in admission_results):
        reasons = sorted(f"{result.strategy_id}:{reason}"
                         for result in admission_results for reason in result.reasons)
        return {"day": day, "status": "capability_blocked",
                "reason_codes": reasons, "required_context": operational_context,
                "quote_requests": 0, "broker_orders": False}
    if not isinstance(operational_plan, PaperOperationalPlan):
        return {"day": day, "status": "operational_authorization_blocked",
                "reason": "a signed PAPER_SESSION_OPERATIONS plan is required for live-paper polling",
                "required_context": operational_context, "quote_requests": 0, "broker_orders": False}
    auth_clock = now if now >= operational_plan.session_start_utc else operational_plan.session_start_utc
    operational_evidence = _authorize_legacy_live(
        operational_plan, expected=operational_context, approval_path=operational_approval_path,
        actor_keys=operational_actor_keys, now=auth_clock)
    if operational_evidence is None:
        return {"day": day, "status": "operational_authorization_blocked",
                "reason": "exact-scope human approval, trusted actor key, or current capital evidence is missing",
                "required_context": operational_context, "quote_requests": 0, "broker_orders": False}
    assert operational_evidence is not None
    con = ledger(path)
    from ..forward_edge.feed_health import FeedHealthMonitor

    feed_health = FeedHealthMonitor(tuple(f"NSE:{symbol}" for symbol in syms),
                                    poll_interval_seconds=float(poll),
                                    stale_after_seconds=max(90.0, float(poll) * 2))
    capability_admission_evidence = {
        "schema": "fb.paper.capability-admission-evidence.v1",
        "data_permission": {
            "source_id": permission.source_id, "use": permission.use.value,
            "status": permission.status.value,
            "effective_from": permission.effective_from.isoformat() if permission.effective_from else None,
            "effective_through": (permission.effective_through.isoformat()
                                  if permission.effective_through else None),
            "evidence_ref": permission.evidence_ref, "reviewer": permission.reviewer,
        },
        "instrument_capability_evidence": [row.as_dict() for row in evidence],
        "decisions": [{"strategy_id": row.strategy_id, "decision": row.decision,
                       "reason_codes": list(row.reasons), "evidence_sha256": row.evidence_sha256}
                      for row in admission_results],
        "evidence_sha256": operational_context["instrument_capability_evidence_sha256"],
    }

    def feed_health_note(**extra) -> str:
        body = {"feed_health": feed_health.snapshot(now=now_fn()),
                "paper_capability_admission": capability_admission_evidence,
                "operational_authorization": {**(operational_evidence or {}),
                                              "session_end_utc": operational_plan.session_end_utc.isoformat(),
                                              "entries_halted_reason": eng.entries_halted_reason},
                "champion_governance_rollback": champion_rollback_evidence}
        body.update(extra)
        return json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)

    buckets = {u["tradingsymbol"]: bucket_for(u.get("adv")) for u in uni}
    eng = I.DayEngine(
        day, account=float(operational_plan.allocated_capital_inr),
        risk=float(operational_plan.max_loss_per_trade_inr / operational_plan.allocated_capital_inr),
        max_daily_loss_inr=float(operational_plan.max_daily_loss_inr),
        max_drawdown_inr=float(operational_plan.max_drawdown_inr),
        strategies=strategies, rules=rules, require_observed_quote=True)
    champion_rollback_evidence = None
    outage_evidence_sha256 = None
    if champion_governance_store is not None:
        champion_state = champion_governance_store.state()
        if champion_state.execution_mode == "SAFE_HOLD" or not champion_state.entries_allowed:
            eng.halt_entries("CHAMPION_GOVERNANCE_SAFE_HOLD")

    def persist_feed_outage_breach(at: datetime, error: BaseException) -> None:
        nonlocal champion_rollback_evidence, outage_evidence_sha256
        eng.halt_entries("KITE_FEED_OUTAGE")
        if champion_governance_store is None:
            return
        if outage_evidence_sha256 is None:
            outage_snapshot = {
                "schema": "fb.kite-feed-outage-evidence.v1",
                "plan_id": operational_plan.plan_id,
                "day": day,
                "trigger": "OUTAGE",
                "failure_class": type(error).__name__,
                "consecutive_failures": feed_health.consecutive_failures,
                "feed_health": feed_health.snapshot(now=at),
                "data_permission_sha256": _data_permission_digest(permission),
            }
            outage_evidence_sha256 = hashlib.sha256(json.dumps(
                outage_snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()).hexdigest()
        try:
            state = apply_champion_operational_breach(
                champion_governance_store, plan_id=operational_plan.plan_id,
                trigger="OUTAGE", evidence_sha256=outage_evidence_sha256,
                now=at.astimezone(timezone.utc))
            champion_rollback_evidence = {
                "status": "SAFE_HOLD", "trigger": "OUTAGE",
                "transition_sequence": state.transition_sequence,
                "event_sha256": state.event_sha256,
                "evidence_manifest_sha256": outage_evidence_sha256,
            }
        except Exception as exc:  # noqa: BLE001 - local latch still blocks entry; retry same digest
            champion_rollback_evidence = {
                "status": "ROLLBACK_WRITE_FAILED", "trigger": "OUTAGE",
                "evidence_manifest_sha256": outage_evidence_sha256,
                "reason": str(exc)[:300],
            }

    eng.daily_up = daily_up(date.fromisoformat(day))
    started = now.isoformat()
    daily, asof, rcon = daily_view() if daily_fn is None else daily_fn()
    if rcon is not None:
        from ..opportunity import scanners as S
        try:
            BD.resolve_horizons(con, rcon)
            S.resolve(con, rcon)
        finally:
            rcon.close()
    if daily is not None and daily.attrs.get("opportunities"):
        from ..opportunity import scanners as S
        S.save(con, daily.attrs["opportunities"], day)
    record_run(con, day, "live", started=started, status="running", symbols=len(syms), version=fingerprint,
               note=feed_health_note())
    try:
        from ..ingest import quote_archive as QA
        qcon = QA.connect()
    except Exception as e:                              # noqa: BLE001 - the archive must never stop a trading day
        log.warning("quote archive unavailable: %s", str(e)[:120])
        qcon = None
    polls = failures = 0
    health_persist_every = max(1, 300 // max(1, poll))
    forward_quote_archive_stats = {"received": 0, "archived": 0, "rejected": 0}
    session_issue = None
    seen_today = False
    last: dict[str, float] = {}
    opened = False
    from .live_view import publish
    quote_at = None
    revalidated_at_open = False
    publish(path, eng, now=now, status="Starting paper session", polls=polls)
    while True:
        now = now_fn()
        clock = now.time()
        if clock > CLOSE:
            break
        if clock < OPEN:
            sleep_fn(min(60, (datetime.combine(now.date(), OPEN, IST) - now).total_seconds()))
            continue
        if not revalidated_at_open:
            operational_evidence = _authorize_legacy_live(
                operational_plan, expected=operational_context, approval_path=operational_approval_path,
                actor_keys=operational_actor_keys, now=now)
            if operational_evidence is None:
                record_run(con, day, "live", started=started, finished=now.isoformat(),
                           status="authorization_blocked", symbols=len(syms), polls=polls,
                           version=fingerprint,
                           note=feed_health_note(reason="SIGNED_OPERATIONAL_APPROVAL_REVALIDATION_FAILED"))
                con.close()
                if qcon is not None:
                    qcon.close()
                return {"day": day, "status": "operational_authorization_blocked",
                        "reason": "approval could not be revalidated at market open",
                        "quote_requests": polls, "broker_orders": False}
            revalidated_at_open = True
        if now.astimezone(timezone.utc) >= operational_plan.session_end_utc.astimezone(timezone.utc):
            # Keep monitoring and managing open positions after the approved new-entry window ends.
            eng.halt_entries("APPROVED_SESSION_WINDOW_ENDED")
        feed_health.record_attempt(now)
        try:
            q = {}
            for i in range(0, len(syms), 450):
                q.update(quote_fn([f"NSE:{s}" for s in syms[i:i + 450]], "full"))   # full: includes the order book
            failures = 0
            if session_issue is not None:
                log.info("Kite session recovered; paper polling resumed")
                session_issue = None
        except (kd.KiteNotConfigured, kd.KiteAuthError) as e:
            feed_health.record_failure(now, e)
            if feed_health.consecutive_failures >= max_failures:
                persist_feed_outage_breach(now, e)
            issue = type(e).__name__
            if issue != session_issue:
                log.warning("Kite session unavailable: %s. Complete scripts\\kite_login.cmd or check API access; paper polling will retry.", issue)
            session_issue = issue
            publish(path, eng, now=now, status="Kite session unavailable — waiting for login",
                    polls=polls, prices=last, quote_at=quote_at)
            record_run(con, day, "live", started=started, status="running", symbols=len(syms), polls=polls,
                       note=feed_health_note(), version=fingerprint)
            sleep_fn(max(poll, 60))
            continue
        except Exception as e:                          # noqa: BLE001 - a bad poll is not the end of the day
            failures += 1
            feed_health.record_failure(now, e)
            if failures >= max_failures:
                persist_feed_outage_breach(now, e)
            log.warning("quote failed (%s/%s): %s", failures, max_failures, str(e)[:120])
            publish(path, eng, now=now, status=("Quote feed down — holding open positions, retrying"
                                       if failures >= max_failures and any(t.is_open for t in eng.trades)
                                       else "Quote polling aborted" if failures >= max_failures
                                       else "Quote unavailable — retrying"),
                    polls=polls, prices=last, quote_at=quote_at)
            if failures >= max_failures and any(t.is_open for t in eng.trades) and not eng.closed_for_day:
                # Keep retrying slowly so stop/target/15:15 still apply if the feed returns.
                # A last-good quote is valuation-only: it is not executable exit evidence.
                if clock < I.TIME_EXIT:
                    record_run(con, day, "live", started=started, status="degraded", symbols=len(syms),
                               polls=polls, note=f"quotes failing, holding open positions: {str(e)[:100]}",
                               version=fingerprint)
                    sleep_fn(max(poll, 60))
                    continue
                unresolved = sum(t.is_open for t in eng.trades)
                log.warning("feed down at flatten time: %d open positions remain unresolved; last-good quotes are valuation estimates only",
                            unresolved)
            if failures >= max_failures:
                unresolved = sum(t.is_open for t in eng.trades)
                record_run(con, day, "live", started=started, finished=now.isoformat(), status="aborted",
                           symbols=len(syms), polls=polls,
                           note=feed_health_note(failure_class=type(e).__name__, unresolved_positions=unresolved,
                                                 valuation_estimate_only=True), version=fingerprint)
                con.close()
                if qcon is not None:
                    qcon.close()
                return {"day": day, "status": "aborted", "why": str(e)[:200],
                        "unresolved_positions": unresolved, "valuation_estimate_only": bool(unresolved),
                        "realized_pnl_released": False,
                        "feed_health": feed_health.snapshot(now=now_fn()),
                        "champion_governance_rollback": champion_rollback_evidence}
            record_run(con, day, "live", started=started, status="running", symbols=len(syms), polls=polls,
                       note=feed_health_note(), version=fingerprint)
            sleep_fn(poll)
            continue
        polls += 1
        quote_at = now_fn()
        recovered = feed_health.consecutive_failures > 0
        feed_health.record_success(quote_at, q)
        if recovered or polls % health_persist_every == 0:
            record_run(con, day, "live", started=started, status="running", symbols=len(syms), polls=polls,
                       note=feed_health_note(), version=fingerprint)
        try:
            from ..forward_edge.market_data import archive_kite_quote_batch_to_path

            event_path = path.with_name(f"{path.stem}-forward-events.sqlite")
            observed = archive_kite_quote_batch_to_path(event_path, q, received_at=quote_at,
                                                        clock=clock_provider)
            for key, value in observed.items():
                forward_quote_archive_stats[key] += value
        except Exception as e:                          # noqa: BLE001 - archive failure must be visible, not fatal
            log.warning("forward market-event archive failed: %s", str(e)[:120])
            forward_quote_archive_stats["rejected"] += len(q)
        if qcon is not None:
            try:
                QA.store(qcon, now.replace(tzinfo=None), q)
            except Exception as e:                      # noqa: BLE001
                log.warning("quote archive write failed: %s", str(e)[:120])
        for key, v in q.items():
            sym = key.split(":", 1)[-1]
            ltt = str(v.get("last_trade_time") or "")
            if ltt.startswith(day):
                seen_today = True
            lp = v.get("last_price")
            o = v.get("ohlc") or {}
            if lp:
                last[sym] = float(lp)
            if sym not in eng.symbols and o.get("close"):
                eng.add_symbol(sym, float(o["close"]), buckets.get(sym, "large"))
        if clock >= HOLIDAY_CHECK and not seen_today:
            publish(path, eng, now=now, status="No market session detected", polls=polls,
                    prices=last, quote_at=quote_at)
            record_run(con, day, "live", started=started, finished=now.isoformat(), status="closed",
                       symbols=len(syms), polls=polls,
                       note=feed_health_note(reason="NO_TRADE_NO_MARKET_SESSION"),
                       version=fingerprint)
            return {"day": day, "status": "closed", "feed_health": feed_health.snapshot(now=now_fn())}
        if not opened and clock >= I.OR_END:
            if clock > LATE_START:
                # Started late (the Kite login came after 09:30): take the range from the exact candles.
                if candles_fn is None:
                    candles_fn = kd.candles
                if token_fn is None:
                    inst = kd.instruments("NSE")
                    token_fn = lambda s: kd.token_for(s, inst)  # noqa: B023, E731
                exact = opening_from_candles(list(eng.symbols), now.date(), candles_fn=candles_fn, token_fn=token_fn)
                for sym, (op, hi, lo) in exact.items():
                    try:
                        eng.set_opening(sym, open_px=op, or_hi=hi, or_lo=lo)
                    except I.EngineError:
                        pass
                log.info("late start at %s: opening range from candles for %d names", clock, len(exact))
            else:
                for key, v in q.items():
                    sym = key.split(":", 1)[-1]
                    o = v.get("ohlc") or {}
                    if sym in eng.symbols and o.get("open") and o.get("high") and o.get("low"):
                        try:
                            eng.set_opening(sym, open_px=float(o["open"]), or_hi=float(o["high"]), or_lo=float(o["low"]))
                        except I.EngineError:
                            pass
            opened = True
            bq = {}
            for key, v in q.items():
                sym = key.split(":", 1)[-1]
                o = v.get("ohlc") or {}
                s_ = eng.symbols.get(sym)
                if v.get("last_price") and s_ is not None and s_.open is not None:
                    bq[sym] = {"price": float(v["last_price"]), "open": s_.open, "high": s_.or_hi, "low": s_.or_lo,
                               "prev_close": s_.prev_close}
            post_board(con, day, "live", bq, daily, asof)
            continue                                    # first fill no earlier than the next poll
        if opened:
            book = {}
            for key, v in q.items():
                dep = v.get("depth") or {}
                b, a = (dep.get("buy") or [{}])[0].get("price"), (dep.get("sell") or [{}])[0].get("price")
                if b and a:
                    book[key.split(":", 1)[-1]] = (float(b), float(a))
                try:
                    eng.set_market(key.split(":", 1)[-1], vwap=v.get("average_price"),
                                   depth_buy=[(float(x["price"]), int(x["quantity"])) for x in dep.get("buy") or [] if x.get("price")],
                                   depth_sell=[(float(x["price"]), int(x["quantity"])) for x in dep.get("sell") or [] if x.get("price")])
                except (TypeError, ValueError, KeyError):
                    pass
            for sym, px in last.items():
                bid, ask = book.get(sym, (None, None))
                for t in eng.on_price(sym, now.replace(tzinfo=None), px, bid=bid, ask=ask):
                    save(con, t, "live")
                if (champion_governance_store is not None
                        and (champion_rollback_evidence is None
                             or champion_rollback_evidence.get("status") == "ROLLBACK_WRITE_FAILED")
                        and eng.financial_breach_trigger is not None
                        and eng.financial_safety_snapshot is not None):
                    try:
                        permission_sha256 = _data_permission_digest(permission)
                        bound_snapshot_sha256 = hashlib.sha256(json.dumps({
                            "engine_snapshot_sha256": eng.financial_safety_snapshot["snapshot_sha256"],
                            "data_permission_sha256": permission_sha256,
                        }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                        state = apply_champion_financial_breach(
                            champion_governance_store, plan_id=operational_plan.plan_id,
                            trigger=eng.financial_breach_trigger,
                            snapshot=eng.financial_safety_snapshot,
                            data_permission_sha256=permission_sha256,
                            now=now.astimezone(timezone.utc))
                        champion_rollback_evidence = {
                            "status": "SAFE_HOLD", "transition_sequence": state.transition_sequence,
                            "event_sha256": state.event_sha256,
                            "snapshot_sha256": bound_snapshot_sha256,
                        }
                    except Exception as exc:  # noqa: BLE001 - latch entries; keep managing open positions
                        # The engine's own loss latch already blocks new entries; surface
                        # a governance-store failure and keep position exits running.
                        champion_rollback_evidence = {"status": "ROLLBACK_WRITE_FAILED",
                                                      "reason": str(exc)[:300]}
            if clock >= I.TIME_EXIT and not eng.closed_for_day:
                for t in eng.end_of_day(now.replace(tzinfo=None), last):
                    save(con, t, "live")
        publish(path, eng, now=now, status="Paper session running", polls=polls,
                prices=last, quote_at=quote_at)
        sleep_fn(poll)
    # A cached last quote can support a valuation estimate, never a synthetic
    # flatten fill. The normal 15:15 branch above closes positions only while a
    # fresh poll is being processed; anything still open here remains unresolved.
    unresolved = sum(t.is_open for t in eng.trades)
    status = ("session_unavailable" if session_issue is not None else
              "aborted" if unresolved else "complete")
    note = feed_health_note(
        skipped=len(eng.skipped), unresolved_positions=unresolved,
        valuation_estimate_only=bool(unresolved),
        reason="OPEN_POSITIONS_UNRESOLVED_AT_SESSION_END" if unresolved else None,
    )
    record_run(con, day, "live", started=started, finished=now_fn().isoformat(), status=status,
               symbols=len(syms), polls=polls, note=note, version=fingerprint)
    if qcon is not None:
        qcon.close()
    if session_issue is None and not unresolved and _has_board(con):
        BD.resolve_close(con, day, "live", last)
    out = {"day": day, "status": status, "summary": eng.summary(), "polls": polls,
           "forward_quote_archive": forward_quote_archive_stats,
           "feed_health": feed_health.snapshot(now=now_fn()),
           "champion_governance_rollback": champion_rollback_evidence}
    if unresolved:
        out.update({"unresolved_positions": unresolved, "valuation_estimate_only": True,
                    "realized_pnl_released": False})
    publish(path, eng, now=now_fn(), status="Session complete" if status == "complete" else
            "Open positions unresolved — valuation only" if unresolved else "Session unavailable",
            polls=polls, prices=last, quote_at=quote_at)
    write_report(con, day, "live", eng, cohort=cohort)
    return out


# --------------------------------------------------------------------------- replay
def path_of_bar(o, h, l, c):
    """The order a bar's extremes are fed: an up bar is taken to have made its low first."""
    return (o, l, h, c) if c >= o else (o, h, l, c)


def run_replay(day: date, *, n: int = UNIVERSE_SIZE, candles_fn=None, token_fn=None, path: Path = LEDGER,
               daily_fn=None, research_path: Path | None = None, strategies=I.STRATEGIES,
               rules: dict[str, I.StrategyRule] | None = None, cohort: str | None = None,
               run_note: str | None = None) -> dict:
    from ..providers import kite_data as kd
    candles_fn = candles_fn or kd.candles
    inst = kd.instruments("NSE") if token_fn is None else None
    token_fn = token_fn or (lambda s: kd.token_for(s, inst))
    path, fingerprint = cohort_path(path, cohort, strategies, rules)
    con = ledger(path)
    uni = universe(n) if research_path is None else universe(n, research_path=research_path)
    eng = I.DayEngine(day.isoformat(), strategies=strategies, rules=rules)
    eng.daily_up = daily_up(day) if research_path is None else daily_up(day, research_path=research_path)
    stream = []
    vwap_at: dict = {}
    used = 0
    for u in uni:
        sym = u["tradingsymbol"]
        tok = token_fn(sym)
        if tok is None:
            continue
        daily = candles_fn(tok, day - timedelta(days=10), day, interval="day")
        prev = [r for r in daily if r["ts"][:10] < day.isoformat()]
        bars = candles_fn(tok, datetime.combine(day, time(9, 15)), datetime.combine(day, time(15, 30)), interval="minute")
        if not prev or len(bars) < 100:
            continue
        eng.add_symbol(sym, float(prev[-1]["close"]), bucket_for(u.get("adv")))
        rng = [b for b in bars if b["ts"][11:16] < "09:30"]
        if len(rng) < 10:
            continue
        eng.set_opening(sym, open_px=float(rng[0]["open"]), or_hi=max(float(b["high"]) for b in rng),
                        or_lo=min(float(b["low"]) for b in rng))
        used += 1
        pv = vv = 0.0
        for b in bars:
            # The current minute's high, low and close are unknown at its open.
            known_vwap = pv / vv if vv else None
            pv += (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3 * float(b.get("volume") or 0)
            vv += float(b.get("volume") or 0)
            if b["ts"][11:16] < "09:30":
                continue
            t0 = datetime.fromisoformat(b["ts"][:19])
            vwap_at[(sym, t0)] = known_vwap
            for k, px in enumerate(path_of_bar(b["open"], b["high"], b["low"], b["close"])):
                stream.append((t0 + timedelta(seconds=15 * k), sym, float(px)))
    stream.sort(key=lambda x: (x[0], x[1]))
    if daily_fn is None:
        daily, asof, rcon = (daily_view(before=day) if research_path is None else
                             daily_view(before=day, research_path=research_path))
    else:
        daily, asof, rcon = daily_fn()
    if rcon is not None:
        rcon.close()
    bq = {sym: {"price": None, "open": s_.open, "high": s_.or_hi, "low": s_.or_lo, "prev_close": s_.prev_close}
          for sym, s_ in eng.symbols.items() if s_.open is not None}
    first = {}
    for ts, sym, px in stream:  # noqa: B007
        if sym not in first:
            first[sym] = px                             # the first price at or after 09:30
    for sym in bq:
        bq[sym]["price"] = first.get(sym)
    post_board(con, day.isoformat(), "replay", {k: v for k, v in bq.items() if v["price"]}, daily, asof)
    last = {}
    for ts, sym, px in stream:
        last[sym] = px
        vw = vwap_at.get((sym, ts.replace(second=0, microsecond=0)))
        if vw:
            eng.set_market(sym, vwap=vw)
        for t in eng.on_price(sym, ts, px):
            save(con, t, "replay")
    for t in eng.end_of_day(datetime.combine(day, time(15, 20)), last):
        save(con, t, "replay")
    if _has_board(con):
        BD.resolve_close(con, day.isoformat(), "replay", last)
    record_run(con, day.isoformat(), "replay", started=datetime.now(IST).isoformat(),
               finished=datetime.now(IST).isoformat(), status="complete", symbols=used, polls=len(stream),
               version=fingerprint, note=run_note)
    write_report(con, day.isoformat(), "replay", eng, cohort=cohort)
    con.close()
    return {"day": day.isoformat(), "status": "complete", "symbols": used, "summary": eng.summary()}


def run_archive_replay(day: date, *, n: int = UNIVERSE_SIZE, quote_archive_path: Path,
                       research_path: Path, ledger_path: Path = LEDGER, cohort: str | None = None,
                       min_bars: int = 100) -> dict:
    """Run the existing intraday paper engine from local Kite quote snapshots only.

    No provider or HTTP client is called. Missing archive coverage is rejected before the
    replay ledger is opened, so an empty archive cannot be recorded as a successful run.
    """
    from ..ingest import quote_archive as QA

    if not quote_archive_path.is_file() or not research_path.is_file():
        raise FileNotFoundError("local quote archive and research database are required")
    if type(n) is not int or n < 1 or type(min_bars) is not int or min_bars < 1:
        raise ValueError("universe size and minimum archive bar count must be positive integers")
    uni = universe(n, research_path=research_path)
    if not uni:
        raise ValueError("research database produced no eligible local replay universe")
    quote_con = QA.connect(quote_archive_path, read_only=True)
    research_con = duckdb.connect(str(research_path), read_only=True)
    try:
        eligible: set[str] = set()
        for row in uni:
            symbol = str(row["tradingsymbol"])
            coverage = quote_con.execute(
                "SELECT COUNT(DISTINCT time_bucket(INTERVAL '1 minute', ts)), "
                "COUNT(DISTINCT time_bucket(INTERVAL '1 minute', ts)) "
                "FILTER (WHERE CAST(ts AS TIME) < TIME '09:30:00') "
                "FROM quotes WHERE symbol=? AND CAST(ts AS DATE)=? AND ltp IS NOT NULL",
                [symbol, day]).fetchone()
            count, opening_count = coverage if coverage else (0, 0)
            previous_row = research_con.execute(
                "SELECT COUNT(*) FROM adjusted_prices WHERE ticker=? AND business_date<? "
                "AND close_adj>0", [symbol, day]).fetchone()
            previous = previous_row[0] if previous_row else 0
            if count >= min_bars and opening_count >= 10 and previous:
                eligible.add(symbol)
        if not eligible:
            raise ValueError(f"local archive lacks {min_bars} minute bars, 10 opening-range bars, "
                             "or a prior close for every candidate")

        source_sha256 = _archive_replay_sha256(
            quote_con, research_con, day=day, universe_rows=uni, cohort=cohort)
        target_ledger, _ = cohort_path(ledger_path, cohort, I.STRATEGIES, None)
        if target_ledger.is_file():
            with duckdb.connect(str(target_ledger), read_only=True) as existing:
                tables = {row[0] for row in existing.execute(
                    "SELECT table_name FROM information_schema.tables").fetchall()}
                if "runs" in tables:
                    recorded = existing.execute(
                        "SELECT status, symbols, note FROM runs WHERE day=? AND mode='replay'",
                        [day.isoformat()]).fetchone()
                else:
                    recorded = None
            if recorded:
                expected_note = f"ARCHIVE_REPLAY_SHA256:{source_sha256}"
                if recorded[0] == "complete" and recorded[2] == expected_note:
                    return {"day": day.isoformat(), "status": "verified_existing",
                            "symbols": int(recorded[1]), "data_source": "LOCAL_KITE_QUOTE_ARCHIVE",
                            "network_access": False, "broker_orders": False,
                            "verification_only": True, "source_manifest_sha256": source_sha256}
                raise ValueError("this cohort/date already has different or unattested replay evidence; "
                                 "use a new cohort identifier to create a new version")

        def local_candles(token, start, end, *, interval):
            symbol = str(token)
            if interval == "day":
                rows = research_con.execute(
                    "SELECT business_date, close_adj FROM adjusted_prices WHERE ticker=? "
                    "AND business_date>=? AND business_date<=? AND close_adj>0 ORDER BY business_date",
                    [symbol, start, end]).fetchall()
                return [{"ts": f"{business_day.isoformat()}T00:00:00", "close": float(close)}
                        for business_day, close in rows]
            if interval != "minute":
                raise ValueError(f"unsupported local replay interval: {interval}")
            bars = QA.bars(quote_con, symbol, day.isoformat(), minutes=1)
            return [{"ts": pd.Timestamp(timestamp).strftime("%Y-%m-%dT%H:%M:%S"),
                     "open": float(bar.open), "high": float(bar.high), "low": float(bar.low),
                     "close": float(bar.close), "volume": float(bar.volume)}
                    for timestamp, bar in bars.iterrows()]

        result = run_replay(
            day, n=n, candles_fn=local_candles, token_fn=lambda symbol: symbol,
            path=ledger_path, research_path=research_path, cohort=cohort,
            run_note=f"ARCHIVE_REPLAY_SHA256:{source_sha256}")
        return {**result, "data_source": "LOCAL_KITE_QUOTE_ARCHIVE", "network_access": False,
                "broker_orders": False, "verification_only": False,
                "source_manifest_sha256": source_sha256,
                "eligible_archive_symbols": len(eligible)}
    finally:
        quote_con.close()
        research_con.close()


def _archive_replay_sha256(quote_con, research_con, *, day: date,
                           universe_rows: list[dict], cohort: str | None) -> str:
    """Hash all market inputs that drive archived replay decisions and fills."""
    symbols = sorted({str(row["tradingsymbol"]) for row in universe_rows})
    placeholders = ",".join("?" for _ in symbols)
    quote_rows = quote_con.execute(
        "SELECT ts, symbol, ltp, vwap, volume, oi, open, high, low, prev_close, bid, ask, "
        "bid_qty, ask_qty, depth_bid_qty, depth_ask_qty FROM quotes "
        f"WHERE CAST(ts AS DATE)=? AND symbol IN ({placeholders}) ORDER BY ts, symbol",
        [day, *symbols]).fetchall()
    daily_rows = research_con.execute(
        "SELECT ticker, business_date, close_adj FROM adjusted_prices "
        f"WHERE ticker IN ({placeholders}) AND business_date>=? AND business_date<=? "
        "ORDER BY ticker, business_date", [*symbols, day - timedelta(days=10), day]).fetchall()
    try:
        index_rows = research_con.execute(
            "SELECT business_date, close_level FROM index_levels_canonical "
            "WHERE index_name='Nifty 500' AND variant='PRICE' AND business_date<? "
            "ORDER BY business_date DESC LIMIT 20", [day]).fetchall()
    except duckdb.Error:
        index_rows = []

    def digest_rows(rows) -> str:
        digest = hashlib.sha256()
        for row in rows:
            normalized = [value.isoformat() if hasattr(value, "isoformat") else value for value in row]
            encoded = json.dumps(normalized, separators=(",", ":"), allow_nan=False).encode("utf-8")
            digest.update(encoded)
            digest.update(b"\n")
        return digest.hexdigest()

    from ..costs.india import CostModel

    engine_source_sha = hashlib.sha256(Path(I.__file__).read_bytes()).hexdigest()
    runner_source_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    body = {"schema": "fb.local-paper-replay-source.v1", "day": day.isoformat(), "cohort": cohort,
            "engine": I.VERSION, "strategies": list(I.STRATEGIES),
            "engine_source_sha256": engine_source_sha, "runner_source_sha256": runner_source_sha,
            "cost_model": CostModel().as_dict(),
            "universe": sorted(universe_rows, key=lambda row: str(row["tradingsymbol"])),
            "quote_rows_sha256": digest_rows(quote_rows), "daily_close_rows_sha256": digest_rows(daily_rows),
            "index_context_rows_sha256": digest_rows(index_rows)}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# --------------------------------------------------------------------------- evidence
def evidence(con, mode: str | None = None) -> list[dict]:
    """Every closed paper trade so far, per strategy: what it earned, and whether that is distinguishable from
    what the backtest said it would earn. This is the learning loop - evidence accumulates, the rules do not
    drift with it; a rule changes only by a new pre-registered version."""
    where = "WHERE exit_ts IS NOT NULL" + (f" AND mode = '{mode}'" if mode else "")
    rows = con.execute(f"""SELECT strategy, mode, day, net_pnl, gross_pnl, costs, r_multiple, entry_px * qty AS notional,
                                  shortfall_bp, spread_bp
                           FROM trades {where}""").fetchall()
    out = []
    for strat in sorted({r[0] for r in rows}):
        for md in sorted({r[1] for r in rows if r[0] == strat}):
            rs = [r for r in rows if r[0] == strat and r[1] == md]
            bp = np.array([r[3] / r[7] * 1e4 for r in rs if r[7]])
            days = len({r[2] for r in rs})
            se = bp.std(ddof=1) / np.sqrt(len(bp)) if len(bp) > 1 else float("nan")
            exp = BACKTEST_NET_BP.get(strat)
            if len(bp) < 100:
                status = "COLLECTING"
            elif exp is not None and abs(bp.mean() - exp) > 2 * se:
                status = "DIFFERS_FROM_BACKTEST"
            elif bp.mean() + 2 * se < 0:
                status = "LOSING"
            elif bp.mean() - 2 * se > 0:
                status = "WINNING"
            else:
                status = "NO_EDGE_DETECTED"
            out.append({"strategy": strat, "mode": md, "trades": len(rs), "days": days,
                        "net_inr": float(sum(r[3] for r in rs)), "gross_inr": float(sum(r[4] for r in rs)),
                        "costs_inr": float(sum(r[5] for r in rs)),
                        "notional_inr": float(sum(r[7] for r in rs)),
                        "gross_bp_per_trade": float(np.mean([r[4] / r[7] * 1e4 for r in rs if r[7]])),
                        "cost_bp_per_trade": float(np.mean([r[5] / r[7] * 1e4 for r in rs if r[7]])),
                        "positive_gross_below_costs": sum(1 for r in rs if 0 < r[4] <= r[5]),
                        "net_bp_per_trade": float(bp.mean()) if len(bp) else float("nan"),
                        "se_bp": float(se), "mean_r": float(np.mean([r[6] for r in rs])),
                        "win_rate": float(np.mean([r[3] > 0 for r in rs])), "backtest_bp": exp, "status": status,
                        "shortfall_bp": float(np.nanmean([r[8] for r in rs if r[8] is not None])) if any(r[8] is not None for r in rs) else None,
                        "spread_bp": float(np.nanmean([r[9] for r in rs if r[9] is not None])) if any(r[9] is not None for r in rs) else None})
            from ..risk import health as HL
            pnl = np.cumsum([r[3] for r in sorted(rs, key=lambda r: r[2])])
            eq = I.ACCOUNT_INR + pnl
            dd = float(np.max(1 - eq / np.maximum.accumulate(np.r_[I.ACCOUNT_INR, eq])[1:])) if len(eq) else 0.0
            # Confidence comes from days: trades on one day share one market, so the standard error is taken over
            # daily mean results, not over trades.
            per_day = pd.Series([r[3] / r[7] * 1e4 for r in rs if r[7]], index=[r[2] for r in rs if r[7]]).groupby(level=0).mean()
            se_day = float(per_day.std(ddof=1) / np.sqrt(len(per_day))) if len(per_day) > 1 else float("nan")
            out[-1]["se_bp_by_day"] = se_day
            h = HL.assess(trades=len(rs), mean=float(bp.mean()) if len(bp) else 0.0, se=se_day, days=days,
                          drawdown=max(dd, 0.0), expected=exp)
            out[-1]["health"], out[-1]["health_reasons"] = h["state"], h["reasons"]
    return out


def write_report(con, day: str, mode: str, eng: I.DayEngine, *, cohort: str | None = None) -> Path:
    from .capabilities import require

    REPORTS.mkdir(parents=True, exist_ok=True)
    p = REPORTS / f"{day}-{mode}{'-' + cohort if cohort else ''}.md"
    capability_names: list[str] = ["intraday_orb", "intraday_gap"]
    if any(strategy not in I.STRATEGIES for strategy in eng.strategies):
        capability_names.append("intraday_custom_rules")
    capabilities = ", ".join(require(name).name for name in dict.fromkeys(capability_names))
    lines = [f"# Paper trading {day} ({mode}, {I.VERSION}, cohort {cohort or 'default'})", "",
             f"Paper capabilities: {capabilities} (paper-only; required market inputs are enforced by the runner.)", "",
             "Paper only: no order was placed. Costs are the intraday schedule; quoted/assumed spread is in the fills. Intraday profit is "
             "taxed as business income at your slab rate, not modelled per trade here.", ""]
    for strat, s in eng.summary().items():
        if not s.get("trades"):
            lines.append(f"- **{strat}**: no trades")
            continue
        lines.append(f"- **{strat}**: {s['trades']} trades, {s['wins']} winners net, gross Rs {s['gross']:,.0f}, "
                     f"costs Rs {s['costs']:,.0f}, **net Rs {s['net']:,.0f}**, mean R {s['mean_r']:+.2f}, "
                     f"positive-gross trades erased by charges {s['positive_gross_below_costs']}, "
                     f"exits {s['by_exit']}")
    lines += ["", f"Skipped signals: {len(eng.skipped)} (including cost, exposure and missing-input gates).", "",
              "## Evidence so far, all days"]
    for e in evidence(con):
        lines.append(f"- {e['strategy']} ({e['mode']}): {e['trades']} trades over {e['days']} day(s), net "
                     f"{e['net_bp_per_trade']:+.1f} bp a trade (se {e['se_bp']:.1f}), win {e['win_rate']:.0%}, "
                     f"backtest said {e['backtest_bp']} bp -> **{e['status']}**"
                     + (f"; execution cost {e['shortfall_bp']:.1f} bp a trade (spread {e['spread_bp']:.1f} bp)"
                        if e.get("shortfall_bp") is not None else "")
                     + f"; health **{e.get('health')}** ({'; '.join(e.get('health_reasons', []))})")
    lines += ["", "## Did the 09:30 board's top five beat the names it passed over?"]
    for r in BD.scorecard(con):
        if not r.get("days"):
            lines.append(f"- {r['horizon']}: not resolved yet")
        else:
            lines.append(f"- {r['horizon']}: top five {r['top']:+.2%}, the rest {r['rest']:+.2%}, spread "
                         f"{r['spread']:+.2%} (t {r['t']:+.2f}, {r['days']} days)")
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
