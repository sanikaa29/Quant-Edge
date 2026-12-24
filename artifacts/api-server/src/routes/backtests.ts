/**
 * Backtests. Every result shown to the user comes from the ML service's
 * walk-forward engine (artifacts/ml-service/models/backtester.py). Nothing is
 * pre-filled, generated or estimated here.
 */
import { Router } from "express";
import { requireAuth } from "../middlewares/requireAuth.js";
import { db, backtestsTable } from "@workspace/db";
import { and, eq } from "drizzle-orm";
import type { Request } from "express";
import { hasValidMlKey, mlFetch } from "../lib/mlClient.js";
import { isKnownSymbol } from "../lib/marketData.js";

const router = Router();
type AuthReq = Request & { userId: number };

const FORECAST_MODELS = ["xgboost", "arima", "neural", "ensemble"];
const OPTIMIZATION_METHODS = ["max_sharpe", "min_variance", "risk_parity"];
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Where the ML service should deliver results. */
function callbackUrl(): string {
  const base = process.env.API_INTERNAL_URL || `http://localhost:${process.env.PORT}`;
  return `${base.replace(/\/$/, "")}/api/backtests/callback`;
}

function toListItem(t: typeof backtestsTable.$inferSelect) {
  return {
    id: t.id, name: t.name, symbols: t.symbols, startDate: t.startDate, endDate: t.endDate,
    forecastModel: t.forecastModel, optimizationMethod: t.optimizationMethod, status: t.status,
    cagr: t.cagr != null ? Number(t.cagr) : null,
    sharpeRatio: t.sharpeRatio != null ? Number(t.sharpeRatio) : null,
    maxDrawdown: t.maxDrawdown != null ? Number(t.maxDrawdown) : null,
    alpha: t.alpha != null ? Number(t.alpha) : null,
    createdAt: t.createdAt,
  };
}

router.get("/backtests", requireAuth, async (req, res): Promise<void> => {
  const userId = (req as AuthReq).userId;
  const tests = await db.select().from(backtestsTable).where(eq(backtestsTable.userId, userId));
  res.json(tests.map(toListItem));
});

router.post("/backtests", requireAuth, async (req, res): Promise<void> => {
  try {
    const userId = (req as AuthReq).userId;
    const { name, startDate, endDate } = req.body ?? {};
    const symbols: string[] = Array.isArray(req.body?.symbols)
      ? req.body.symbols.map((s: unknown) => String(s).trim().toUpperCase().replace(/\.NS$/, ""))
      : [];
    const forecastModel = FORECAST_MODELS.includes(req.body?.forecastModel) ? req.body.forecastModel : "xgboost";
    const optimizationMethod = OPTIMIZATION_METHODS.includes(req.body?.optimizationMethod)
      ? req.body.optimizationMethod : "max_sharpe";

    if (!name || symbols.length === 0 || !DATE_RE.test(startDate ?? "") || !DATE_RE.test(endDate ?? "")) {
      res.status(400).json({ error: "name, symbols, startDate and endDate (YYYY-MM-DD) are required" });
      return;
    }
    const unknown = symbols.filter((s) => !isKnownSymbol(s));
    if (unknown.length) { res.status(400).json({ error: `Unknown symbols: ${unknown.join(", ")}` }); return; }
    if (symbols.length > 15) { res.status(400).json({ error: "At most 15 symbols per backtest" }); return; }
    if (startDate >= endDate) { res.status(400).json({ error: "startDate must be before endDate" }); return; }

    const [newTest] = await db.insert(backtestsTable).values({
      userId, name, symbols, startDate, endDate, forecastModel, optimizationMethod, status: "running",
    }).returning();

    mlFetch(`/ml/backtest`, {
      method: "POST",
      body: JSON.stringify({
        id: newTest.id, symbols, start_date: startDate, end_date: endDate,
        forecast_model: forecastModel, optimization_method: optimizationMethod,
        callback_url: callbackUrl(),
      }),
    }).then(async (r) => {
      if (!r.ok) throw new Error(`ML service returned ${r.status}`);
    }).catch(async (err) => {
      console.error("Failed to start backtest:", err);
      await db.update(backtestsTable).set({ status: "failed" }).where(eq(backtestsTable.id, newTest.id));
    });

    res.json({ id: newTest.id, status: "running" });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: "Internal server error" });
  }
});

// Called by the ML service when a job finishes. Requires the shared ML service key.
router.post("/backtests/callback", async (req, res): Promise<void> => {
  if (!hasValidMlKey(req.header("x-ml-key"))) {
    res.status(401).json({ error: "Unauthorized" });
    return;
  }
  try {
    const { id, status, results } = req.body ?? {};
    if (typeof id !== "number" || !status) { res.status(400).json({ error: "Invalid payload" }); return; }

    const [test] = await db.select().from(backtestsTable).where(eq(backtestsTable.id, id));
    if (!test || test.status !== "running") { res.status(409).json({ error: "Backtest is not running" }); return; }

    if (status === "completed" && results) {
      await db.update(backtestsTable).set({
        status: "completed",
        cagr: results.cagr?.toString(),
        sharpeRatio: results.sharpeRatio?.toString(),
        maxDrawdown: results.maxDrawdown?.toString(),
        alpha: results.alpha?.toString(),
        results,
      }).where(eq(backtestsTable.id, id));
    } else {
      await db.update(backtestsTable).set({ status: "failed" }).where(eq(backtestsTable.id, id));
    }
    res.json({ success: true });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: "Internal server error" });
  }
});

router.get("/backtests/:id", requireAuth, async (req, res): Promise<void> => {
  const userId = (req as AuthReq).userId;
  const id = parseInt(req.params.id as string);
  if (isNaN(id)) { res.status(400).json({ error: "Invalid id" }); return; }

  // Users can only see their own backtests.
  const [test] = await db.select().from(backtestsTable)
    .where(and(eq(backtestsTable.id, id), eq(backtestsTable.userId, userId)));
  if (!test) { res.status(404).json({ error: "Backtest not found" }); return; }

  const base = {
    id: test.id, name: test.name, symbols: test.symbols, startDate: test.startDate, endDate: test.endDate,
    forecastModel: test.forecastModel, optimizationMethod: test.optimizationMethod, status: test.status,
  };
  if (test.status !== "completed" || !test.results) {
    res.json({
      ...base,
      ...(test.status === "completed"
        ? { error: "This backtest has no stored results. Run it again to see results." }
        : {}),
    });
    return;
  }

  const r = test.results as any;
  res.json({
    ...base,
    metrics: {
      totalReturn: r.totalReturn, benchmarkReturn: r.benchmarkReturn,
      cagr: r.cagr, sharpeRatio: r.sharpeRatio, sortinoRatio: r.sortinoRatio,
      maxDrawdown: r.maxDrawdown, alpha: r.alpha, beta: r.beta,
      informationRatio: r.informationRatio, winRate: r.winRate,
      profitFactor: r.profitFactor, annualizedVol: r.annualizedVol,
    },
    benchmarkName: r.benchmarkName,
    dataSource: r.dataSource,
    notes: r.notes ?? [],
    equityCurve: r.equityCurve ?? [],
    monthlyReturns: r.monthlyReturns ?? [],
    portfolioWeights: r.portfolioWeights ?? [],
    modelComparison: r.modelComparison ?? [],
  });
});

export default router;
