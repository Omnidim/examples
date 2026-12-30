// SPDX-License-Identifier: MIT

import { createServer } from "node:http";
import { createApp } from "./app.js";
import { loadDotEnv, readConfig } from "./config.js";
import { MemoryLeadStore } from "./store.js";

loadDotEnv();
const live = process.argv.includes("--live") || process.env.LIVE === "1";
const config = readConfig({ env: process.env, live });
const port = Number(process.env.PORT || 8788);
const app = createApp({ config, store: new MemoryLeadStore(), now: Date.now, log: (line) => console.log(line) });

createServer(app).listen(port, "127.0.0.1", () => {
  console.log(`Lead callback listening on http://localhost:${port} (${live ? "LIVE, calls are placed" : "dry run, no calls"})`);
});
