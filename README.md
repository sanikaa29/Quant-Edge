<h1 align="center">QuantEdge</h1>

<p align="center"><b>A full-stack quantitative investment platform for NIFTY 50 equities: forecasting, regime detection, portfolio optimization, backtesting and automated paper trading.</b></p>

<p align="center">React · TypeScript · Express · PostgreSQL · Python · PyTorch · XGBoost</p>

## Overview

QuantEdge brings the core workflow of a quantitative investment desk into a single web application.
Price forecasts from three independent models are combined into an ensemble, adjusted for the
current market regime, and used to construct optimized portfolios and generate buy, sell and hold
signals. Signals can be executed automatically against a paper-trading account, and every decision
is logged with the reasoning behind it.

The platform covers the 50 stocks of the NIFTY 50 index, and each new account starts with
₹10,00,000 in virtual capital. No real money is traded.

```
Market data → Forecasting (ARIMA · LSTM · XGBoost) → Ensemble → Regime detection
           → Portfolio optimization → Signals → Paper trading → Analytics and backtesting
```

## Features

- **Multi-model forecasting.** ARIMA, an LSTM network and XGBoost each forecast every stock, and an
  ensemble weights them by recent directional accuracy.
- **Market regime detection.** Classifies conditions as bull, bear, sideways, high volatility or
  low volatility from trend, momentum and realized volatility.
- **Portfolio optimization.** Markowitz mean-variance (maximum Sharpe ratio) and Hierarchical Risk
  Parity, with risk contribution per holding and automated portfolio construction from the
  highest-ranked stocks.
- **Explainable signals.** Every buy, sell or hold signal shows the contribution of each model, the
  regime and the optimizer, along with a confidence score.
- **Automated paper trading.** An auto-trading engine sizes positions, executes trades, updates
  holdings and records a full order and trade log.
- **Risk analysis.** Monte Carlo price simulation (2,000 paths), stress tests against historical
  crashes (2008, COVID-19, Black Monday, dot-com), value at risk and a portfolio health score.
- **Backtesting.** Strategy backtests over a chosen date range, model and optimization method, with
  equity curve, drawdown and monthly returns.
- **Real-time updates.** Prices stream to the browser over WebSockets, with an integration for the
  ICICI Direct Breeze API.
- **Analyst commentary.** Written summaries of signals and portfolio results, generated with Google
  Gemini from the model outputs. Commentary only explains results; it never produces forecasts.

## Architecture

```mermaid
flowchart LR
  subgraph Web["Web app (React + TypeScript)"]
    UI[Dashboard · Portfolio · Watchlist<br/>Signals · Orders · Analytics<br/>Backtests · Regime · Stock research]
  end

  subgraph API["API server (Node.js + Express)"]
    R[REST routes<br/>JWT authentication]
    AT[Auto-trading engine]
    EX[Explainability]
    WS[WebSocket price feed]
  end

  subgraph ML["ML service (Python + Flask)"]
    F[ARIMA · LSTM · XGBoost<br/>ensemble forecasts]
    RG[Regime detection]
    OP[Markowitz · HRP<br/>optimization]
    RK[Monte Carlo · stress tests<br/>backtesting]
  end

  DB[(PostgreSQL<br/>Drizzle ORM)]
  BZ[ICICI Breeze<br/>market data]
  GM[Google Gemini]

  UI <-->|REST + WebSocket| R
  R --> AT
  AT --> EX
  R <--> ML
  R <--> DB
  BZ --> WS --> UI
  R --> GM
```

The API contract is defined once in an OpenAPI specification (`lib/api-spec/openapi.yaml`), from
which typed React Query hooks and Zod validation schemas are generated for the frontend and
backend.

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS, Radix UI, Recharts |
| API server | Node.js, Express 5, TypeScript, WebSockets (`ws`), JWT authentication |
| Database | PostgreSQL with Drizzle ORM |
| API contract | OpenAPI 3, Orval code generation, Zod |
| ML service | Python, Flask, statsmodels (ARIMA), PyTorch (LSTM), XGBoost, scikit-learn, SciPy |
| Market data | ICICI Direct Breeze API; built-in simulated feed for development |
| Commentary | Google Gemini API |
| Tooling | pnpm workspaces, esbuild |

## How it works

**1. Forecasting.** Three models forecast each stock independently:

| Model | Approach |
|---|---|
| ARIMA | Fitted on log-transformed closing prices |
| LSTM | PyTorch network trained on 30-day windows of daily open, high, low and close returns |
| XGBoost | Gradient-boosted trees on engineered features: lagged returns, moving averages and rolling volatility |

Models are pre-trained for all 50 stocks (`artifacts/ml-service/train_all.py`) and saved, so
forecasts are served without retraining.

**2. Ensemble.** The three forecasts are blended into one, with weights proportional to each model's
directional accuracy. The level of agreement between the models feeds into the confidence score.

**3. Regime detection.** The market is classified using 20-day annualized volatility, the position
of price relative to the 50-day and 200-day moving averages, and the 14-day RSI.

**4. Portfolio optimization.** Markowitz optimization maximizes the Sharpe ratio under weight
constraints. Hierarchical Risk Parity clusters stocks by correlation (Ward linkage) and allocates
risk across clusters, which tends to produce more stable, diversified portfolios.

**5. Signals and execution.** Forecasts, confidence, regime and the optimized allocation combine
into buy, sell or hold signals. The auto-trading engine sizes positions, executes paper trades and
records the reasoning for each decision.

**6. Research notebooks.** `arima2.ipynb`, `lstm.ipynb` and `xgboost.ipynb` contain the model
research on historical NSE data from Yahoo Finance, including exploratory analysis and evaluation
(RMSE, MAE, R² and directional accuracy).

## Project structure

```
artifacts/
  quantedge/      React frontend
  api-server/     Express API, auto-trading engine and WebSocket feed
  ml-service/     Flask ML service: models, optimization, risk and backtesting
lib/
  api-spec/       OpenAPI specification and code generation config
  api-client-react/  Generated React Query client
  api-zod/        Generated Zod schemas
  db/             Drizzle schema and database client
scripts/          Database seeding
*.ipynb           Model research notebooks
```

## Getting started

**Prerequisites:** Node.js 24, pnpm 9, Python 3.11 and PostgreSQL.

1. Install dependencies:
   ```bash
   pnpm install
   pip install -r artifacts/ml-service/requirements.txt
   ```
2. Create a `.env` file in the project root:
   ```bash
   DATABASE_URL=postgres://user:password@localhost:5432/quantedge
   SESSION_SECRET=a-long-random-string
   ML_SERVICE_URL=http://localhost:8000
   GEMINI_API_KEY=            # optional, enables analyst commentary
   ICICI_APP_KEY=             # optional, enables live market data
   ICICI_SECRET_KEY=          # optional
   ```
3. Create the database tables:
   ```bash
   pnpm --filter @workspace/db run push
   ```
4. Start the three services:
   ```bash
   PORT=8000 python artifacts/ml-service/app.py
   pnpm --filter @workspace/api-server run dev
   pnpm --filter @workspace/quantedge run dev
   ```

Without ICICI credentials, the platform runs on a built-in simulated market feed.

## Disclaimer

QuantEdge is a research and educational project. It trades only virtual money, and its forecasts
and signals are not investment advice.

## Author

**Sanika Ajgaonkar**

- LinkedIn: [linkedin.com/in/sanikaa29](https://www.linkedin.com/in/sanikaa29/)
- Portfolio: [sanikaajgaonkar.vercel.app](https://sanikaajgaonkar.vercel.app/)
