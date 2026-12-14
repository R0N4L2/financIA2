import pytest

pl = pytest.importorskip("polars")
from financia2.data.contracts import validate_ohlcv


def test_rejects_bad_ohlcv():
    frame = pl.DataFrame({"timestamp": [1], "open": [-1.0], "high": [2.0],
                          "low": [0.5], "close": [1.0], "volume": [10.0]})
    with pytest.raises(ValueError):
        validate_ohlcv(frame)
