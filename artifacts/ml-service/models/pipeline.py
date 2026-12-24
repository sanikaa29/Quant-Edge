"""
One forecasting pipeline shared by the API routes and the stock rankings,
so every screen shows the same numbers for the same stock.
"""
import logging
import threading
import time

import numpy as np

from models import ensemble
from models.arima_model import forecast as arima_forecast
from models.data import get_ohlcv, get_stock_info
from models.neural_model import forecast as lstm_forecast
from models.regime import detect_regime
from models.xgboost_model import forecast as xgb_forecast

log = logging.getLogger(__name__)
CACHE_TTL = 4 * 3600
HISTORY_DAYS = 756   # about three years of trading days for training and evaluation

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def forecast_symbol(symbol: str, use_cache: bool = True) -> dict:
    symbol = symbol.upper().replace(".NS", "")
    now = time.time()
    if use_cache:
        with _lock:
            hit = _cache.get(symbol)
        if hit and now - hit[0] < CACHE_TTL:
            return {**hit[1], "_cached": True}

    t0 = time.time()
    df = get_ohlcv(symbol, days=HISTORY_DAYS)
    current = float(df["close"].iloc[-1])
    daily_vol = float(df["close"].pct_change().tail(60).std())
    info = get_stock_info(symbol)

    arima = arima_forecast(df, steps=30)
    xgb = xgb_forecast(df, steps=30)
    lstm = lstm_forecast(df, steps=30)
    ens = ensemble.combine(arima, xgb, lstm, current, daily_vol=daily_vol if np.isfinite(daily_vol) else 0.015)

    result = {
        "symbol": symbol,
        "company": info.get("company", symbol),
        "sector": info.get("sector", "Unknown"),
        "currentPrice": round(current, 2),
        "priceDate": str(df.index[-1].date()),
        "dataSource": df.attrs.get("source", "simulated"),
        "arima": arima,
        "xgboost": xgb,
        "neuralNet": lstm,
        "ensemble": ens,
        "regime": detect_regime(df.tail(252)),
        "computedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "computeMs": round((time.time() - t0) * 1000),
    }
    with _lock:
        _cache[symbol] = (now, result)
        for key in [k for k, (ts, _) in _cache.items() if now - ts > CACHE_TTL]:
            del _cache[key]     # drop expired entries so the cache can't grow forever
    log.info("forecast for %s in %d ms (%s data)", symbol, result["computeMs"], result["dataSource"])
    return {**result, "_cached": False}
