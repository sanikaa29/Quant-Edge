import { Router } from "express";
import { requireAuth } from "../middlewares/requireAuth.js";
import { db, ordersTable, portfoliosTable } from "@workspace/db";
import { eq } from "drizzle-orm";
import { GetOrdersQueryParams } from "@workspace/api-zod";
import type { Request } from "express";

const router = Router();
type AuthReq = Request & { userId: number };

router.get("/orders", requireAuth, async (req, res): Promise<void> => {
  const userId = (req as AuthReq).userId;
  const parsed = GetOrdersQueryParams.safeParse(req.query);
  const [portfolio] = await db.select().from(portfoliosTable).where(eq(portfoliosTable.userId, userId));
  if (!portfolio) { res.json([]); return; }

  const allOrders = await db.select().from(ordersTable).where(eq(ordersTable.portfolioId, portfolio.id));
  const status = parsed.success ? parsed.data.status : "all";
  const filtered = status === "all" ? allOrders : allOrders.filter(o => o.status === status);

  res.json(filtered.map(o => ({
    id: o.id, symbol: o.symbol, company: o.company, side: o.side,
    quantity: o.quantity, price: Number(o.price), status: o.status,
    signalSource: o.signalSource, executedAt: o.executedAt, createdAt: o.createdAt,
  })));
});

// Orders are created by real trades (/portfolio/buy, /portfolio/sell) and by the auto-trader.
// Recording an "executed" order directly would bypass cash checks and server-side pricing.
router.post("/orders", requireAuth, (_req, res): void => {
  res.status(405).json({ error: "Place trades with POST /api/portfolio/buy or /api/portfolio/sell." });
});

export default router;
