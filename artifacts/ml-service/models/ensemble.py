"""
Ensemble of ARIMA, XGBoost and LSTM next-day return forecasts.

Weights: half equal-weight, half proportional to each model's out-of-sample
skill (directional accuracy above 50%). A model with no measurable skill keeps
a share of the equal part instead of dropping to zero, and when no model beats
a coin flip the weights are simply equal.

Forecast path: the blended next-day return, then ARIMA's multi-step drift for
later days. The band is +/- 1.96 x daily volatility x sqrt(days), from the
stock's realized volatility.
"""
import numpy as np

from models.metrics import FLAT_THRESHOLD, direction_of

NAMES = ["ARIMA", "XGBoost", "NeuralNet"]


def _weights(models: list[dict]) -> np.ndarray:
    das = np.array([m.get("directionalAccuracy", 0.5) or 0.5 for m in models], dtype=float)
    usable = np.array([m.get("error") is None for m in models], dtype=float)
    if usable.sum() == 0:
        return np.ones(len(models)) / len(models)
    equal = usable / usable.sum()
    skill = np.clip(das - 0.5, 0, None) * usable
    if skill.sum() == 0:
        return equal
    return 0.5 * equal + 0.5 * skill / skill.sum()


def combine(arima: dict, xgb: dict, nn: dict, current_price: float,
            daily_vol: float = 0.015, steps: int = 30) -> dict:
    models = [arima, xgb, nn]
    w = _weights(models)

    returns = np.array([float(m.get("predicted_return") or 0.0) for m in models])
    blended = float(np.dot(w, returns))
    direction = direction_of(blended)

    # Agreement: share of usable models pointing the same way as the ensemble.
    usable = [m for m in models if m.get("error") is None]
    agree = sum(1 for m in usable if m.get("direction") == direction)
    model_agreement = int(round(100 * agree / len(usable))) if usable else 0

    confidence = float(np.dot(w, [m.get("confidence", 50.0) for m in models]))
    if usable and agree == len(usable) and direction != "HOLD":
        confidence += 3.0
    confidence = round(min(95.0, max(50.0, confidence)), 2)

    # Path: day 1 from the blend, later days follow ARIMA's day-to-day drift.
    arima_pts = arima.get("forecastPoints") or []
    path = [current_price * (1 + blended)]
    for k in range(1, steps):
        if k < len(arima_pts) and arima_pts[k - 1]["value"]:
            step = arima_pts[k]["value"] / arima_pts[k - 1]["value"]
        else:
            step = 1.0
        path.append(path[-1] * step)

    vol = max(float(daily_vol), 1e-4)
    points = []
    for k, value in enumerate(path, 1):
        band = float(1.96 * vol * np.sqrt(k))
        points.append({"day": k, "value": round(value, 2),
                       "lower": round(value * (1 - band), 2),
                       "upper": round(value * (1 + band), 2)})

    def wavg(key):
        vals = [(wi, m.get(key)) for wi, m in zip(w, models) if m.get(key) is not None]
        total = sum(wi for wi, _ in vals)
        return round(sum(wi * v for wi, v in vals) / total, 4) if total else None

    return {
        "model": "Ensemble",
        "description": "Accuracy-weighted blend of ARIMA, XGBoost and LSTM next-day return forecasts.",
        "weights": {name: round(float(x), 4) for name, x in zip(NAMES, w)},
        "nextDay": round(path[0], 2),
        "nextWeek": round(path[min(4, steps - 1)], 2),
        "nextMonth": round(path[-1], 2),
        "predicted_return": round(blended, 6),
        "direction": direction,
        "confidence": confidence,
        "rmse": wavg("rmse"),
        "mae": wavg("mae"),
        "mape": None,
        "directionalAccuracy": wavg("directionalAccuracy"),
        "modelAgreement": model_agreement,
        "forecastPoints": points,
        "flatThreshold": FLAT_THRESHOLD,
    }
