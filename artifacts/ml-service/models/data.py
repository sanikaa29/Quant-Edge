"""
Market data for the ML service.

Daily OHLCV history comes from Yahoo Finance (NSE tickers, e.g. RELIANCE.NS)
and is cached in memory and on disk. If Yahoo Finance is unreachable, or
DATA_SOURCE=simulated is set, a deterministic simulated series is used instead
and every response is marked with source="simulated", so simulated numbers are
never mistaken for real ones.

The current price is the last close of the same history the models use (or the
latest live tick from the API server when one has arrived), so forecasts,
returns and P&L are all measured against one consistent price.
"""
import logging
import os
import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

STOCKS = {
    "RELIANCE":    {"company": "Reliance Industries",          "sector": "Energy",      "base": 2850},
    "TCS":         {"company": "Tata Consultancy Services",    "sector": "Technology",  "base": 3920},
    "HDFCBANK":    {"company": "HDFC Bank",                    "sector": "Financials",  "base": 1720},
    "INFY":        {"company": "Infosys",                      "sector": "Technology",  "base": 1820},
    "ICICIBANK":   {"company": "ICICI Bank",                   "sector": "Financials",  "base": 1240},
    "HINDUNILVR":  {"company": "Hindustan Unilever",           "sector": "Consumer",    "base": 2560},
    "ITC":         {"company": "ITC",                          "sector": "Consumer",    "base": 460},
    "SBIN":        {"company": "State Bank of India",          "sector": "Financials",  "base": 820},
    "BHARTIARTL":  {"company": "Bharti Airtel",                "sector": "Telecom",     "base": 1460},
    "KOTAKBANK":   {"company": "Kotak Mahindra Bank",          "sector": "Financials",  "base": 1780},
    "LT":          {"company": "Larsen & Toubro",              "sector": "Industrials", "base": 3650},
    "AXISBANK":    {"company": "Axis Bank",                    "sector": "Financials",  "base": 1080},
    "BAJFINANCE":  {"company": "Bajaj Finance",                "sector": "Financials",  "base": 7200},
    "ASIANPAINT":  {"company": "Asian Paints",                 "sector": "Consumer",    "base": 2850},
    "MARUTI":      {"company": "Maruti Suzuki",                "sector": "Auto",        "base": 12400},
    "SUNPHARMA":   {"company": "Sun Pharmaceutical",           "sector": "Healthcare",  "base": 1680},
    "TITAN":       {"company": "Titan Company",                "sector": "Consumer",    "base": 3450},
    "HCLTECH":     {"company": "HCL Technologies",             "sector": "Technology",  "base": 1620},
    "NTPC":        {"company": "NTPC",                         "sector": "Utilities",   "base": 390},
    "TMPV":        {"company": "Tata Motors Passenger Vehicles", "sector": "Auto",      "base": 400},   # was TATAMOTORS until Oct 2025
    "ULTRACEMCO":  {"company": "UltraTech Cement",             "sector": "Materials",   "base": 10800},
    "NESTLEIND":   {"company": "Nestle India",                 "sector": "Consumer",    "base": 2480},
    "POWERGRID":   {"company": "Power Grid Corporation",       "sector": "Utilities",   "base": 340},
    "M&M":         {"company": "Mahindra & Mahindra",          "sector": "Auto",        "base": 2650},
    "BAJAJ-AUTO":  {"company": "Bajaj Auto",                   "sector": "Auto",        "base": 9200},
    "WIPRO":       {"company": "Wipro",                        "sector": "Technology",  "base": 540},
    "ADANIPORTS":  {"company": "Adani Ports",                  "sector": "Industrials", "base": 1380},
    "INDUSINDBK":  {"company": "IndusInd Bank",                "sector": "Financials",  "base": 1450},
    "TECHM":       {"company": "Tech Mahindra",                "sector": "Technology",  "base": 1560},
    "TATASTEEL":   {"company": "Tata Steel",                   "sector": "Materials",   "base": 160},
    "ADANIENT":    {"company": "Adani Enterprises",            "sector": "Industrials", "base": 2800},
    "APOLLOHOSP":  {"company": "Apollo Hospitals",             "sector": "Healthcare",  "base": 6400},
    "BAJAJFINSV":  {"company": "Bajaj Finserv",                "sector": "Financials",  "base": 1680},
    "BPCL":        {"company": "Bharat Petroleum",             "sector": "Energy",      "base": 620},
    "BRITANNIA":   {"company": "Britannia Industries",         "sector": "Consumer",    "base": 5400},
    "CIPLA":       {"company": "Cipla",                        "sector": "Healthcare",  "base": 1480},
    "COALINDIA":   {"company": "Coal India",                   "sector": "Energy",      "base": 440},
    "DIVISLAB":    {"company": "Divi's Laboratories",          "sector": "Healthcare",  "base": 3800},
    "DRREDDY":     {"company": "Dr. Reddy's Laboratories",     "sector": "Healthcare",  "base": 6200},
    "EICHERMOT":   {"company": "Eicher Motors",                "sector": "Auto",        "base": 4600},
    "GRASIM":      {"company": "Grasim Industries",            "sector": "Materials",   "base": 2350},
    "HDFCLIFE":    {"company": "HDFC Life Insurance",          "sector": "Financials",  "base": 680},
    "HEROILMOTOCO": {"company": "Hero MotoCorp",              "sector": "Auto",        "base": 4800},
    "HINDALCO":    {"company": "Hindalco Industries",          "sector": "Materials",   "base": 620},
    "JSWSTEEL":    {"company": "JSW Steel",                    "sector": "Materials",   "base": 880},
    "ONGC":        {"company": "Oil & Natural Gas Corporation","sector": "Energy",      "base": 280},
    "SBILIFE":     {"company": "SBI Life Insurance",           "sector": "Financials",  "base": 1650},
    "TATACONSUM":  {"company": "Tata Consumer Products",       "sector": "Consumer",    "base": 1150},
    "SHRIRAMFIN":  {"company": "Shriram Finance",              "sector": "Financials",  "base": 2700},
    "TRENT":       {"company": "Trent",                        "sector": "Consumer",    "base": 5800},
}


# ── Settings ─────────────────────────────────────────────────────────────────
DATA_SOURCE = os.getenv("DATA_SOURCE", "yahoo").lower()      # "yahoo" or "simulated"
CACHE_TTL_SECONDS = int(os.getenv("MARKET_DATA_CACHE_TTL", "3600"))
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", ".cache", "ohlcv")
HISTORY_YEARS = 5   # enough for 252-day models, 200-day averages and backtests
SIM_DAYS = 1300     # fixed simulated length, so every window comes from the same series

_cache: dict[str, tuple[float, pd.DataFrame]] = {}
_lock = threading.Lock()
_yahoo_failed_until: dict[str, float] = {}  # Retry each ticker independently.


MARKET_INDEX = "^NSEI"   # NIFTY 50


# Old NSE symbols that still resolve to their new listing (e.g. holdings saved before a rename).
RENAMED_SYMBOLS = {"TATAMOTORS": "TMPV"}


def _clean_symbol(symbol: str) -> str:
    sym = symbol.replace(".NS", "").upper()
    return RENAMED_SYMBOLS.get(sym, sym)


canonical_symbol = _clean_symbol


def _yahoo_ticker(symbol: str) -> str:
    sym = _clean_symbol(symbol)
    return sym if sym.startswith("^") else f"{sym}.NS"


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten yfinance output to lowercase open/high/low/close/volume columns."""
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    df.index = pd.to_datetime(df.index).tz_localize(None)
    df.index.name = "date"
    return df.dropna()


def _disk_path(symbol: str) -> str:
    return os.path.join(CACHE_DIR, f"{_clean_symbol(symbol).replace('^', 'IDX_')}.csv")


def _load_yahoo(symbol: str):
    """Fetch about five years of daily history, using the in-memory and disk caches."""
    key = _clean_symbol(symbol)
    now = time.time()

    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]

    path = _disk_path(symbol)
    if os.path.exists(path) and now - os.path.getmtime(path) < CACHE_TTL_SECONDS:
        df = pd.read_csv(path, index_col="date", parse_dates=True)
        with _lock:
            _cache[key] = (now, df)
        return df

    with _lock:
        if now < _yahoo_failed_until.get(key, 0.0):
            return None
        _yahoo_failed_until.pop(key, None)

    try:
        import yfinance as yf
        raw = yf.download(_yahoo_ticker(symbol), period=f"{HISTORY_YEARS}y", interval="1d",
                          auto_adjust=True, progress=False, threads=False)
        if raw is None or raw.empty:
            raise ValueError("no rows returned")
        df = _normalize(raw)
        os.makedirs(CACHE_DIR, exist_ok=True)
        df.to_csv(path)
        with _lock:
            _cache[key] = (now, df)
        return df
    except Exception as exc:
        log.warning("Yahoo Finance unavailable for %s (%s); using simulated data", symbol, exc)
        # Fall back to a stale disk copy if there is one; it is still real data.
        if os.path.exists(path):
            return pd.read_csv(path, index_col="date", parse_dates=True)
        with _lock:
            _yahoo_failed_until[key] = now + 300
        return None


def _simulated(symbol: str, days: int) -> pd.DataFrame:
    """Deterministic simulated OHLCV series, used only when real data is unavailable."""
    info = STOCKS.get(_clean_symbol(symbol), {"base": 24000 if symbol.startswith("^") else 1000})
    seed = sum(ord(c) * (i + 1) for i, c in enumerate(_clean_symbol(symbol))) % 2**32
    rng = np.random.default_rng(seed)

    path = np.cumprod(1 + rng.normal(0.0003, 0.015, days))
    closes = info["base"] * path / path[-1]   # anchored so the latest close equals the reference price
    spread = closes * 0.012
    opens = closes + rng.uniform(-0.4, 0.4, days) * spread
    highs = np.maximum(opens, closes) + rng.uniform(0, 0.6, days) * spread
    lows = np.minimum(opens, closes) - rng.uniform(0, 0.6, days) * spread
    dates = pd.bdate_range(end=pd.Timestamp(datetime.utcnow().date()), periods=days, name="date")
    return pd.DataFrame({
        "open": opens.round(2), "high": highs.round(2), "low": lows.round(2),
        "close": closes.round(2), "volume": rng.integers(200_000, 2_000_000, days),
    }, index=dates)


def get_ohlcv(symbol: str, days: int = 252) -> pd.DataFrame:
    """Last `days` trading days of OHLCV for a symbol (real data when available).

    The returned frame carries .name = symbol and .attrs["source"] = "yahoo" or "simulated".
    """
    df = None if DATA_SOURCE == "simulated" else _load_yahoo(symbol)
    source = "yahoo"
    if df is None or len(df) < min(days, 60):
        df, source = _simulated(symbol, max(days, SIM_DAYS)), "simulated"

    out = df.tail(days).copy()
    out.name = symbol
    out.attrs["source"] = source
    return out


def get_history(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Daily history between two dates (used by backtests)."""
    df = None if DATA_SOURCE == "simulated" else _load_yahoo(symbol)
    if df is not None:
        out = df.loc[pd.Timestamp(start):pd.Timestamp(end)].copy()
        if len(out) > 20:
            out.name, out.attrs["source"] = symbol, "yahoo"
            return out
    n = max(30, int(np.busday_count(pd.Timestamp(start).date(), pd.Timestamp(end).date())))
    out = _simulated(symbol, n)
    out.index = pd.bdate_range(start=start, periods=n, name="date")
    out.name, out.attrs["source"] = symbol, "simulated"
    return out


def get_market_index(days: int = 252) -> pd.DataFrame:
    """NIFTY 50 index history, used for the market-wide regime."""
    return get_ohlcv(MARKET_INDEX, days=days)


def get_data_source(symbol: str) -> str:
    return get_ohlcv(symbol, days=60).attrs.get("source", "simulated")


def _live_tick(symbol: str):
    try:
        from models.live_data import live_prices
        return live_prices.get(_clean_symbol(symbol))
    except Exception:
        return None


def get_current_price(symbol: str) -> float:
    """Latest live tick if one has arrived, otherwise the last close of the model history."""
    tick = _live_tick(symbol)
    if tick:
        return float(tick)
    return float(get_ohlcv(symbol, days=60)["close"].iloc[-1])


def get_day_open_price(symbol: str) -> float:
    """Open of the latest session, used for today's P&L."""
    return float(get_ohlcv(symbol, days=60)["open"].iloc[-1])


def list_symbols():
    return list(STOCKS.keys())


def get_stock_info(symbol: str) -> dict:
    return STOCKS.get(_clean_symbol(symbol), {"company": symbol, "sector": "Unknown", "base": 1000})
