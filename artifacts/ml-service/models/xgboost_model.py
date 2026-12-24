"""
XGBoost next-day return forecast.

Every feature on row t uses only data available at the close of day t, and the
target is the return from day t to day t+1. The model is trained on the first
80% of the history and evaluated on the remaining 20%, in time order, so the
reported metrics are out-of-sample.
"""
import os

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb

from models.metrics import model_result, neutral_result, regression_metrics

MODEL_VERSION = 2
FEATURES = [
    "ret_1", "ret_2", "ret_3", "ret_5",
    "ma5_gap", "ma10_gap", "ma20_gap",
    "vol_10", "range_pct", "volume_chg",
]
SAVE_DIR = os.path.join(os.path.dirname(__file__), "..", "saved_models")


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """Features known at the close of each day, plus the next-day return target."""
    close, volume = df["close"].astype(float), df["volume"].astype(float)
    ret = close.pct_change()

    feat = pd.DataFrame(index=df.index)
    feat["ret_1"] = ret
    feat["ret_2"] = ret.shift(1)
    feat["ret_3"] = ret.shift(2)
    feat["ret_5"] = close.pct_change(5)
    feat["ma5_gap"] = close / close.rolling(5).mean() - 1
    feat["ma10_gap"] = close / close.rolling(10).mean() - 1
    feat["ma20_gap"] = close / close.rolling(20).mean() - 1
    feat["vol_10"] = ret.rolling(10).std()
    feat["range_pct"] = (df["high"] - df["low"]) / close
    feat["volume_chg"] = volume.pct_change().replace([np.inf, -np.inf], np.nan)
    feat["target"] = close.shift(-1) / close - 1   # tomorrow's return (unknown on the last row)
    return feat


def _model_path(symbol: str) -> str:
    return os.path.join(SAVE_DIR, f"{symbol.replace('.NS', '')}_xgboost_v{MODEL_VERSION}.pkl")


def _new_model() -> xgb.XGBRegressor:
    return xgb.XGBRegressor(
        n_estimators=300, max_depth=3, learning_rate=0.03,
        subsample=0.8, colsample_bytree=0.8, min_child_weight=5,
        objective="reg:squarederror", random_state=42, n_jobs=1,
    )


def forecast(df: pd.DataFrame, steps: int = 30) -> dict:
    symbol = getattr(df, "name", "unknown")
    feat = build_features(df)
    train_rows = feat.dropna()
    if len(train_rows) < 100:
        return neutral_result("XGBoost", "Not enough history to train")

    X, y = train_rows[FEATURES], train_rows["target"]
    split = int(len(X) * 0.8)
    X_train, X_test, y_train, y_test = X.iloc[:split], X.iloc[split:], y.iloc[:split], y.iloc[split:]

    path = _model_path(symbol)
    model = None
    if os.path.exists(path):
        saved = joblib.load(path)
        if saved.get("features") == FEATURES and saved.get("train_end") == str(X_train.index[-1].date()):
            model = saved["model"]
    if model is None:
        model = _new_model()
        model.fit(X_train, y_train)
        try:
            os.makedirs(SAVE_DIR, exist_ok=True)
            joblib.dump({"model": model, "features": FEATURES,
                         "train_end": str(X_train.index[-1].date())}, path)
        except OSError:
            pass

    metrics = regression_metrics(y_test.values, model.predict(X_test))

    # The last row has today's features but no target yet: that is the forecast input.
    latest = feat[FEATURES].iloc[[-1]]
    if latest.isna().any(axis=None):
        return neutral_result("XGBoost", "Latest features incomplete")
    expected_return = float(model.predict(latest)[0])

    return model_result("XGBoost", expected_return, float(df["close"].iloc[-1]), metrics,
                        description="Gradient-boosted trees on lagged returns, moving-average gaps, "
                                    "volatility and volume, predicting the next-day return.")
