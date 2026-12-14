import pytest

pytest.importorskip("duckdb")
from financia2.execution.paper_broker import PaperBroker
from financia2.risk.engine import OrderIntent, RiskEngine, RiskLimits
from financia2.storage.duckdb_store import DuckDBStore


def test_paper_order_persists_and_charges_fee(tmp_path):
    store = DuckDBStore(tmp_path / "paper.duckdb", memory_limit="512MB", threads=1)
    broker = PaperBroker(store, RiskEngine(RiskLimits(max_order_notional=1000,
        max_position_fraction=0.5, max_portfolio_exposure_fraction=0.8)), fees_bps=10, slippage_bps=0)
    broker.initialize_balances({"USDT": 1000})
    result = broker.place_order(OrderIntent("BTC/USDT", "buy", 1, 100), portfolio_equity=1000, gross_exposure=0)
    assert result["status"] == "FILLED_PAPER"
    assert broker.balances()["BTC"] == 1
    assert broker.balances()["USDT"] == pytest.approx(899.9)
    assert store.fetchone("SELECT COUNT(*) FROM trading.paper_orders")[0] == 1
    store.close()
