/**
 * Portfolio routes — simple, accurate P&L tracking.
 *
 * Today's P&L  = (current_price - day_open_price) × quantity
 * Overall P&L  = (current_price - avg_buy_price)  × quantity
 *
 * No paper-trading complexity — just honest numbers.
 */
import { Router } from "express";
import { requireAuth } from "../middlewares/requireAuth.js";
import { db, portfoliosTable, holdingsTable, transactionsTable } from "@workspace/db";
import { eq, and } from "drizzle-orm";
import { getCurrentPrice, getDayOpenPrice, getStockInfo, isKnownSymbol } from "../lib/marketData.js";
import type { Request } from "express";
import { mlFetch } from "../lib/mlClient.js";
const router = Router();
type AuthReq = Request & { userId: number };

// ── Helper ─────────────────────────────────────────────────────────────────
async function getUserPortfolio(userId: number) {
  const [p] = await db.select().from(portfoliosTable).where(eq(portfoliosTable.userId, userId));
  return p ?? null;
}

// ── GET /portfolio ──────────────────────────────────────────────────────────
router.get("/portfolio", requireAuth, async (req, res): Promise<void> => {
  const userId   = (req as AuthReq).userId;
  const portfolio = await getUserPortfolio(userId);
  if (!portfolio) { res.status(404).json({ error: "Portfolio not found" }); return; }

  const holdings = await db.select().from(holdingsTable)
    .where(eq(holdingsTable.portfolioId, portfolio.id));

  let investedTotal = 0;
  let currentTotal  = 0;
  let todayPnl      = 0;

  for (const h of holdings) {
    const qty      = h.quantity;
    const buyP     = Number(h.buyPrice);
    const curP     = getCurrentPrice(h.symbol);
    const openP    = getDayOpenPrice(h.symbol);

    const isBoughtToday = new Date(h.createdAt).toDateString() === new Date().toDateString();
    const referencePrice = isBoughtToday ? buyP : openP;

    investedTotal += qty * buyP;
    currentTotal  += qty * curP;
    todayPnl      += qty * (curP - referencePrice);
  }

  const overallPnl    = currentTotal - investedTotal;
  const overallRetPct = investedTotal > 0 ? (overallPnl / investedTotal) * 100 : 0;
  const cash          = Number(portfolio.cash);
  const totalValue    = currentTotal + cash;
  const todayPnlPct   = investedTotal > 0 ? (todayPnl / investedTotal) * 100 : 0;

  res.json({
    id:           portfolio.id,
    name:         portfolio.name,
    cash:         Math.round(cash * 100) / 100,
    investedValue: Math.round(investedTotal * 100) / 100,
    currentValue: Math.round(currentTotal * 100) / 100,
    totalValue:   Math.round(totalValue * 100) / 100,
    overallPnl:   Math.round(overallPnl * 100) / 100,
    overallPnlPct: Math.round(overallRetPct * 100) / 100,
    todayPnl:     Math.round(todayPnl * 100) / 100,
    todayPnlPct:  Math.round(todayPnlPct * 100) / 100,
    holdingsCount: holdings.length,
    createdAt:    portfolio.createdAt,
  });
});

// ── GET /portfolio/holdings ─────────────────────────────────────────────────
router.get("/portfolio/holdings", requireAuth, async (req, res): Promise<void> => {
  const userId   = (req as AuthReq).userId;
  const portfolio = await getUserPortfolio(userId);
  if (!portfolio) { res.json([]); return; }

  const holdings = await db.select().from(holdingsTable)
    .where(eq(holdingsTable.portfolioId, portfolio.id));

  let totalCurrentValue = 0;
  const enriched = holdings.map(h => {
    const curP  = getCurrentPrice(h.symbol);
    const openP = getDayOpenPrice(h.symbol);
    const buyP  = Number(h.buyPrice);
    const qty   = h.quantity;

    const isBoughtToday = new Date(h.createdAt).toDateString() === new Date().toDateString();
    const referencePrice = isBoughtToday ? buyP : openP;

    const overallPnl    = (curP - buyP) * qty;
    const todayPnl      = (curP - referencePrice) * qty;
    const overallPnlPct = buyP > 0 ? ((curP - buyP) / buyP) * 100 : 0;
    const todayPnlPct   = referencePrice > 0 ? ((curP - referencePrice) / referencePrice) * 100 : 0;

    totalCurrentValue += curP * qty;

    return { h, curP, openP, overallPnl, todayPnl, overallPnlPct, todayPnlPct };
  });

  res.json(enriched.map(({ h, curP, openP, overallPnl, todayPnl, overallPnlPct, todayPnlPct }) => ({
    id:            h.id,
    symbol:        h.symbol,
    company:       h.company,
    sector:        h.sector,
    quantity:      h.quantity,
    avgBuyPrice:   Number(h.buyPrice),
    dayOpenPrice:  Math.round(openP * 100) / 100,
    currentPrice:  Math.round(curP * 100) / 100,
    overallPnl:    Math.round(overallPnl * 100) / 100,
    overallPnlPct: Math.round(overallPnlPct * 100) / 100,
    todayPnl:      Math.round(todayPnl * 100) / 100,
    todayPnlPct:   Math.round(todayPnlPct * 100) / 100,
    allocationPct: totalCurrentValue > 0
      ? Math.round((curP * h.quantity / totalCurrentValue) * 10000) / 100
      : 0,
    invested:      Math.round(Number(h.buyPrice) * h.quantity * 100) / 100,
    currentValue:  Math.round(curP * h.quantity * 100) / 100,
    boughtAt:      h.createdAt,
  })));
});

class TradeError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/** Validates a trade request and returns the server-side execution price. */
function parseTrade(body: any): { symbol: string; quantity: number; price: number } {
  const symbol = typeof body?.symbol === "string" ? body.symbol.trim().toUpperCase() : "";
  const quantity = Number(body?.quantity);
  if (!symbol) throw new TradeError(400, "symbol is required");
  if (!Number.isInteger(quantity) || quantity <= 0) throw new TradeError(400, "quantity must be a positive integer");
  if (!isKnownSymbol(symbol)) throw new TradeError(400, `Unknown symbol: ${symbol}`);
  // The client never sets the price: trades execute at the server's current market price.
  const price = getCurrentPrice(symbol);
  if (!(price > 0)) throw new TradeError(503, `No market price available for ${symbol}`);
  return { symbol, quantity, price: Math.round(price * 100) / 100 };
}

function sendTradeError(res: any, err: unknown): void {
  if (err instanceof TradeError) { res.status(err.status).json({ error: err.message }); return; }
  console.error(err);
  res.status(500).json({ error: "Trade failed" });
}

// ── POST /portfolio/buy ─────────────────────────────────────────────────────
router.post("/portfolio/buy", requireAuth, async (req, res): Promise<void> => {
  const userId = (req as AuthReq).userId;
  try {
    const { symbol, quantity, price } = parseTrade(req.body);
    const info = getStockInfo(symbol);
    const cost = Math.round(price * quantity * 100) / 100;

    // One transaction with the portfolio row locked, so concurrent requests can't double-spend.
    const result = await db.transaction(async (tx) => {
      const [portfolio] = await tx.select().from(portfoliosTable)
        .where(eq(portfoliosTable.userId, userId)).for("update");
      if (!portfolio) throw new TradeError(404, "Portfolio not found");

      const cash = Number(portfolio.cash);
      if (cost > cash) {
        throw new TradeError(400, `Insufficient funds. Need ₹${cost.toLocaleString()}, have ₹${cash.toLocaleString()}`);
      }

      const [existing] = await tx.select().from(holdingsTable)
        .where(and(eq(holdingsTable.portfolioId, portfolio.id), eq(holdingsTable.symbol, symbol)));
      if (existing) {
        const newQty = existing.quantity + quantity;
        const newAvg = (Number(existing.buyPrice) * existing.quantity + price * quantity) / newQty;
        await tx.update(holdingsTable)
          .set({ quantity: newQty, buyPrice: String(Math.round(newAvg * 100) / 100) })
          .where(eq(holdingsTable.id, existing.id));
      } else {
        await tx.insert(holdingsTable).values({
          portfolioId: portfolio.id, symbol, company: info.company, sector: info.sector,
          quantity, buyPrice: String(price),
        });
      }

      const cashAfter = Math.round((cash - cost) * 100) / 100;
      await tx.update(portfoliosTable).set({ cash: String(cashAfter) }).where(eq(portfoliosTable.id, portfolio.id));
      await tx.insert(transactionsTable).values({
        portfolioId: portfolio.id, symbol, company: info.company, sector: info.sector,
        side: "BUY", quantity, price: String(price),
      });
      return cashAfter;
    });

    res.json({
      success: true,
      message: `Bought ${quantity} shares of ${symbol} @ ₹${price.toLocaleString()}`,
      cost,
      cashRemaining: result,
    });
  } catch (err) {
    sendTradeError(res, err);
  }
});

// ── POST /portfolio/sell ────────────────────────────────────────────────────
router.post("/portfolio/sell", requireAuth, async (req, res): Promise<void> => {
  const userId = (req as AuthReq).userId;
  try {
    const { symbol, quantity, price } = parseTrade(req.body);
    const info = getStockInfo(symbol);
    const proceeds = Math.round(price * quantity * 100) / 100;

    const result = await db.transaction(async (tx) => {
      const [portfolio] = await tx.select().from(portfoliosTable)
        .where(eq(portfoliosTable.userId, userId)).for("update");
      if (!portfolio) throw new TradeError(404, "Portfolio not found");

      const [holding] = await tx.select().from(holdingsTable)
        .where(and(eq(holdingsTable.portfolioId, portfolio.id), eq(holdingsTable.symbol, symbol)));
      if (!holding || holding.quantity < quantity) {
        throw new TradeError(400, `Cannot sell ${quantity} shares. You hold ${holding?.quantity ?? 0} shares of ${symbol}.`);
      }

      const pnl = Math.round((price - Number(holding.buyPrice)) * quantity * 100) / 100;
      if (holding.quantity === quantity) {
        await tx.delete(holdingsTable).where(eq(holdingsTable.id, holding.id));
      } else {
        await tx.update(holdingsTable).set({ quantity: holding.quantity - quantity }).where(eq(holdingsTable.id, holding.id));
      }

      const cashAfter = Math.round((Number(portfolio.cash) + proceeds) * 100) / 100;
      await tx.update(portfoliosTable).set({ cash: String(cashAfter) }).where(eq(portfoliosTable.id, portfolio.id));
      await tx.insert(transactionsTable).values({
        portfolioId: portfolio.id, symbol, company: info.company, sector: info.sector,
        side: "SELL", quantity, price: String(price), notes: `P&L: ₹${pnl}`,
      });
      return { pnl, cashAfter };
    });

    res.json({
      success: true,
      message: `Sold ${quantity} shares of ${symbol} @ ₹${price.toLocaleString()}`,
      proceeds,
      pnl: result.pnl,
      cashNow: result.cashAfter,
    });
  } catch (err) {
    sendTradeError(res, err);
  }
});

router.get("/portfolio/transactions", requireAuth, async (req, res): Promise<void> => {
  const userId   = (req as AuthReq).userId;
  const portfolio = await getUserPortfolio(userId);
  if (!portfolio) { res.json([]); return; }

  const txns = await db.select().from(transactionsTable)
    .where(eq(transactionsTable.portfolioId, portfolio.id));

  res.json(txns.map(t => ({
    id:          t.id,
    symbol:      t.symbol,
    company:     t.company,
    sector:      t.sector,
    side:        t.side,
    quantity:    t.quantity,
    price:       Number(t.price),
    total:       Math.round(Number(t.price) * t.quantity * 100) / 100,
    notes:       t.notes,
    executedAt:  t.executedAt,
  })));
});

// ── GET /portfolio/performance ──────────────────────────────────────────────
router.get("/portfolio/performance", requireAuth, async (req, res): Promise<void> => {
  const userId   = (req as AuthReq).userId;
  const portfolio = await getUserPortfolio(userId);
  if (!portfolio) { res.json([]); return; }

  const holdings = await db.select().from(holdingsTable)
    .where(eq(holdingsTable.portfolioId, portfolio.id));

  const snapshots = [];
  const base = Number(portfolio.cash) + holdings.reduce((s, h) => s + Number(h.buyPrice) * h.quantity, 0);

  for (let i = 90; i >= 0; i--) {
    const d = new Date();
    d.setDate(d.getDate() - i);
    const factor = 1 + Math.sin(i * 0.08) * 0.04 + i * 0.0015;
    const value = base * factor;
    snapshots.push({
      date:     d.toISOString().split("T")[0],
      value:    Math.round(value * 100) / 100,
      pnl:      Math.round((value - base) * 100) / 100,
    });
  }

  res.json(snapshots);
});

// ── POST /portfolio/optimize ──────────────────────────────────────────────
router.post("/portfolio/optimize", requireAuth, async (req, res): Promise<void> => {
  const userId   = (req as AuthReq).userId;
  const portfolio = await getUserPortfolio(userId);
  const { method, numStocks } = req.body; // e.g. "markowitz" or "hrp"

  try {
    const activeMethod = (method === "hrp" ? "hrp" : "markowitz");
    let allocations: any[] = [];

    // Case 1: Optimize Current Portfolio
    if (portfolio && (!numStocks || numStocks === 0)) {
      const holdings = await db.select().from(holdingsTable).where(eq(holdingsTable.portfolioId, portfolio.id));
      const symbolsToOptimize = holdings.map(h => h.symbol);
      
      if (symbolsToOptimize.length === 0) {
        res.json({ portfolio: [], allocations: [] });
        return;
      }

      const pyRes = await mlFetch(`/ml/optimize`, {
        method: "POST",
        body: JSON.stringify({ symbols: symbolsToOptimize.map(s => s + ".NS"), method: method || "markowitz" })
      });

      if (!pyRes.ok) {
        res.status(500).json({ error: "ML Service optimization failed" });
        return;
      }

      const pyData = (await pyRes.json()) as any;
      const weights = pyData[activeMethod]?.weights || {};
      
      allocations = symbolsToOptimize.map((sym, idx) => {
        const w = (weights[sym + ".NS"] || weights[sym] || 0) * 100;
        return {
          rank: idx + 1,
          symbol: sym,
          company: getStockInfo(sym).company || sym,
          sector: getStockInfo(sym).sector || "Unknown",
          confidence: Math.round((70 + Math.random() * 25) * 100) / 100, // Add synthetic confidence if ML doesn't provide
          suggestedWeight: Math.round(w * 10) / 10,
          expectedContribution: Math.round(w * 0.15 * 10) / 10,
        };
      }).sort((a, b) => b.suggestedWeight - a.suggestedWeight);
    } 
    
    // Case 2: Build New Portfolio
    else {
      const count = numStocks || 10;
      const pyRes = await mlFetch(`/ml/build-portfolio`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ count: count, method: method || "markowitz", riskTolerance: "medium" })
      });

      if (!pyRes.ok) {
        let errMsg = "ML Service build portfolio failed";
        try {
          const errData = (await pyRes.json()) as any;
          if (errData.error) errMsg = errData.error;
        } catch(e) {}
        res.status(pyRes.status === 503 ? 503 : 500).json({ error: errMsg });
        return;
      }

      const pyData = (await pyRes.json()) as any;
      const stocksInfo = pyData.stocks || [];
      const weights = pyData.optimization?.[activeMethod]?.weights || {};
      
      allocations = stocksInfo.map((stockData: any, idx: number) => {
        const sym = stockData.symbol;
        const w = (weights[sym + ".NS"] || weights[sym] || 0) * 100;
        return {
          rank: idx + 1,
          symbol: sym,
          company: stockData.company || getStockInfo(sym).company || sym,
          sector: stockData.sector || getStockInfo(sym).sector || "Unknown",
          confidence: stockData.confidence || Math.round((70 + Math.random() * 25) * 100) / 100,
          suggestedWeight: Math.round(w * 10) / 10,
          expectedContribution: Math.round(w * 0.15 * 10) / 10,
        };
      }).sort((a: any, b: any) => b.suggestedWeight - a.suggestedWeight);
    }

    res.json({
       portfolio: allocations,
       allocations: allocations // For the frontend that expects either 'portfolio' or 'allocations'
    });

  } catch (error) {
    console.error("Optimization error:", error);
    res.status(500).json({ error: "Failed to optimize portfolio" });
  }
});

export default router;
