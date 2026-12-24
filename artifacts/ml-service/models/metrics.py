"""
Shared evaluation and result formatting for the forecasting models.

All models forecast the next-day return. Metrics are computed on a held-out
test period that the model was not trained on:
  rmse / mae           error of the predicted daily return, in percentage points
  directionalAccuracy  share of test days where the predicted sign matched the actual sign
"""
import numpy as np

FLAT_THRESHOLD = 0.001   # |return| below 0.1% is treated as "no clear direction"


def regression_metrics(actual, predicted) -> dict:
    actual, predicted = np.asarray(actual, dtype=float), np.asarray(predicted, dtype=float)
    mask = np.isfinite(actual) & np.isfinite(predicted)
    actual, predicted = actual[mask], predicted[mask]
    if len(actual) == 0:
        return {"rmse": None, "mae": None, "directionalAccuracy": 0.5, "testSamples": 0}

    err = predicted - actual
    moved = actual != 0
    da = float(np.mean(np.sign(actual[moved]) == np.sign(predicted[moved]))) if moved.any() else 0.5
    return {
        "rmse": round(float(np.sqrt(np.mean(err ** 2))) * 100, 4),
        "mae": round(float(np.mean(np.abs(err))) * 100, 4),
        "directionalAccuracy": round(da, 4),
        "testSamples": int(len(actual)),
    }


def confidence_from_accuracy(da: float) -> float:
    """Map out-of-sample directional accuracy to a 50-95 confidence score (50 = coin flip)."""
    return round(min(95.0, max(50.0, 50 + (da - 0.5) * 100)), 2)


def direction_of(expected_return: float) -> str:
    if expected_return > FLAT_THRESHOLD:
        return "UP"
    if expected_return < -FLAT_THRESHOLD:
        return "DOWN"
    return "HOLD"


def model_result(name: str, expected_return: float, current_price: float, metrics: dict,
                 description: str = "", **extra) -> dict:
    predicted_price = current_price * (1 + expected_return)
    result = {
        "model": name,
        "description": description,
        "direction": direction_of(expected_return),
        "confidence": confidence_from_accuracy(metrics.get("directionalAccuracy", 0.5)),
        "predicted_return": round(expected_return, 6),
        "predicted_price": round(predicted_price, 2),
        "nextDay": round(predicted_price, 2),
        "rmse": metrics.get("rmse"),
        "mae": metrics.get("mae"),
        "mape": None,
        "directionalAccuracy": metrics.get("directionalAccuracy", 0.5),
        "testSamples": metrics.get("testSamples", 0),
        "metrics": metrics,
        "error": None,
    }
    result.update(extra)
    return result


def neutral_result(name: str, reason: str) -> dict:
    metrics = {"rmse": None, "mae": None, "directionalAccuracy": 0.5, "testSamples": 0}
    return {
        "model": name, "description": "", "direction": "HOLD", "confidence": 50.0,
        "predicted_return": 0.0, "predicted_price": None, "nextDay": None,
        "rmse": None, "mae": None, "mape": None, "directionalAccuracy": 0.5, "testSamples": 0,
        "metrics": metrics, "error": reason,
    }
