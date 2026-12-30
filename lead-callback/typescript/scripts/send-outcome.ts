// SPDX-License-Identifier: MIT

import fixture from "../../fixtures/outcome.json" with { type: "json" };
import { dryRunDefaults, loadDotEnv } from "../src/config.js";

loadDotEnv();

const leadId = process.argv[2];
if (!leadId) throw new Error("Usage: npm run outcome -- <leadId>");

const base = `http://localhost:${process.env.PORT || 8788}`;
const secret = encodeURIComponent(process.env.WEBHOOK_SECRET || dryRunDefaults.webhookSecret);

const delivery = await fetch(`${base}/webhooks/omnidimension/${secret}`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ ...fixture, metadata: { lead_id: leadId } }),
});
console.log(delivery.status, await delivery.text());

const lead = await fetch(`${base}/leads/${encodeURIComponent(leadId)}`, {
  headers: { authorization: `Bearer ${process.env.ADMIN_TOKEN || dryRunDefaults.adminToken}` },
});
console.log(lead.status, await lead.text());
