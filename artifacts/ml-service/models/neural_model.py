"""
LSTM next-day return forecast (PyTorch).

Input: 30-day windows of daily open, high, low and close returns plus volume change.
Target: the next day's close return. Scaling statistics come from the training
period only, the last 20% of windows are held out for evaluation, and accuracy
is measured on real (unscaled) returns.
"""
import os

import joblib
import numpy as np
import pandas as pd
import torch
import torch.nn as nn

from models.metrics import model_result, neutral_result, regression_metrics

torch.set_num_threads(1)
MODEL_VERSION = 2
WINDOW = 30
EPOCHS = 40
SAVE_DIR = os.path.join(os.path.dirname(__file__), "..", "saved_models")


class LSTMModel(nn.Module):
    def __init__(self, n_features: int, hidden: int = 32):
        super().__init__()
        self.lstm = nn.LSTM(n_features, hidden, batch_first=True)
        self.dropout = nn.Dropout(0.2)
        self.fc = nn.Linear(hidden, 1)

    def forward(self, x):
        _, (h, _) = self.lstm(x)
        return self.fc(self.dropout(h[-1])).squeeze(-1)


def _inputs(df: pd.DataFrame) -> pd.DataFrame:
    x = df[["open", "high", "low", "close"]].astype(float).pct_change()
    x["volume"] = df["volume"].astype(float).pct_change().clip(-5, 5)
    return x.replace([np.inf, -np.inf], np.nan)


def _windows(x: np.ndarray, y: np.ndarray):
    X = np.stack([x[i - WINDOW:i] for i in range(WINDOW, len(x) + 1)])
    Y = y[WINDOW - 1:]          # target of the window ending on row i-1 is the next-day return
    return X, Y


def _model_path(symbol: str) -> str:
    return os.path.join(SAVE_DIR, f"{symbol.replace('.NS', '')}_lstm_v{MODEL_VERSION}.pkl")


def forecast(df: pd.DataFrame, steps: int = 30) -> dict:
    symbol = getattr(df, "name", "unknown")
    x_df = _inputs(df)
    close = df["close"].astype(float)
    target = (close.shift(-1) / close - 1).values

    valid = x_df.notna().all(axis=1).values
    x_all, y_all = x_df.values[valid], target[valid]
    if len(x_all) < WINDOW + 100:
        return neutral_result("LSTM", "Not enough history to train")

    # The final window (ending today) has no target yet: it is the forecast input.
    X, Y = _windows(x_all, y_all)
    X_hist, Y_hist, X_latest = X[:-1], Y[:-1], X[-1:]
    split = int(len(X_hist) * 0.8)
    train_end = str(df.index[valid][WINDOW - 1 + split - 1].date())

    path = _model_path(symbol)
    saved = joblib.load(path) if os.path.exists(path) else None
    if saved is None or saved.get("train_end") != train_end or saved.get("n_features") != X.shape[2]:
        flat = X_hist[:split].reshape(-1, X.shape[2])
        x_mean, x_std = flat.mean(axis=0), flat.std(axis=0) + 1e-8
        y_mean, y_std = Y_hist[:split].mean(), Y_hist[:split].std() + 1e-8

        torch.manual_seed(42)
        model = LSTMModel(X.shape[2])
        opt = torch.optim.Adam(model.parameters(), lr=1e-3)
        loss_fn = nn.MSELoss()
        xt = torch.tensor((X_hist[:split] - x_mean) / x_std, dtype=torch.float32)
        yt = torch.tensor((Y_hist[:split] - y_mean) / y_std, dtype=torch.float32)
        model.train()
        for _ in range(EPOCHS):
            for idx in torch.randperm(len(xt)).split(64):
                opt.zero_grad()
                loss_fn(model(xt[idx]), yt[idx]).backward()
                opt.step()
        saved = {"state": model.state_dict(), "x_mean": x_mean, "x_std": x_std,
                 "y_mean": y_mean, "y_std": y_std, "train_end": train_end, "n_features": X.shape[2]}
        try:
            os.makedirs(SAVE_DIR, exist_ok=True)
            joblib.dump(saved, path)
        except OSError:
            pass

    model = LSTMModel(saved["n_features"])
    model.load_state_dict(saved["state"])
    model.eval()

    def predict(windows: np.ndarray) -> np.ndarray:
        with torch.no_grad():
            z = model(torch.tensor((windows - saved["x_mean"]) / saved["x_std"], dtype=torch.float32))
        return z.numpy() * saved["y_std"] + saved["y_mean"]

    metrics = regression_metrics(Y_hist[split:], predict(X_hist[split:]))
    expected_return = float(predict(X_latest)[0])

    return model_result("LSTM", expected_return, float(close.iloc[-1]), metrics,
                        description="PyTorch LSTM on 30-day windows of OHLC and volume changes, "
                                    "predicting the next-day close return.")
