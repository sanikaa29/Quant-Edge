"""
Walk-forward backtest engine.

At each monthly rebalance date the strategy only sees data from before that
date:
  1. Signal (optional): for each stock, an ARIMA and/or XGBoost model is fitted
     on the trailing two years and predicts the next-day return. Stocks with a
     negative prediction are left out for the month.
  2. Weights: the chosen optimizer (max Sharpe, min variance or HRP) is run on
     the trailing six months of returns of the selected stocks.
  3. The portfolio is held until the next rebalance; 0.1% transaction cost is
     charged on turnover.

All results, including the model comparison table, come from actual runs of
this engine; nothing is scaled or estimated. LSTM is not retrained at every
rebalance (too slow for an interactive backtest), so "neural" runs the
optimizer without an ML filter and says so in the result notes.
"""
import logging
import math
import os
import warnings

import numpy as np
import pandas as pd
import requests
from scipy.optimize import minimize

from models.data import MARKET_INDEX, get_history
from models.optimization import hrp_optimize, markowitz_optimize

log = logging.getLogger(__name__)
warnings.filterwarnings("ignore")   # statsmodels convergence chatter during repeated refits

INITIAL_CAPITAL = 1_000_000
RISK_FREE = 0.065
COST_RATE = 0.001          # 0.1% of traded value
WEIGHT_LOOKBACK = 126      # trading days used to estimate weights
SIGNAL_LOOKBACK = 504      # trading days used to fit signal models
MIN_HISTORY = 60


# ── Weights ──────────────────────────────────────────────────────────────────

def _min_variance(rets: pd.DataFrame) -> np.ndarray:
    n = rets.shape[1]
    cov = rets.cov().values * 252
    res = minimize(lambda w: w @ cov @ w, np.ones(n) / n, method="SLSQP",
                   bounds=[(0, 1)] * n, constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}])
    w = np.clip(res.x, 0, None)
    return w / w.sum()


def _weights(method: str, rets: pd.DataFrame) -> dict:
    cols = list(rets.columns)
    if len(cols) == 1:
        return {cols[0]: 1.0}
    try:
        if method in ("risk_parity", "hrp"):
            w = hrp_optimize(cols, rets)["weights"]
        elif method == "min_variance":
            w = dict(zip(cols, _min_variance(rets)))
        else:  # max_sharpe / markowitz
            w = markowitz_optimize(cols, rets, RISK_FREE)["weights"]
        total = sum(w.values())
        if total > 0:
            return {s: float(v) / total for s, v in w.items()}
    except Exception as exc:
        log.warning("optimizer failed (%s); using equal weights", exc)
    return {s: 1 / len(cols) for s in cols}


# ── Signals (fitted only on data before the rebalance date) ──────────────────

def _xgb_signal(df: pd.DataFrame) -> float:
    from models.xgboost_model import FEATURES, _new_model, build_features
    feat = build_features(df)
    train = feat.dropna()
    if len(train) < 100 or feat[FEATURES].iloc[[-1]].isna().any(axis=None):
        return 0.0
    model = _new_model()
    model.set_params(n_estimators=150)
    model.fit(train[FEATURES], train["target"])
    return float(model.predict(feat[FEATURES].iloc[[-1]])[0])


def _arima_signal(df: pd.DataFrame) -> float:
    from statsmodels.tsa.arima.model import ARIMA
    try:
        log_p = np.log(df["close"].astype(float).values)
        fc = ARIMA(log_p, order=(1, 1, 1)).fit().forecast(1)[0]
        return float(math.exp(fc - log_p[-1]) - 1)
    except Exception:
        return 0.0


# ── Metrics ──────────────────────────────────────────────────────────────────

def _metrics(strat: pd.Series, bench: pd.Series) -> dict:
    equity = (1 + strat).cumprod()
    years = len(strat) / 252
    total = equity.iloc[-1] - 1
    cagr = equity.iloc[-1] ** (1 / years) - 1 if years > 0 else 0.0
    vol = strat.std() * np.sqrt(252)
    excess = strat - RISK_FREE / 252
    downside = strat[strat < 0].std() * np.sqrt(252)
    sharpe = excess.mean() * 252 / vol if vol > 0 else 0.0
    sortino = excess.mean() * 252 / downside if downside > 0 else 0.0
    dd = equity / equity.cummax() - 1
    max_dd = dd.min()

    cov = np.cov(strat, bench)
    beta = cov[0, 1] / cov[1, 1] if cov[1, 1] > 0 else 0.0
    alpha = (strat.mean() - RISK_FREE / 252 - beta * (bench.mean() - RISK_FREE / 252)) * 252
    active = strat - bench
    ir = active.mean() / active.std() * np.sqrt(252) if active.std() > 0 else 0.0

    monthly = (1 + strat).resample("ME").prod() - 1
    wins = strat[strat > 0].sum()
    losses = -strat[strat < 0].sum()
    bench_total = (1 + bench).prod() - 1

    r = lambda x, n=2: round(float(x), n)
    return {
        "totalReturn": r(total * 100), "benchmarkReturn": r(bench_total * 100),
        "cagr": r(cagr * 100), "annualizedVol": r(vol * 100),
        "sharpeRatio": r(sharpe), "sortinoRatio": r(sortino),
        "maxDrawdown": r(max_dd * 100), "calmarRatio": r(cagr / abs(max_dd)) if max_dd < 0 else 0.0,
        "alpha": r(alpha * 100), "beta": r(beta), "informationRatio": r(ir),
        "winRate": int(round((monthly > 0).mean() * 100)) if len(monthly) else 0,
        "profitFactor": r(wins / losses) if losses > 0 else 0.0,
    }


# ── Engine ───────────────────────────────────────────────────────────────────

def _load_prices(symbols, start, end):
    fetch_start = (pd.Timestamp(start) - pd.Timedelta(days=int(SIGNAL_LOOKBACK * 1.5))).strftime("%Y-%m-%d")
    frames, sources = {}, set()
    for sym in symbols:
        df = get_history(sym, fetch_start, end)
        frames[sym] = df
        sources.add(df.attrs.get("source", "simulated"))
    closes = pd.DataFrame({s: f["close"] for s, f in frames.items()}).dropna()
    return frames, closes, ("simulated" if "simulated" in sources else "yahoo")


def _simulate(closes, frames, start, method, signal, signal_cache):
    rets = closes.pct_change().fillna(0)
    period = rets.loc[pd.Timestamp(start):]
    rebalance_dates = set(period.groupby(period.index.to_period("M")).head(1).index)

    weights = pd.Series(0.0, index=closes.columns)
    daily, history = [], []
    for date, row in period.iterrows():
        if date in rebalance_dates:
            past = closes.loc[:date].iloc[:-1]      # strictly before today
            selected = list(closes.columns)
            if signal != "none":
                preds = {}
                for sym in closes.columns:
                    key = (signal, sym, date)
                    if key not in signal_cache:
                        hist = frames[sym].loc[:date].iloc[:-1].tail(SIGNAL_LOOKBACK)
                        if signal == "ensemble":
                            a = signal_cache.setdefault(("arima", sym, date), _arima_signal(hist))
                            x = signal_cache.setdefault(("xgboost", sym, date), _xgb_signal(hist))
                            signal_cache[key] = (a + x) / 2
                        else:
                            signal_cache[key] = _arima_signal(hist) if signal == "arima" else _xgb_signal(hist)
                    preds[sym] = signal_cache[key]
                selected = [s for s, p in preds.items() if p > 0]
            if selected:
                w = _weights(method, past[selected].pct_change().dropna().tail(WEIGHT_LOOKBACK))
                new = pd.Series(0.0, index=closes.columns)
                for s, v in w.items():
                    new[s] = v
            else:
                new = pd.Series(0.0, index=closes.columns)     # all signals negative: hold cash
            cost = COST_RATE * (new - weights).abs().sum()
            weights = new
            history.append({"date": date.strftime("%Y-%m-%d"),
                            "weights": {s: round(float(v), 4) for s, v in weights.items() if v > 0}})
        else:
            cost = 0.0
        day_ret = float((weights * row).sum()) - cost
        daily.append(day_ret)
        # Let weights drift with prices between rebalances.
        grown = weights * (1 + row)
        weights = grown / grown.sum() * weights.sum() if grown.sum() > 0 else weights
    return pd.Series(daily, index=period.index), history


def _benchmark(start, end, period_index, closes):
    idx = get_history(MARKET_INDEX, start, end)
    if idx.attrs.get("source") == "yahoo":
        bench = idx["close"].pct_change().reindex(period_index).fillna(0)
        return bench, "NIFTY 50"
    eq = closes.pct_change().fillna(0).mean(axis=1).reindex(period_index).fillna(0)
    return eq, "Equal-weight portfolio of the selected stocks"


def run_backtest(payload: dict) -> dict:
    symbols = [s.upper().replace(".NS", "") for s in payload.get("symbols", [])]
    start, end = payload.get("start_date", "2020-01-01"), payload.get("end_date", "2024-01-01")
    method = payload.get("optimization_method", "max_sharpe")
    requested = payload.get("forecast_model", "xgboost")
    signal = {"xgboost": "xgboost", "arima": "arima", "ensemble": "ensemble"}.get(requested, "none")
    notes = []
    if requested in ("neural", "lstm"):
        notes.append("LSTM is not retrained at each rebalance, so this run uses the optimizer without an ML filter.")
    if requested == "ensemble":
        notes.append("Ensemble signal averages ARIMA and XGBoost; LSTM is excluded from backtests for speed.")

    frames, closes, source = _load_prices(symbols, start, end)
    if len(closes.loc[pd.Timestamp(start):]) < MIN_HISTORY:
        raise ValueError("Not enough overlapping price history in the selected period")
    if source == "simulated":
        notes.append("Real market data was unavailable, so this backtest ran on simulated prices.")

    cache: dict = {}
    strat, history = _simulate(closes, frames, start, method, signal, cache)
    bench, bench_name = _benchmark(start, end, strat.index, closes)
    metrics = _metrics(strat, bench)

    # Model comparison: the same engine with each signal (actual runs, not estimates).
    comparison = []
    for label, sig in [("No ML filter", "none"), ("ARIMA", "arima"), ("XGBoost", "xgboost"), ("Ensemble", "ensemble")]:
        s = strat if sig == signal else _simulate(closes, frames, start, method, sig, cache)[0]
        m = _metrics(s, bench)
        comparison.append({"model": label, "cagr": m["cagr"], "sharpe": m["sharpeRatio"],
                           "maxDD": m["maxDrawdown"], "selected": sig == signal})
    bh = closes.pct_change().fillna(0).loc[pd.Timestamp(start):].mean(axis=1)
    m = _metrics(bh, bench)
    comparison.append({"model": "Equal-weight buy & hold", "cagr": m["cagr"], "sharpe": m["sharpeRatio"],
                       "maxDD": m["maxDrawdown"], "selected": False})

    equity = INITIAL_CAPITAL * (1 + strat).cumprod()
    bench_eq = INITIAL_CAPITAL * (1 + bench).cumprod()
    drawdown = (equity / equity.cummax() - 1) * 100
    monthly = ((1 + strat).resample("ME").prod() - 1) * 100

    last_weights = history[-1]["weights"] if history else {}
    return {
        **metrics,
        "benchmarkName": bench_name,
        "dataSource": source,
        "signalModel": signal,
        "rebalances": len(history),
        "notes": notes,
        "equityCurve": [{"date": d.strftime("%Y-%m-%d"), "strategy": round(float(s), 2),
                         "benchmark": round(float(b), 2), "drawdown": round(float(dd), 2)}
                        for d, s, b, dd in zip(equity.index, equity, bench_eq, drawdown)],
        "monthlyReturns": [{"year": d.year, "month": d.month, "return": round(float(v), 2)}
                           for d, v in monthly.items()],
        "portfolioWeights": [{"symbol": s, "weight": round(v * 100, 2),
                              "allocation": round(v * float(equity.iloc[-1]), 2)}
                             for s, v in sorted(last_weights.items(), key=lambda kv: -kv[1])],
        "modelComparison": comparison,
    }


def run_backtest_job(job_id, payload, webhook_url):
    log.info("Starting backtest job %s", job_id)
    try:
        response = {"id": job_id, "status": "completed", "results": run_backtest(payload)}
    except Exception as exc:
        log.exception("Backtest %s failed", job_id)
        response = {"id": job_id, "status": "failed", "error": str(exc)}

    headers = {}
    if os.getenv("ML_SERVICE_KEY"):
        headers["X-ML-Key"] = os.environ["ML_SERVICE_KEY"]
    try:
        requests.post(webhook_url, json=response, headers=headers, timeout=30).raise_for_status()
        log.info("Webhook delivered for job %s", job_id)
    except Exception as exc:
        log.error("Failed to deliver webhook for job %s: %s", job_id, exc)
