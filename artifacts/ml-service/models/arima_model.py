"""
ARIMA forecast on log closing prices (statsmodels).

The order (p, 1, q) is chosen by AIC on the training period. Parameters are
estimated on the first 80% of the history and then applied, unchanged, to the
last 20% to produce genuine one-step-ahead forecasts for evaluation. The final
forecast refits the chosen order on the full history.
"""
import warnings

import numpy as np
import pandas as pd
from statsmodels.tsa.arima.model import ARIMA

from models.metrics import model_result, neutral_result, regression_metrics

warnings.filterwarnings("ignore")
ORDERS = [(p, 1, q) for p in (0, 1, 2) for q in (0, 1, 2) if (p, q) != (0, 0)]
_order_cache: dict[tuple[str, str], tuple] = {}


def _choose_order(symbol: str, train_log: pd.Series) -> tuple:
    key = (symbol, str(train_log.index[-1].date()))
    if key not in _order_cache:
        best, best_aic = (1, 1, 1), np.inf
        for order in ORDERS:
            try:
                aic = ARIMA(train_log.values, order=order).fit().aic
                if aic < best_aic:
                    best, best_aic = order, aic
            except Exception:
                continue
        _order_cache[key] = best
    return _order_cache[key]


def forecast(df: pd.DataFrame, steps: int = 30) -> dict:
    symbol = getattr(df, "name", "unknown")
    closes = df["close"].astype(float)
    if len(closes) < 120:
        return neutral_result("ARIMA", "Not enough history to fit")

    try:
        log_p = np.log(closes)
        split = int(len(log_p) * 0.8)
        order = _choose_order(symbol, log_p.iloc[:split])

        # Out-of-sample evaluation: train-period parameters applied to the whole series.
        train_fit = ARIMA(log_p.iloc[:split].values, order=order).fit()
        applied = train_fit.apply(log_p.values)
        one_step = applied.get_prediction(start=split, end=len(log_p) - 1).predicted_mean
        prev = log_p.values[split - 1:-1]
        pred_ret = np.exp(one_step - prev) - 1
        actual_ret = np.exp(log_p.values[split:] - prev) - 1
        metrics = regression_metrics(actual_ret, pred_ret)

        # Forecast: refit on all data.
        fit = ARIMA(log_p.values, order=order).fit()
        fc = fit.get_forecast(steps=steps)
        mean = np.exp(fc.predicted_mean)
        ci = np.exp(fc.conf_int(alpha=0.05))
        current = float(closes.iloc[-1])
        expected_return = float(mean[0] / current - 1)

        points = [{"day": i + 1, "value": round(float(m), 2),
                   "lower": round(float(lo), 2), "upper": round(float(hi), 2)}
                  for i, (m, lo, hi) in enumerate(zip(mean, ci[:, 0], ci[:, 1]))]

        return model_result(
            "ARIMA", expected_return, current, metrics,
            description=f"ARIMA{order} on log closing prices, order chosen by AIC.",
            order=str(order),
            nextWeek=round(float(mean[min(4, steps - 1)]), 2),
            nextMonth=round(float(mean[-1]), 2),
            forecastPoints=points,
        )
    except Exception as exc:
        return neutral_result("ARIMA", str(exc))
