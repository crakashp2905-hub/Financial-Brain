"""Build/verify the trader-core capability and module ownership inventory."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs/edge-program/capability-ownership.v1.json"
sys.path.insert(0, str(ROOT / "src"))

CAPABILITIES = [
    {"id": "research_clean_room_worktrees", "category": "research",
     "owner": "src/financial_brain/research/clean_room.py", "owner_symbol": "prepare_clean_room/agent_action_allowed",
     "implementations": ["src/financial_brain/research/sealed_dataset.py", "src/financial_brain/research/holdout_access.py", "src/financial_brain/research/oci_sandbox.py", "src/financial_brain/cli.py"],
     "boundary": "Creates a detached exact-commit scratch worktree and hash-bound application-level holdout-deny policy; a fail-closed OCI worker runner now supplies process/resource isolation when a digest-pinned runtime is provisioned. Direct filesystem denial and shared-object isolation remain unverified until host integration and ACL tests pass."},
    {"id": "bounded_oci_research_worker", "category": "research",
     "owner": "src/financial_brain/research/oci_sandbox.py", "owner_symbol": "run_sandboxed/build_oci_command",
     "implementations": ["src/financial_brain/research/sandbox_worker.py", "src/financial_brain/cli.py", "tests/oci_sandbox/Dockerfile", "tests/oci_sandbox/sandbox_probe.py"],
     "boundary": "Builds a no-network OCI child with digest-pinned image, exact read-only file mounts, non-root identity, dropped capabilities, CPU/memory/pid/scratch/time/output limits and declared imports. No local runtime/image or Linux/Windows adversarial integration evidence is available; this is not yet a verified production boundary."},
    {"id": "restricted_research_strategy_dsl", "category": "research",
     "owner": "src/financial_brain/agents/research_strategy_dsl.py", "owner_symbol": "compile_strategy_dsl/evaluate_strategy_dsl",
     "implementations": ["src/financial_brain/agents/research_budget.py", "src/financial_brain/agents/research_campaign.py", "src/financial_brain/cli.py"],
     "boundary": "Compiles restricted boolean expressions to content-hashed JSON and interprets only static registered NumPy primitives over caller-supplied numeric columns. It does not execute arbitrary Python, access market/broker/credential interfaces, compute P&L, authenticate feature rights, or provide OS resource isolation."},
    {"id": "prospective_research_budget_allocation", "category": "research",
     "owner": "src/financial_brain/agents/research_budget.py", "owner_symbol": "ResearchBudgetLedger",
     "implementations": ["src/financial_brain/agents/research_campaign.py", "src/financial_brain/agents/research_outcome_archive.py", "src/financial_brain/cli.py"],
     "boundary": "Plans abstract prospective effort units from sealed evidence, information gain and allocator history under period/family caps. It does not execute candidates, meter host resources, authenticate cited evidence or reconstruct incomplete historical search totals."},
    {"id": "matched_strategy_baseline_evaluation", "category": "evaluation",
     "owner": "src/financial_brain/evaluation/matched_baselines.py", "owner_symbol": "compare_matched_baselines",
     "implementations": ["scripts/research/compare_matched_baselines.py", "tests/test_matched_baselines.py", "docs/research/matched-baseline-comparison-v1.md"],
     "boundary": "Compares frozen paired session-level cost-net returns with N2, opening-range, exposure-matched random and no-trade controls using dependence-aware block-bootstrap intervals. It cannot create market results, authenticate upstream fills/costs or repair a contaminated holdout."},
    {"id": "risk_aware_contextual_option_bandit", "category": "learning",
     "owner": "src/financial_brain/learning/options_bandit.py", "owner_symbol": "ContextualOptionBandit",
     "implementations": ["src/financial_brain/learning/off_policy.py", "src/financial_brain/learning/trajectory.py", "tests/test_options_bandit.py", "docs/research/options-contextual-bandit-v1.md"],
     "boundary": "Research-only per-horizon ridge bandit for exact observed-quote long-option candidates versus explicit NO_TRADE. It uses hard premium/stress limits, uncertainty-adjusted after-cost edge, logged propensity and support-checked one-step OPE. The prototype is in-memory, has no runner/crash-recovery integration, and cannot authenticate quote rights or promote a policy."},
    {"id": "contextual_execution_cost_bandit", "category": "learning",
     "owner": "src/financial_brain/learning/execution_bandit.py", "owner_symbol": "ContextualExecutionBandit",
     "implementations": ["src/financial_brain/learning/execution_reward.py", "src/financial_brain/learning/trajectory.py", "tests/test_execution_bandit.py", "docs/research/contextual-execution-bandit-v1.md"],
     "boundary": "Research-only per-action contextual execution-cost model with explicit support/propensity logs and fill-based shortfall, fee, partial-fill and missed-alpha costs. It is in-memory, has no paper-runner or durable OMS integration, no authenticated support source, and no prospective performance evidence."},
    {"id": "evidence_aware_combined_capital_report", "category": "portfolio",
     "owner": "src/financial_brain/portfolio/capital_allocation_report.py", "owner_symbol": "build_capital_allocation_report",
     "implementations": ["src/financial_brain/portfolio/cross_desk_overlap.py", "scripts/build_capital_allocation_report.py", "tests/test_capital_allocation_report.py", "docs/research/combined-capital-allocation-report-v1.md"],
     "boundary": "Deterministic report contract groups observed-paper returns by exact period and basis, excludes hypothetical/unverified records, and deduplicates stable capital/position IDs. Inputs are caller supplied; no complete book reconciliation, source authentication or account statement claim is provided."},
    {"id": "sequential_importance_sampling_ope", "category": "learning",
     "owner": "src/financial_brain/learning/sequential_ope.py", "owner_symbol": "evaluate_sequential_policy",
     "implementations": ["src/financial_brain/learning/trajectory.py", "src/financial_brain/learning/off_policy.py", "tests/test_sequential_ope.py", "docs/research/sequential-off-policy-evaluation-v1.md"],
     "boundary": "Research-only TIS/PDIS/SNIS evaluator requires full per-step action distributions and complete episodes, reports ESS and an episode-level empirical-Bernstein PDIS interval, and abstains on support/weight/uncertainty failures. It assumes independent episodes and is not wired to prospective RL promotion."},
    {"id": "retraining_selection_decision_ledger", "category": "learning",
     "owner": "src/financial_brain/learning/retraining_decisions.py", "owner_symbol": "RetrainingDecisionLedger",
     "implementations": ["src/financial_brain/learning/policy_registry.py", "tests/test_retraining_decisions.py", "docs/research/retraining-selection-decision-ledger-v1.md"],
     "boundary": "Durable append-only ledger distinguishes scheduled and performance-triggered retrain selections, verifies metric threshold breach, prevents trigger reuse, and counts every accepted request. It does not schedule, invoke training or reconcile against external retrainer runs."},
    {"id": "strategy_identity_lifecycle", "category": "strategy", "owner": "src/financial_brain/forward_edge/registry.py",
     "owner_symbol": "StrategySpec", "implementations": ["src/financial_brain/forward_edge/strategy_adapter.py", "src/financial_brain/forward_edge/parameter_freeze.py"],
     "boundary": "Canonical version, benchmark, status-transition and paper eligibility registry. AlgorithmSpec remains the algorithm behavior/clock contract."},
    {"id": "strategy_candidate_catalogue", "category": "strategy", "owner": "src/financial_brain/forward_edge/eligibility.py",
     "owner_symbol": "build_catalogue", "implementations": ["src/financial_brain/forward_edge/strategy_inventory.py", "docs/sources/algorithm-source-registry.json", "docs/trials/ledger.jsonl"],
     "boundary": "Enumerates current source candidates and protected historical trials with explicit status; candidate presence does not imply paper eligibility or validated edge."},
    {"id": "paired_paper_sleeve_evaluation", "category": "evaluation", "owner": "src/financial_brain/forward_edge/paired_paper.py",
     "owner_symbol": "compare_paper_sleeves", "implementations": ["src/financial_brain/forward_edge/paired_controls.py"],
     "boundary": "Compares automatic and human-reviewed paper outcomes over one frozen eligible signal set; requires cash outcomes for abstentions and never authenticates actors or promotes a strategy."},
    {"id": "mf_paper_lot_accounting", "category": "ledger", "owner": "src/financial_brain/paper/mf_lot_book.py",
     "owner_symbol": "subscribe/redeem/account_snapshot", "implementations": ["src/financial_brain/paper/mf_folio_book.py", "src/financial_brain/paper/mf_exit_loads.py", "src/financial_brain/paper/mf_redemption_constraints.py", "src/financial_brain/providers/mf_scheme_terms.py", "src/financial_brain/storage/schema.sql"],
     "boundary": "Durable folio-scoped paper MF cash and FIFO purchase-lot accounting with event idempotency, source-hashed exit-load schedules, effective-dated terms, evidence-backed legacy-folio reconciliation and fail-closed redemption restrictions. It consumes supplied NAVs and does not verify ownership evidence with a registrar or model tax, live settlement or production orders."},
    {"id": "algorithm_behavior_spec", "category": "strategy", "owner": "src/financial_brain/strategies/specs.py",
     "owner_symbol": "AlgorithmSpec", "implementations": ["src/financial_brain/strategies/families.py", "src/financial_brain/strategies/execution_rules.py"],
     "boundary": "Algorithm clock, cost, order, abstention and behavior specification; not promotion status or portfolio selection."},
    {"id": "trade_admissibility_gate", "category": "execution", "owner": "src/financial_brain/kernel/trade_admissibility.py",
     "owner_symbol": "evaluate_trade_admissibility", "implementations": ["src/financial_brain/kernel/net_ev.py", "src/financial_brain/kernel/execution_feasibility.py", "src/financial_brain/kernel/entry_constraints.py", "src/financial_brain/kernel/trade_economics_receipt.py", "src/financial_brain/kernel/probability_calibration.py", "src/financial_brain/forward_edge/parameter_freeze.py"],
     "boundary": "Combines registered strategy freezes, paper budget/session/instrument/approval checks, entry-zone/TTL checks, execution evidence, costed net EV, a matching itemized target/stop/cash economics receipt, and versioned OOT probability scoring into research/paper decision evidence. Missing or mismatched receipts cannot pass. It is not wired into the forward session runner, has no OOT forecast cohort yet, and never authorizes broker orders."},
    {"id": "prospective_strategy_adapter", "category": "strategy", "owner": "src/financial_brain/forward_edge/strategy_adapter.py",
     "owner_symbol": "StrategyAdapter", "implementations": ["src/financial_brain/forward_edge/registry.py"],
     "boundary": "Adapts approved strategy versions into prospective session decisions; legacy paper strategies remain separate runtime owners."},
    {"id": "kite_provider_adapter", "category": "feed", "owner": "src/financial_brain/providers/kite_data.py",
     "owner_symbol": "quote/candles", "implementations": ["src/financial_brain/providers/kite.py", "src/financial_brain/ingest/kite_history.py", "src/financial_brain/ingest/kite_live.py", "src/financial_brain/ingest/kite_minute.py"],
     "boundary": "Read-only Kite provider access and provider-specific history/live ingesters. No module infers use rights."},
    {"id": "nse_bse_amfi_provider_adapters", "category": "feed", "owner": "src/financial_brain/providers/",
     "owner_symbol": "source-specific provider modules", "implementations": ["src/financial_brain/ingest/"],
     "boundary": "Provider and ingestion modules listed under module_inventory own their source-specific fetch/parse behavior; entitlement remains separately owned."},
    {"id": "market_event_normalization", "category": "feed", "owner": "src/financial_brain/forward_edge/market_data.py",
     "owner_symbol": "normalize_kite_quote", "implementations": ["src/financial_brain/forward_edge/market_events.py"],
     "boundary": "Normalize source packets and preserve event/receive/availability clocks; does not establish provider permission."},
    {"id": "market_data_entitlement", "category": "feed", "owner": "src/financial_brain/forward_edge/data_permissions.py",
     "owner_symbol": "DataPermission", "implementations": ["src/financial_brain/forward_edge/data_gate.py", "src/financial_brain/forward_edge/session_runner.py", "src/financial_brain/paper/intraday_runner.py"],
     "boundary": "Source/use-scoped permission state and runtime enforcement; provider terms are supplied and reviewed externally."},
    {"id": "quote_archive", "category": "feed", "owner": "src/financial_brain/forward_edge/quote_archive.py",
     "owner_symbol": "QuoteArchive", "implementations": ["src/financial_brain/forward_edge/market_data.py", "src/financial_brain/paper/intraday_runner.py"],
     "boundary": "Normalized append-only quote-event archive; legacy raw DuckDB quote archive is a separate migration/source store."},
    {"id": "index_forecast_market_contract", "category": "forecasting",
     "owner": "src/financial_brain/forecasting/index_market.py", "owner_symbol": "build_15m_bars/forward_return",
     "implementations": ["src/financial_brain/forecasting/index_15m.py"],
     "boundary": "Owns effective-dated index identity, point-in-time complete index bars and same-session labels; the research module owns leakage-safe features and evaluation utilities, not option routing or performance claims."},
    {"id": "streaming_ohlcv_aggregation", "category": "features",
     "owner": "src/financial_brain/features/streaming_bars.py", "owner_symbol": "StreamingOHLCVAggregator",
     "implementations": ["tests/test_streaming_bars.py", "docs/research/streaming-ohlcv-aggregation-v1.md"],
     "boundary": "Session-scoped normalized-minute aggregation for 1m/5m/15m/30m/1h/day with explicit watermark, availability, missing-minute, source-ID and session-stub evidence. It does not ingest provider packets, fill gaps, or revise finalized bars."},
    {"id": "broker_oms", "category": "oms", "owner": "src/financial_brain/execution/oms/engine.py",
     "owner_symbol": "OrderManagementSystem", "implementations": ["src/financial_brain/execution/oms/kite_broker.py", "src/financial_brain/execution/oms/journal.py", "src/financial_brain/execution/oms/reconcile.py"],
     "boundary": "Broker order lifecycle and reconciliation. Forward paper simulation and kernel simulated OMS have separate scopes."},
    {"id": "offline_broker_order_preflight", "category": "execution",
     "owner": "src/financial_brain/forward_edge/broker_dry_run.py",
     "owner_symbol": "BrokerDryRunLedger.verify",
     "implementations": ["src/financial_brain/forward_edge/approvals.py",
                         "src/financial_brain/forward_edge/portfolio_risk.py",
                         "tests/test_broker_dry_run.py"],
     "boundary": "Offline-only idempotent order preflight with frozen instrument eligibility, cumulative exposure limits, expiring source-hashed margin evidence, and externally trusted signed human approval. It creates no broker client, network call or physical order; supplied margin data is not independently authenticated by this module."},
    {"id": "production_launch_readiness_gate", "category": "deployment",
     "owner": "src/financial_brain/forward_edge/release.py",
     "owner_symbol": "evaluate_production_launch",
     "implementations": ["scripts/profit_readiness.py", "docs/edge-program/launch-gates.v1.json",
                         "tests/test_launch_gates.py", "tests/test_profit_readiness.py"],
     "boundary": "Combines source-derived data-rights, compliance, liquidity, cash/position, unresolved-order and forward-evidence states with fail-closed unknown handling. Reports GREEN/AMBER/RED readiness but cannot authorize launch while physical order routing is disabled."},
    {"id": "paper_session_operational_authorization", "category": "deployment",
     "owner": "src/financial_brain/forward_edge/operational_authorization.py",
     "owner_symbol": "authorize_paper_session",
     "implementations": ["src/financial_brain/forward_edge/approvals.py",
                         "src/financial_brain/forward_edge/session_runner.py",
                         "src/financial_brain/paper/intraday_runner.py",
                         "src/financial_brain/paper/intraday.py", "src/financial_brain/cli.py",
                         "src/financial_brain/paper/options_forward.py",
                         "tests/test_operational_authorization.py", "tests/test_phase5_intraday_runner.py",
                         "tests/test_phase5_intraday_paper.py", "tests/test_paper_options_forward.py",
                         "docs/edge-program/paper-operational-authorization-contract.md"],
     "boundary": "Exact-scope signed human approval binds a frozen paper-session plan, hashed capital-source evidence, allocated capital, hard loss limits, session window and hashed emergency runbook, independently of strategy validation scores. ForwardSessionRunner enforces this for LIVE_PAPER start/restart and trade-entry decisions/orders with a process-local latch while allowing monitoring and exits. Legacy paper-intraday live mode requires the same exact-scope plan before ledger creation or quote polling, revalidates at market open, applies approved capital/loss limits, and halts new entries at session end while managing exits. Prospective options_forward intents require per-intent signed plans, persist authorization proof, reserve overlap risk against account/session limits and reject premium debit above the approved per-trade cap. Emits no broker order. Separate derivatives-subledger package/fill APIs remain unbound; source/runbook documents are not independently authenticated, emergency procedures are not fully executed/drilled, and deployed identity lifecycle remains external."},
    {"id": "paper_champion_staged_rollback", "category": "deployment",
     "owner": "src/financial_brain/forward_edge/champion_governance.py",
     "owner_symbol": "ChampionGovernanceStore",
     "implementations": ["src/financial_brain/forward_edge/approvals.py",
                         "src/financial_brain/execution/oms/engine.py",
                         "tests/test_forward_edge_champion_governance.py", "tests/test_oms.py"],
     "boundary": "Hash-chained paper champion transitions pin the separate live-release digest. Rollback enters SAFE_HOLD and can dispatch staged IDs to the durable paper OMS, which trips the account-wide paper kill switch, reconciles by client tag, requests cancellation and requires broker-polled terminal state. The governance layer binds returned order states to journal-event digests but does not independently authenticate a substitute OMS implementation or wire drift/outage/accounting monitors. Physical broker writes remain disabled."},
    {"id": "forward_paper_oms", "category": "oms", "owner": "src/financial_brain/forward_edge/session_runner.py",
     "owner_symbol": "ForwardSessionRunner", "implementations": ["src/financial_brain/forward_edge/durable.py", "src/financial_brain/forward_edge/execution_scenario.py"],
     "boundary": "Normalized prospective-session paper intent, simulated fill and durable evidence lifecycle; no broker submission."},
    {"id": "legacy_intraday_paper_oms", "category": "oms", "owner": "src/financial_brain/paper/intraday_runner.py",
     "owner_symbol": "run_live/run_replay", "implementations": ["src/financial_brain/paper/intraday.py", "src/financial_brain/paper/ledger.py"],
     "boundary": "Existing intraday Kite quote loop and its local paper engine/ledger; not merged with ForwardSessionRunner evidence."},
    {"id": "kernel_simulated_oms", "category": "oms", "owner": "src/financial_brain/kernel/oms.py",
     "owner_symbol": "simulated event OMS", "implementations": ["src/financial_brain/kernel/paper_account.py", "src/financial_brain/kernel/fills.py"],
     "boundary": "Kernel-level deterministic simulated order/account events. Not broker OMS or forward session persistence."},
    {"id": "canonical_portfolio_ledger", "category": "ledger", "owner": "src/financial_brain/portfolio/canonical_ledger.py",
     "owner_symbol": "canonical event ledger", "implementations": ["src/financial_brain/portfolio/legacy_migration.py"],
     "boundary": "Consolidated event accounting and P&L promotion gate; migrated historical gaps remain unresolved rather than synthesized."},
    {"id": "forward_session_evidence_journal", "category": "ledger", "owner": "src/financial_brain/forward_edge/durable.py",
     "owner_symbol": "DurableSessionJournal", "implementations": ["src/financial_brain/forward_edge/session_runner.py", "src/financial_brain/forward_edge/session_state.py"],
     "boundary": "Append-only audit/event persistence for normalized forward sessions, not the user's legacy paper book."},
    {"id": "legacy_paper_book_ledger", "category": "ledger", "owner": "src/financial_brain/paper/ledger.py",
     "owner_symbol": "paper ledger API", "implementations": ["src/financial_brain/paper/intraday_runner.py", "src/financial_brain/paper/ledger.py"],
     "boundary": "Legacy intraday paper trade/book storage; canonical portfolio migration is the consolidated accounting target."},
    {"id": "signals_and_opportunities", "category": "signals", "owner": "src/financial_brain/opportunity/engine.py",
     "owner_symbol": "opportunity decision engine", "implementations": ["src/financial_brain/signals/watch.py", "src/financial_brain/forward_edge/signal_trace.py"],
     "boundary": "Candidate generation/ranking is separate from strategy registry, execution eligibility and trader presentation."},
    {"id": "paper_signal_renderer", "category": "renderer", "owner": "src/financial_brain/paper/signals.py",
     "owner_symbol": "render", "implementations": ["src/financial_brain/paper/board.py", "src/financial_brain/paper/live_view.py"],
     "boundary": "Legacy paper signal/report outputs. The live dashboard snapshot publisher is a separate live-view contract."},
    {"id": "trader_cockpit", "category": "renderer", "owner": "src/financial_brain/forward_edge/cockpit.py",
     "owner_symbol": "render_cockpit", "implementations": ["src/financial_brain/forward_edge/pnl_dashboard.py", "src/financial_brain/forward_edge/trader_dashboard.py", "src/financial_brain/forward_edge/order_blotter.py", "src/financial_brain/forward_edge/session_timeline.py"],
     "boundary": "Forward-edge trader cockpit projections derive public claim labels from evidence classes, distinguish historical/replay forecasts and local paper simulation from broker profit, verify dashboard snapshot digests, and provide no broker control surface."},
    {"id": "cli_output", "category": "output", "owner": "src/financial_brain/cli.py",
     "owner_symbol": "fb command router", "implementations": ["src/financial_brain/commands/"],
     "boundary": "Command output and operator actions; command modules remain subordinate implementations."},
    {"id": "api_and_mcp_outputs", "category": "output", "owner": "src/financial_brain/interfaces/gateway.py",
     "owner_symbol": "read-only gateway contracts", "implementations": ["src/financial_brain/interfaces/mcp_server.py", "src/financial_brain/api/"],
     "boundary": "Read-only API/MCP query and rendering surfaces; broker order write endpoints are out of scope."}
]


def module_inventory() -> list[dict[str, str]]:
    rows: dict[str, str] = {}

    def add(path: Path, role: str) -> None:
        relative = path.relative_to(ROOT).as_posix()
        if path.name != "__init__.py" and path.is_file():
            rows[relative] = role

    for path in (ROOT / "src/financial_brain/strategies").glob("*.py"):
        add(path, "strategy_source_or_contract")
    for folder, role in (("providers", "provider_adapter"), ("ingest", "feed_ingester"),
                         ("forecasting", "index_forecast_or_evaluation"),
                         ("evaluation", "strategy_research_or_evaluation"),
                         ("research", "research_or_strategy_research"),
                         ("decisions", "decision_support_or_output"),
                         ("signals", "signal_generation"),
                         ("opportunity", "opportunity_generation_or_memory"),
                         ("patterns", "technical_pattern_strategy_or_report"),
                         ("regime", "regime_signal_or_risk_model"),
                         ("forward_edge", "forward_trading_contract_or_support"),
                         ("risk", "risk_decision_or_control"),
                         ("portfolio", "portfolio_allocation_or_accounting"),
                         ("execution", "execution_or_cost_model"),
                         ("costs", "transaction_cost_model"),
                         ("learning", "offline_learning_or_bandit"),
                         ("execution/oms", "broker_oms_component"), ("paper", "paper_engine_or_output"),
                         ("interfaces", "api_or_mcp_output"), ("api", "api_output"),
                         ("commands", "command_output")):
        for path in (ROOT / "src/financial_brain" / folder).glob("*.py"):
            add(path, role)
    explicit = [
        "src/financial_brain/forward_edge/registry.py", "src/financial_brain/forward_edge/strategy_adapter.py",
        "src/financial_brain/forward_edge/parameter_freeze.py", "src/financial_brain/forward_edge/market_data.py",
        "src/financial_brain/forward_edge/market_events.py", "src/financial_brain/forward_edge/quote_archive.py",
        "src/financial_brain/forward_edge/data_permissions.py", "src/financial_brain/forward_edge/data_gate.py",
        "src/financial_brain/forward_edge/session_runner.py", "src/financial_brain/forward_edge/durable.py",
        "src/financial_brain/forward_edge/execution_scenario.py", "src/financial_brain/forward_edge/cockpit.py",
        "src/financial_brain/forward_edge/pnl_dashboard.py", "src/financial_brain/forward_edge/order_blotter.py",
        "src/financial_brain/forward_edge/session_timeline.py", "src/financial_brain/forward_edge/signal_trace.py",
        "src/financial_brain/strategies/specs.py", "src/financial_brain/strategies/families.py",
        "src/financial_brain/strategies/execution_rules.py", "src/financial_brain/portfolio/canonical_ledger.py",
        "src/financial_brain/portfolio/legacy_migration.py", "src/financial_brain/kernel/oms.py",
        "src/financial_brain/kernel/paper_account.py", "src/financial_brain/kernel/fills.py",
        "src/financial_brain/kernel/batch20c_strategies.py", "src/financial_brain/kernel/batch20e_strategies.py",
        "src/financial_brain/kernel/strategy_primitives.py", "src/financial_brain/kernel/strategy_sdk.py",
        "src/financial_brain/kernel/strategy_state.py", "src/financial_brain/kernel/execution_model.py",
        "src/financial_brain/kernel/execution_tools.py", "src/financial_brain/kernel/ledger.py",
        "src/financial_brain/kernel/trade_admissibility.py",
        "src/financial_brain/kernel/entry_constraints.py",
        "src/financial_brain/kernel/trade_economics_receipt.py",
        "src/financial_brain/kernel/probability_calibration.py",
        "src/financial_brain/kernel/ledger.py", "src/financial_brain/opportunity/engine.py",
        "src/financial_brain/signals/watch.py", "src/financial_brain/paper/board.py",
        "src/financial_brain/paper/live_view.py", "src/financial_brain/paper/signals.py",
        "src/financial_brain/cli.py", "src/financial_brain/agents/research_budget.py",
        "src/financial_brain/agents/research_strategy_dsl.py",
    ]
    for relative in explicit:
        path = ROOT / relative
        add(path, "canonical_contract_or_signal_output")
    # Every file defining a renderer, publisher, emitter or notification sender is enumerated.
    for path in (ROOT / "src/financial_brain").rglob("*.py"):
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if any(token in source for token in ("def render", "def publish", "def emit", "def send_")):
            add(path, "signal_report_or_trader_renderer")
    for path in (ROOT / "src/financial_brain").rglob("*.py"):
        name = path.name.lower()
        if "ledger" in name or "journal" in name:
            add(path, "ledger_or_journal")
    return [{"capability_id": f"module:{path}", "path": path,
             "module_role": role, "module_owner": path} for path, role in sorted(rows.items())]


def build() -> dict:
    from financial_brain.forward_edge.strategy_inventory import build_strategy_inventory

    strategy_inventory = build_strategy_inventory(ROOT)
    strategy_candidates = [
        {"strategy_id": row.strategy_id, "status": row.eligibility, "strategy_class": row.strategy_class,
         "source_ref": row.source_ref, "source_sha256": row.source_sha256,
         "canonical_owner": "src/financial_brain/forward_edge/eligibility.py::build_catalogue"}
        for row in strategy_inventory.rows
    ]
    return {
        "schema": "fb.capability_ownership.v1",
        "scope": "Trader-core capabilities and implementation modules; human review routing is recorded separately in CODEOWNERS.",
        "generated_by": "scripts/capability_ownership.py",
        "capabilities": CAPABILITIES,
        "strategy_candidates": strategy_candidates,
        "strategy_catalogue_sha256": strategy_inventory.catalogue_sha256,
        "module_inventory": module_inventory(),
        "known_unresolved_boundaries": [
            "AlgorithmSpec and StrategySpec identities, hashes, clocks and promotion states are not synchronized by one registry.",
            "Provider adapters in providers/ingest are individually scoped; license/effective-use status remains governed by purpose-specific permission objects.",
            "Broker OMS, kernel simulated OMS, forward prospective paper OMS and legacy intraday paper OMS remain separate persistence/execution domains.",
            "Legacy paper books are not yet fully reconciled into canonical portfolio accounting; source gaps are explicitly unresolved.",
            "The repository-wide Python source inventory is broader than this trader-core map; generated module inventory is intentionally limited to named trader capability areas."
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    current = json.dumps(build(), indent=2, ensure_ascii=False) + "\n"
    if args.write:
        OUTPUT.write_text(current, encoding="utf-8", newline="\n")
        print(f"wrote {OUTPUT}")
        return 0
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != current:
            print("capability ownership inventory is stale")
            return 1
        print(f"capability ownership inventory verified ({len(CAPABILITIES)} contracts, {len(module_inventory())} modules)")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
