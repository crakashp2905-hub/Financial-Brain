from dataclasses import replace
from datetime import date

import pytest

from financial_brain.research.strategy_authorization import (
    AuthorizationScope,
    ExposureHypothesis,
    MarketAuthorization,
    OptionRight,
    PaperActionMask,
    PaperAuthorizationError,
    authorize_paper_action,
)
from financial_brain.research.strategy_grammar import InstrumentClass, OrderAction
from test_strategy_grammar import _grammar


def _candidate(asset_class, entry_action, exit_action, actions):
    grammar = _grammar()
    scope = replace(grammar.instrument_scope, asset_classes=(asset_class,))
    return replace(grammar, instrument_scope=scope,
                   entry=replace(grammar.entry, order_action=entry_action),
                   exit=replace(grammar.exit, order_action=exit_action),
                   allowed_order_actions=tuple(actions))


def _authorization(hypothesis, asset_class, actions):
    return MarketAuthorization(
        "paper-nse-research", AuthorizationScope.PAPER_RESEARCH_ONLY,
        "NSE", ("NSE",), (asset_class,), (), (hypothesis,), tuple(actions),
        "operator-review", "a" * 64, date(2026, 1, 1), date(2026, 12, 31),
    )


def _mask(asset_class, actions, option_rights=()):
    return PaperActionMask("paper-mask-v1", "NSE", ("NSE",), (asset_class,), tuple(actions),
                          tuple(option_rights), 250_000.0, 100.0)


def _authorize(grammar, authorization, mask, hypothesis, action, asset_class, *, right=None,
               notional=100_000.0, units=10.0, hedge_reference=None, venue="NSE", instrument="NSE:XYZ"):
    return authorize_paper_action(
        grammar, authorization, mask, hypothesis=hypothesis, action=action,
        market="NSE", venue=venue, instrument_id=instrument,
        instrument_class=asset_class, decision_date=date(2026, 11, 30),
        notional_inr=notional, units=units, option_right=right,
        hedge_reference=hedge_reference,
    )


def test_long_short_cash_and_hedge_hypotheses_need_matching_paper_actions():
    long_actions = (OrderAction.BUY, OrderAction.SELL)
    long_grammar = _candidate(InstrumentClass.EQUITY, *long_actions, long_actions)
    long_receipt = _authorize(long_grammar, _authorization(ExposureHypothesis.LONG, InstrumentClass.EQUITY,
                                                           long_actions),
                              _mask(InstrumentClass.EQUITY, long_actions), ExposureHypothesis.LONG,
                              OrderAction.BUY, InstrumentClass.EQUITY)
    assert len(long_receipt.receipt_sha256) == 64

    short_actions = (OrderAction.SELL_SHORT, OrderAction.BUY_TO_COVER)
    short_grammar = _candidate(InstrumentClass.EQUITY, *short_actions, short_actions)
    short = _authorize(short_grammar, _authorization(ExposureHypothesis.SHORT, InstrumentClass.EQUITY,
                                                      short_actions),
                        _mask(InstrumentClass.EQUITY, short_actions), ExposureHypothesis.SHORT,
                        OrderAction.SELL_SHORT, InstrumentClass.EQUITY)
    assert short.action is OrderAction.SELL_SHORT

    cash_actions = (OrderAction.HOLD, OrderAction.NO_TRADE)
    cash_grammar = _candidate(InstrumentClass.EQUITY, OrderAction.HOLD, OrderAction.HOLD, cash_actions)
    cash = _authorize(cash_grammar, _authorization(ExposureHypothesis.CASH, InstrumentClass.EQUITY,
                                                   cash_actions),
                      _mask(InstrumentClass.EQUITY, cash_actions), ExposureHypothesis.CASH,
                      OrderAction.NO_TRADE, InstrumentClass.EQUITY, notional=0.0, units=0.0)
    assert cash.notional_inr == cash.units == 0

    hedge_grammar = _candidate(InstrumentClass.FUTURE, OrderAction.BUY, OrderAction.SELL,
                               (OrderAction.BUY, OrderAction.SELL))
    hedge = _authorize(hedge_grammar, _authorization(ExposureHypothesis.HEDGE, InstrumentClass.FUTURE,
                                                     (OrderAction.BUY, OrderAction.SELL)),
                       _mask(InstrumentClass.FUTURE, (OrderAction.BUY, OrderAction.SELL)),
                       ExposureHypothesis.HEDGE, OrderAction.BUY, InstrumentClass.FUTURE,
                       hedge_reference="NIFTY_CASH")
    assert hedge.hypothesis is ExposureHypothesis.HEDGE
    hedge_second_reference = _authorize(
        hedge_grammar, _authorization(ExposureHypothesis.HEDGE, InstrumentClass.FUTURE,
                                     (OrderAction.BUY, OrderAction.SELL)),
        _mask(InstrumentClass.FUTURE, (OrderAction.BUY, OrderAction.SELL)),
        ExposureHypothesis.HEDGE, OrderAction.BUY, InstrumentClass.FUTURE,
        hedge_reference="BANKNIFTY_CASH",
    )
    assert hedge.receipt_sha256 != hedge_second_reference.receipt_sha256


@pytest.mark.parametrize(("hypothesis", "right"), ((ExposureHypothesis.LONG_CALL, OptionRight.CALL),
                                                      (ExposureHypothesis.LONG_PUT, OptionRight.PUT)))
def test_call_and_put_hypotheses_require_option_right_and_paper_mask(hypothesis, right):
    actions = (OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION)
    grammar = _candidate(InstrumentClass.OPTION, *actions, actions)
    receipt = _authorize(grammar, _authorization(hypothesis, InstrumentClass.OPTION, actions),
                         _mask(InstrumentClass.OPTION, actions, (right,)), hypothesis,
                         OrderAction.OPEN_LONG_OPTION, InstrumentClass.OPTION, right=right)
    assert receipt.option_right is right


def test_market_scope_and_action_masks_fail_closed_and_only_issue_paper_receipts():
    actions = (OrderAction.BUY, OrderAction.SELL)
    grammar = _candidate(InstrumentClass.EQUITY, *actions, actions)
    authorization = _authorization(ExposureHypothesis.LONG, InstrumentClass.EQUITY, actions)
    mask = _mask(InstrumentClass.EQUITY, actions)

    with pytest.raises(PaperAuthorizationError, match="outside market authorization"):
        _authorize(grammar, replace(authorization, instrument_ids=("NSE:OTHER",)), mask,
                   ExposureHypothesis.LONG, OrderAction.BUY, InstrumentClass.EQUITY)
    with pytest.raises(PaperAuthorizationError, match="paper-specific mask"):
        _authorize(grammar, authorization, _mask(InstrumentClass.EQUITY, (OrderAction.SELL,)),
                   ExposureHypothesis.LONG, OrderAction.BUY, InstrumentClass.EQUITY)
    with pytest.raises(PaperAuthorizationError, match="outside the strategy instrument scope"):
        _authorize(grammar, _authorization(ExposureHypothesis.LONG, InstrumentClass.OPTION, actions),
                   _mask(InstrumentClass.OPTION, actions, (OptionRight.CALL,)),
                   ExposureHypothesis.LONG, OrderAction.BUY, InstrumentClass.OPTION)
    with pytest.raises(PaperAuthorizationError, match="hedge reference"):
        _authorize(_candidate(InstrumentClass.FUTURE, *actions, actions),
                   _authorization(ExposureHypothesis.HEDGE, InstrumentClass.FUTURE, actions),
                   _mask(InstrumentClass.FUTURE, actions), ExposureHypothesis.HEDGE,
                   OrderAction.BUY, InstrumentClass.FUTURE)
    with pytest.raises(PaperAuthorizationError, match="paper research only"):
        replace(authorization, scope="LIVE")


def test_option_mask_cannot_authorize_short_option_or_wrong_right():
    actions = (OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION)
    grammar = _candidate(InstrumentClass.OPTION, *actions, actions)
    authorization = _authorization(ExposureHypothesis.LONG_CALL, InstrumentClass.OPTION, actions)
    mask = _mask(InstrumentClass.OPTION, actions, (OptionRight.CALL,))

    with pytest.raises(PaperAuthorizationError, match="must match an OPTION contract right"):
        _authorize(grammar, authorization, mask, ExposureHypothesis.LONG_CALL,
                   OrderAction.OPEN_LONG_OPTION, InstrumentClass.OPTION, right=OptionRight.PUT)

    with pytest.raises(PaperAuthorizationError, match="requires an OPTION instrument"):
        _authorize(_candidate(InstrumentClass.EQUITY, OrderAction.NO_TRADE, OrderAction.HOLD,
                              (OrderAction.NO_TRADE, OrderAction.HOLD)),
                   _authorization(ExposureHypothesis.LONG_CALL, InstrumentClass.EQUITY,
                                  (OrderAction.NO_TRADE, OrderAction.HOLD)),
                   _mask(InstrumentClass.EQUITY, (OrderAction.NO_TRADE, OrderAction.HOLD)),
                   ExposureHypothesis.LONG_CALL, OrderAction.NO_TRADE, InstrumentClass.EQUITY,
                   notional=0.0, units=0.0)


def test_option_contract_rejects_equity_buy_action_without_explicit_right():
    actions = (OrderAction.BUY, OrderAction.SELL)
    grammar = _candidate(InstrumentClass.OPTION, *actions, actions)
    authorization = _authorization(ExposureHypothesis.LONG, InstrumentClass.OPTION, actions)
    mask = _mask(InstrumentClass.OPTION, actions, (OptionRight.CALL,))
    with pytest.raises(PaperAuthorizationError, match="prohibits unsupported option actions"):
        _authorize(grammar, authorization, mask, ExposureHypothesis.LONG,
                   OrderAction.BUY, InstrumentClass.OPTION)


def test_short_option_actions_are_prohibited_even_if_a_combined_mask_contains_them():
    actions = (OrderAction.SELL_SHORT, OrderAction.BUY_TO_COVER)
    grammar = _candidate(InstrumentClass.OPTION, *actions, actions)
    authorization = MarketAuthorization(
        "paper-short-test", AuthorizationScope.PAPER_RESEARCH_ONLY, "NSE", ("NSE",),
        (InstrumentClass.OPTION, InstrumentClass.EQUITY), (), (ExposureHypothesis.SHORT,),
        actions, "operator-review", "b" * 64, date(2026, 1, 1), date(2026, 12, 31),
    )
    mask = PaperActionMask("mixed", "NSE", ("NSE",), (InstrumentClass.OPTION, InstrumentClass.EQUITY),
                           actions, (OptionRight.CALL,), 250_000.0, 100.0)
    with pytest.raises(PaperAuthorizationError, match="prohibits unsupported option actions"):
        _authorize(grammar, authorization, mask, ExposureHypothesis.SHORT,
                   OrderAction.SELL_SHORT, InstrumentClass.OPTION, right=OptionRight.CALL)
