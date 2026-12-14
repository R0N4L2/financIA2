from financia2.risk.engine import Decision, OrderIntent, RiskContext, RiskEngine, RiskLimits


def engine():
    return RiskEngine(RiskLimits(max_order_notional=500, max_position_fraction=0.2,
                                 max_portfolio_exposure_fraction=0.8))


def context():
    return RiskContext(equity=10_000, cash=5_000, base_balance=2,
                       spread_bps=5, market_data_age_seconds=1)


def test_rejects_negative_quantity():
    result = engine().evaluate(OrderIntent("BTC/USDT", "buy", -1, 100), context())
    assert result.decision == Decision.REJECT
    assert "NON_POSITIVE_OR_NON_FINITE_QUANTITY" in result.reasons


def test_rejects_order_over_notional_limit():
    result = engine().evaluate(OrderIntent("BTC/USDT", "buy", 6, 100), context())
    assert result.decision == Decision.REJECT
    assert "MAX_ORDER_NOTIONAL_EXCEEDED" in result.reasons


def test_approves_valid_small_order():
    result = engine().evaluate(OrderIntent("BTC/USDT", "buy", 1, 100), context())
    assert result.decision == Decision.APPROVE
    assert result.order_notional == 100


def test_rejects_stale_data():
    ctx = RiskContext(equity=10_000, cash=5_000, market_data_age_seconds=100)
    result = engine().evaluate(OrderIntent("BTC/USDT", "buy", 1, 100), ctx)
    assert "STALE_MARKET_DATA" in result.reasons



def test_sell_can_reduce_exposure_after_daily_loss_limit():
    ctx = RiskContext(equity=10_000, cash=100, base_balance=5,
                      gross_exposure=9_500, daily_pnl=-500,
                      spread_bps=5, market_data_age_seconds=1)
    result = engine().evaluate(OrderIntent("BTC/USDT", "sell", 1, 100), ctx)
    assert result.decision == Decision.APPROVE


def cvar_engine():
    return RiskEngine(RiskLimits(max_order_notional=5_000, max_position_fraction=0.5,
                                 max_portfolio_exposure_fraction=0.8, max_position_cvar_fraction=0.02))


def cvar_context(cvar, position=0.0):
    return RiskContext(equity=10_000, cash=5_000, base_balance=2, current_position_value=position,
                       gross_exposure=position, spread_bps=5, market_data_age_seconds=1, cvar_99_1d=cvar)


def test_cvar_check_approves_within_limit():
    # (0 + 2000) * 0.08 = 160 <= 10000 * 0.02 = 200
    result = cvar_engine().evaluate(OrderIntent("BTC/USDT", "buy", 20, 100), cvar_context(0.08))
    assert result.decision == Decision.APPROVE


def test_cvar_check_rejects_including_existing_position():
    # (1000 + 2000) * 0.08 = 240 > 200
    result = cvar_engine().evaluate(OrderIntent("BTC/USDT", "buy", 20, 100), cvar_context(0.08, 1_000))
    assert result.decision == Decision.REJECT
    assert "MAX_POSITION_CVAR_EXCEEDED" in result.reasons


def test_cvar_check_rejects_invalid_estimates_for_buys():
    for bad in (float("nan"), float("inf"), -0.01):
        result = cvar_engine().evaluate(OrderIntent("BTC/USDT", "buy", 1, 100), cvar_context(bad))
        assert result.decision == Decision.REJECT
        assert "INVALID_TAIL_RISK_ESTIMATE" in result.reasons


def test_cvar_check_never_blocks_sells():
    for cvar in (0.9, float("nan")):
        result = cvar_engine().evaluate(OrderIntent("BTC/USDT", "sell", 1, 100), cvar_context(cvar, 5_000))
        assert result.decision == Decision.APPROVE


def test_cvar_none_keeps_previous_behaviour():
    result = cvar_engine().evaluate(OrderIntent("BTC/USDT", "buy", 40, 100), cvar_context(None))
    assert result.decision == Decision.APPROVE


def test_default_cvar_limit_binds_before_position_fraction():
    from financia2.risk.engine import Decision, OrderIntent, RiskContext, RiskEngine, RiskLimits

    limits = RiskLimits.from_settings({"max_order_notional": 10_000, "max_position_cvar_fraction": 0.005})
    engine = RiskEngine(limits)
    intent = OrderIntent("BTC/USDT", "buy", 0.009, 100_000.0)  # 900 = 9% of equity, under the 10% cap
    calm = engine.evaluate(intent, RiskContext(equity=10_000, cash=5_000, cvar_99_1d=0.03))
    wild = engine.evaluate(intent, RiskContext(equity=10_000, cash=5_000, cvar_99_1d=0.08))
    assert calm.decision == Decision.APPROVE  # 900 * 3% = 27 <= 50
    assert wild.decision == Decision.REJECT and "MAX_POSITION_CVAR_EXCEEDED" in wild.reasons  # 72 > 50
