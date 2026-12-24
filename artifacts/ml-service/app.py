"""
QUANTEDGE ML Service — Flask API for ML forecasting.
Endpoints:
  GET  /ml/healthz
  GET  /ml/forecast/<symbol>          — full 3-model + ensemble forecast
  GET  /ml/regime                     — NIFTY 50 market regime
  GET  /ml/regime/<symbol>            — single-stock regime
  GET  /ml/signals                    — signals for all held symbols
  GET  /ml/model-performance          — aggregate model accuracy stats
  POST /ml/forecast/batch             — multi-symbol forecasts
  POST /ml/optimize                   — portfolio optimization (Markowitz / HRP)
  GET  /ml/rankings                   — ensemble-ranked stock list
  POST /ml/build-portfolio            — auto-build optimized portfolio

Market data: daily NSE history from Yahoo Finance (see models/data.py), with a
clearly labelled simulated fallback when it is unavailable.

Access: when ML_SERVICE_KEY is set, every request except /ml/healthz must send
the same value in the X-ML-Key header (the API server does this automatically).
"""

import os
import sys
import time
import json
import logging

# Load the project-root .env (shared with the API server) when python-dotenv is installed.
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".env"))
except ImportError:
    pass

from flask import Flask, jsonify, request
from flask_cors import CORS

# ── Logging ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

# ── App ──────────────────────────────────────────────────────────────────────
app = Flask(__name__)
# The browser never calls this service directly; the API server proxies to it.
_origins = [o.strip() for o in os.getenv("ML_ALLOWED_ORIGINS", "").split(",") if o.strip()]
if _origins:
    CORS(app, origins=_origins)

ML_SERVICE_KEY = os.getenv("ML_SERVICE_KEY", "")
if not ML_SERVICE_KEY:
    log.warning("ML_SERVICE_KEY is not set: the ML service accepts requests from anyone who can reach it")


@app.before_request
def _check_service_key():
    if not ML_SERVICE_KEY or request.path == "/ml/healthz":
        return None
    import hmac
    if not hmac.compare_digest(request.headers.get("X-ML-Key", ""), ML_SERVICE_KEY):
        return jsonify({"error": "unauthorized"}), 401
    return None

# ── Models (lazy-imported to speed startup) ──────────────────────────────────
from models.data        import get_ohlcv, get_market_index, list_symbols
from models.pipeline    import forecast_symbol as pipeline_forecast
from models.regime        import detect_regime
from models.optimization  import optimize_portfolio, rank_stocks, build_portfolio
from models.monte_carlo   import run_monte_carlo
from models.stress_test   import run_stress_test

# ── Rankings cache (separate, longer TTL because ranking is expensive) ────────
_rankings_cache: dict = {"data": None, "timestamp": 0}
RANKINGS_CACHE_TTL = 14400  # 4 hours

# Start the WebSocket client to receive live prices from Node.js
from models.live_data import start_websocket_client_thread
start_websocket_client_thread()

import threading
from models.backtester import run_backtest_job

def _warmup_cache_bg():
    """Ranks all stocks on startup, then refreshes the rankings every RANKINGS_CACHE_TTL seconds."""
    while True:
        try:
            log.info("Ranking all stocks in the background...")
            t0 = time.time()
            _rankings_cache["data"] = rank_stocks()
            _rankings_cache["timestamp"] = time.time()
            log.info("Rankings refreshed in %.1fs", time.time() - t0)
        except Exception as e:
            log.error("Background ranking failed: %s", e)
        time.sleep(RANKINGS_CACHE_TTL)

# Trigger the background warmup thread immediately
threading.Thread(target=_warmup_cache_bg, daemon=True).start()

@app.route("/ml/backtest", methods=["POST"])
def trigger_backtest():
    payload = request.get_json(silent=True) or {}
    job_id = payload.get("id")
    if job_id is None or not payload.get("symbols"):
        return jsonify({"error": "id and symbols are required"}), 400
    webhook_url = payload.get("callback_url") or (os.getenv("NODE_API_URL", "http://localhost:3000") + "/api/backtests/callback")
    threading.Thread(target=run_backtest_job, args=(job_id, payload, webhook_url), daemon=True).start()
    return jsonify({"status": "accepted", "job_id": job_id})


def _run_forecast(symbol: str) -> dict:
    return pipeline_forecast(symbol)


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/ml/healthz")
def healthz():
    return jsonify({"status": "ok", "service": "ml"})


@app.route("/ml/quotes")
def quotes():
    """Latest close and open for every symbol, so the API server prices trades
    from the same history the models use (when no live ICICI feed is connected)."""
    out = {}
    for symbol in list_symbols():
        try:
            df = get_ohlcv(symbol, days=60)
            out[symbol] = {
                "price": round(float(df["close"].iloc[-1]), 2),
                "open": round(float(df["open"].iloc[-1]), 2),
                "prevClose": round(float(df["close"].iloc[-2]), 2),
                "date": str(df.index[-1].date()),
                "source": df.attrs.get("source", "simulated"),
            }
        except Exception as e:
            log.warning("quote error for %s: %s", symbol, e)
    return jsonify(out)


KNOWN_SYMBOLS = set(list_symbols())


@app.route("/ml/forecast/<symbol>")
def forecast_symbol(symbol: str):
    symbol = symbol.upper().strip().replace(".NS", "")
    if symbol not in KNOWN_SYMBOLS:
        return jsonify({"error": f"Unknown symbol: {symbol}"}), 404
    try:
        return jsonify(_run_forecast(symbol))
    except Exception as e:
        log.exception("forecast error for %s", symbol)
        return jsonify({"error": str(e)}), 500


@app.route("/ml/forecast/batch", methods=["POST"])
def forecast_batch():
    data    = request.get_json(silent=True) or {}
    symbols = [s.upper().strip() for s in data.get("symbols", [])]
    if not symbols:
        return jsonify({"error": "symbols list required"}), 400

    results = {}
    for symbol in [s for s in symbols if s.replace(".NS", "") in KNOWN_SYMBOLS][:10]:  # cap at 10
        try:
            results[symbol] = _run_forecast(symbol)
        except Exception as e:
            results[symbol] = {"error": str(e)}

    return jsonify(results)


@app.route("/ml/regime")
def regime_market():
    """Market regime from the NIFTY 50 index (or ?symbol=XYZ for a single stock)."""
    symbol = request.args.get("symbol", "").upper()
    try:
        df     = get_ohlcv(symbol, days=252) if symbol else get_market_index(days=252)
        result = detect_regime(df)
        result["basis"] = symbol or "NIFTY 50"
        result["dataSource"] = df.attrs.get("source", "simulated")
        return jsonify(result)
    except Exception as e:
        log.exception("regime error")
        return jsonify({"error": str(e)}), 500


@app.route("/ml/regime/<symbol>")
def regime_symbol(symbol: str):
    symbol = symbol.upper().strip()
    try:
        df     = get_ohlcv(symbol, days=252)
        result = detect_regime(df)
        result["symbol"] = symbol
        return jsonify(result)
    except Exception as e:
        log.exception("regime error for %s", symbol)
        return jsonify({"error": str(e)}), 500

@app.route("/ml/simulate/<symbol>")
def simulate_symbol(symbol: str):
    symbol = symbol.upper().strip()
    try:
        result = run_monte_carlo(symbol)
        if "error" in result:
            return jsonify(result), 400
        return jsonify(result)
    except Exception as e:
        log.exception("monte carlo error for %s", symbol)
        return jsonify({"error": str(e)}), 500

@app.route("/ml/stress-test/<symbol>")
def stress_test_symbol(symbol: str):
    symbol = symbol.upper().strip()
    try:
        result = run_stress_test(symbol)
        if "error" in result:
            return jsonify(result), 400
        return jsonify(result)
    except Exception as e:
        log.exception("stress test error for %s", symbol)
        return jsonify({"error": str(e)}), 500


@app.route("/ml/signals")
def signals():
    """
    Generate BUY/SELL/HOLD signals for a list of symbols.
    Query param: symbols=RELIANCE,TCS,HDFCBANK (comma-separated)
    Defaults to top 10 NIFTY stocks.
    """
    raw     = request.args.get("symbols", "")
    symbols = [s.upper().strip().replace(".NS", "") for s in raw.split(",") if s.strip()]
    symbols = [s for s in symbols if s in KNOWN_SYMBOLS]
    if not symbols:
        symbols = list_symbols()[:10]

    out = []
    for symbol in symbols:
        fc = {}
        try:
            fc = _run_forecast(symbol)
            ens = fc["ensemble"]
            action = (
                "BUY"  if ens["direction"] == "UP"  and ens["confidence"] >= 65 else
                "SELL" if ens["direction"] == "DOWN" and ens["confidence"] >= 65 else
                "HOLD"
            )
            forecast_return = (ens["nextWeek"] - fc["currentPrice"]) / fc["currentPrice"]
            out.append({
                "symbol":              symbol,
                "company":             fc["company"],
                "action":              action,
                "confidence":          ens["confidence"],
                "forecastReturn":      round(forecast_return * 100, 4),
                "regime":              fc["regime"]["regime"],
                "arimaContribution":   round(ens["weights"]["ARIMA"] * 100, 2),
                "lstmContribution":    round(ens["weights"]["NeuralNet"] * 100, 2),
                "xgboostContribution": round(ens["weights"]["XGBoost"] * 100, 2),
                "modelAgreement":      ens["modelAgreement"],
                "nextDay":             ens["nextDay"],
                "nextWeek":            ens["nextWeek"],
                "currentPrice":        fc["currentPrice"],
                "dataSource":          fc["dataSource"],
            })
        except Exception as e:
            log.warning("signal error for %s: %s", symbol, e)
            


    # Sort by confidence descending
    out.sort(key=lambda x: x["confidence"], reverse=True)
    return jsonify(out)


@app.route("/ml/model-performance")
def model_performance():
    """Aggregate model accuracy across a basket of stocks."""
    symbols = list_symbols()[:8]
    stats: dict = {
        "ARIMA":          {"rmse": [], "mae": [], "mape": [], "da": []},
        "XGBoost":        {"rmse": [], "mae": [], "mape": [], "da": []},
        "LSTM":           {"rmse": [], "mae": [], "mape": [], "da": []},
        "Ensemble":       {"rmse": [], "mae": [], "mape": [], "da": []},
    }

    for symbol in symbols:
        try:
            fc = _run_forecast(symbol)
            for model_key, model_name in [
                ("arima",    "ARIMA"),
                ("xgboost",  "XGBoost"),
                ("neuralNet","LSTM"),
                ("ensemble", "Ensemble"),
            ]:
                m = fc.get(model_key, {})
                s = stats[model_name]
                if m.get("error"):
                    continue
                if m.get("rmse") is not None: s["rmse"].append(m["rmse"])
                if m.get("mae") is not None:  s["mae"].append(m["mae"])
                if m.get("directionalAccuracy") is not None: s["da"].append(m["directionalAccuracy"])
        except Exception:
            log.exception("model-performance error for %s", symbol)

    result = []
    for model_name, s in stats.items():
        def avg(lst): return round(sum(lst) / len(lst), 4) if lst else 0
        result.append({
            "model":               model_name,
            "avgRmse":             avg(s["rmse"]),
            "avgMae":              avg(s["mae"]),
            "avgDirectionalAccuracy": avg(s["da"]),
        })

    result.sort(key=lambda x: -x["avgDirectionalAccuracy"])
    return jsonify({"models": result, "evaluatedOn": symbols,
                    "note": "Out-of-sample next-day return errors (percentage points) and directional accuracy."})


# ── Portfolio Optimization Routes ────────────────────────────────────────────

@app.route("/ml/optimize", methods=["POST"])
def optimize():
    """Portfolio optimization endpoint.

    Accepts JSON:
        {
            "symbols": ["RELIANCE", "TCS", ...],
            "method": "markowitz" | "hrp" | "both",
            "riskTolerance": "low" | "medium" | "high"
        }
    """
    data = request.get_json(silent=True) or {}
    symbols = [s.upper().strip() for s in data.get("symbols", [])]
    method = data.get("method", "both").lower()
    risk_tolerance = data.get("riskTolerance", "medium").lower()

    if not symbols or len(symbols) < 2:
        return jsonify({"error": "At least 2 symbols are required"}), 400

    if method not in ("markowitz", "hrp", "both"):
        return jsonify({"error": "method must be 'markowitz', 'hrp', or 'both'"}), 400

    # Map risk tolerance to risk-free rate
    risk_free_map = {"low": 0.08, "medium": 0.065, "high": 0.04}
    risk_free_rate = risk_free_map.get(risk_tolerance, 0.065)

    try:
        result = optimize_portfolio(symbols, method=method, risk_free_rate=risk_free_rate)
        result["riskTolerance"] = risk_tolerance
        result["riskFreeRate"] = risk_free_rate
        return jsonify(result)
    except Exception as e:
        log.exception("optimization error")
        return jsonify({"error": str(e)}), 500


@app.route("/ml/rankings")
def rankings():
    """Return all stocks ranked by ensemble forecast confidence.

    Results are cached for 10 minutes since forecasting all ~50 stocks is expensive.
    Query params:
        limit (int, optional): max number of results to return
    """
    now = time.time()

    # Check cache
    if _rankings_cache["data"] is not None:
        log.info("rankings cache hit")
        ranked = _rankings_cache["data"]
    else:
        return jsonify({"error": "ML Models are currently warming up in the background. Please try again in 1 minute."}), 503

    # Optional limit
    limit = request.args.get("limit", type=int)
    output = ranked[:limit] if limit and limit > 0 else ranked

    return jsonify({
        "rankings": output,
        "totalStocks": len(ranked),
        "returnedCount": len(output),
        "cachedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_rankings_cache["timestamp"])),
    })


@app.route("/ml/build-portfolio", methods=["POST"])
def build_portfolio_route():
    """Auto-build an optimized portfolio from top-ranked stocks.

    Accepts JSON:
        {
            "count": 10,
            "method": "hrp" | "markowitz",
            "riskTolerance": "low" | "medium" | "high"
        }
    """
    data = request.get_json(silent=True) or {}
    count = data.get("count", 10)
    method = data.get("method", "hrp").lower()
    risk_tolerance = data.get("riskTolerance", "medium").lower()

    if not isinstance(count, int) or count < 2:
        return jsonify({"error": "count must be an integer >= 2"}), 400

    if method not in ("markowitz", "hrp"):
        return jsonify({"error": "method must be 'markowitz' or 'hrp'"}), 400

    risk_free_map = {"low": 0.08, "medium": 0.065, "high": 0.04}
    risk_free_rate = risk_free_map.get(risk_tolerance, 0.065)

    try:
        now = time.time()
        if _rankings_cache["data"] is None:
            return jsonify({"error": "ML Models are currently warming up in the background. Please try again in 1 minute."}), 503

        result = build_portfolio(count=count, method=method, risk_free_rate=risk_free_rate, precomputed_rankings=_rankings_cache["data"])
        result["riskTolerance"] = risk_tolerance
        result["riskFreeRate"] = risk_free_rate
        return jsonify(result)
    except Exception as e:
        log.exception("build-portfolio error")
        return jsonify({"error": str(e)}), 500


# ── Run ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("ML_PORT", os.environ.get("PORT", 8000)))
    log.info("ML service starting on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False)
