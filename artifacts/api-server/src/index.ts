import app from "./app";
import { logger } from "./lib/logger";
import { WebSocketServer } from "ws";
import { connectIciciWSS, marketEventBus } from "./lib/iciciWebsocket";

const rawPort = process.env["PORT"];

if (!rawPort) {
  throw new Error(
    "PORT environment variable is required but was not provided.",
  );
}

const port = Number(rawPort);

if (Number.isNaN(port) || port <= 0) {
  throw new Error(`Invalid PORT value: "${rawPort}"`);
}

const server = app.listen(port, async (err?: any) => {
  if (err) {
    logger.error({ err }, "Error listening on port");
    process.exit(1);
  }

  logger.info({ port }, "Server listening");
  
  // Start the Icici Market Data Feed connection (falls back to simulation if no token)
  await connectIciciWSS();

  // Without a live ICICI session, price from the ML service's latest daily data (refreshed every 15 min).
  import("./lib/marketData").then(({ syncQuotesFromML }) => {
    syncQuotesFromML();
    setInterval(syncQuotesFromML, 15 * 60 * 1000);
  });
  
  // Start the High-Frequency Trading Background Worker
  import("./lib/hftWorker").then(({ startHFTWorker }) => startHFTWorker());

  // Attach a WebSocket Server for frontend clients
  const wss = new WebSocketServer({ server });
  
  wss.on("connection", (ws) => {
    logger.info("New frontend client connected to WebSocket.");
    ws.send(JSON.stringify({ type: "CONNECTION_ESTABLISHED" }));

    // Immediately push all cached closing/current prices to the newly connected frontend
    import("./lib/iciciWebsocket").then(({ currentPrices }) => {
      for (const [symbol, price] of currentPrices.entries()) {
        ws.send(JSON.stringify({
          type: "PRICE_UPDATE",
          data: { symbol, price, timestamp: Date.now() }
        }));
      }
    });
  });

  // Broadcast price updates to all connected frontend clients
  marketEventBus.on("price_update", (data) => {
    const payload = JSON.stringify({ type: "PRICE_UPDATE", data });
    for (const client of wss.clients) {
      if (client.readyState === 1 /* WebSocket.OPEN */) {
        client.send(payload);
      }
    }
  });
});
