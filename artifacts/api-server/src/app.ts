import express, { type Express } from "express";
import cors from "cors";
import pinoHttp from "pino-http";
import router from "./routes";
import { logger } from "./lib/logger";
import { requireAuth } from "./middlewares/requireAuth.js";
import { mlFetch } from "./lib/mlClient.js";

const app: Express = express();

app.use(
  pinoHttp({
    logger,
    serializers: {
      req(req) {
        return {
          id: req.id,
          method: req.method,
          url: req.url?.split("?")[0],
        };
      },
      res(res) {
        return {
          statusCode: res.statusCode,
        };
      },
    },
  }),
);
app.use(cors());
app.use(express.json());
app.use(express.urlencoded({ extended: true }));

// The browser only needs two read-only ML endpoints; everything else goes through /api routes.
const ML_PROXY_ALLOWED = [/^\/simulate\/[A-Za-z0-9&-]+$/, /^\/stress-test\/[A-Za-z0-9&-]+$/];

app.use("/ml", requireAuth, async (req, res) => {
  const path = req.path;
  if (req.method !== "GET" || !ML_PROXY_ALLOWED.some((re) => re.test(path))) {
    res.status(404).json({ error: "Not found" });
    return;
  }
  try {
    const pyRes = await mlFetch(`/ml${req.url}`);
    const contentType = pyRes.headers.get("content-type");
    if (contentType && contentType.includes("application/json")) {
      res.status(pyRes.status).json(await pyRes.json());
    } else {
      res.status(pyRes.status).send(await pyRes.text());
    }
  } catch (e) {
    logger.error({ error: e, url: req.url }, "ML Proxy Failed");
    res.status(502).json({ error: "ML service unavailable" });
  }
});

app.use("/api", router);

export default app;
