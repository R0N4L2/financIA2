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
