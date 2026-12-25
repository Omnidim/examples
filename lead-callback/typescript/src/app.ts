// SPDX-License-Identifier: MIT

import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Config } from "./config.js";
import { dispatchCall, redactedRequest } from "./dispatch.js";
import { asRecord, parseLead, parseOutcome, type SettledDispatch } from "./lead.js";
import type { LeadStore } from "./store.js";

type App = {
  config: Config;
  store: LeadStore;
  now: () => number;
  log: (line: string) => void;
};

type Answer = { status: number; body: unknown };

const statusForDispatch: Record<SettledDispatch["status"], number> = {
  dry_run: 201,
  dispatched: 201,
  dispatch_rejected: 502,
  dispatch_unknown: 202,
};

function sameSecret(given: string, expected: string): boolean {
  const digest = (value: string) => createHash("sha256").update(value).digest();
  return timingSafeEqual(digest(given), digest(expected));
}

async function readJson(request: IncomingMessage, maxBytes: number): Promise<{ value: unknown } | Answer> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size <= maxBytes) chunks.push(Buffer.from(chunk));
  }
  if (size > maxBytes) return { status: 413, body: { error: "payload_too_large" } };
  try {
    return { value: JSON.parse(Buffer.concat(chunks).toString("utf8")) };
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    return { status: 400, body: { error: "invalid_json" } };
  }
}

function leadAnswer(leadId: string, dispatch: SettledDispatch): Answer {
  const ignored = dispatch.status === "dispatched" ? dispatch.postCallActionsIgnored : [];
  return {
    status: statusForDispatch[dispatch.status],
    body: {
      leadId,
      status: dispatch.status,
      duplicate: false,
      ...(ignored.length > 0 ? { postCallActionsIgnored: ignored } : {}),
    },
  };
}

async function createLead(app: App, request: IncomingMessage): Promise<Answer> {
  if (!request.headers["content-type"]?.startsWith("application/json")) {
    return { status: 415, body: { error: "content_type_must_be_application_json" } };
  }
  const read = await readJson(request, 16_384);
  if (!("value" in read)) return read;
  const parsed = parseLead(read.value);
  if (!parsed.ok) return { status: 400, body: { error: "invalid_lead", details: parsed.errors } };

  const { created, lead } = await app.store.claimPhone(
    { ...parsed.lead, id: randomUUID(), consent: true, createdAt: new Date(app.now()).toISOString(), dispatch: { status: "pending" }, outcomes: [] },
    app.config.dedupeWindowMs,
  );
  if (!created) return { status: 200, body: { duplicate: true } };

  if (!app.config.live) app.log(`Dry run, no call placed. The request would be:\n${redactedRequest(app.config, lead)}`);
  const dispatch: SettledDispatch = app.config.live ? await dispatchCall(app.config, lead) : { status: "dry_run" };
  await app.store.setDispatch(lead.id, dispatch);
  app.log(JSON.stringify({ event: "lead_dispatch", leadId: lead.id, ...dispatch }));
  if (dispatch.status === "dispatched" && dispatch.postCallActionsIgnored.length > 0) {
    app.log(`WARNING: lead ${lead.id} was dialed, but post-call actions were ignored, so the outcome may never arrive.`);
  }
  if (dispatch.status === "dispatch_unknown") {
    app.log(`WARNING: lead ${lead.id} may or may not have been called. Check the call logs before you call again.`);
  }
  return leadAnswer(lead.id, dispatch);
}

async function receiveOutcome(app: App, request: IncomingMessage): Promise<Answer> {
  const read = await readJson(request, 5_000_000);
  if (!("value" in read)) return read;
  const event = asRecord(read.value)?.event;
  if (event !== undefined && event !== "call.ended") return { status: 200, body: { accepted: true, ignored: true } };
  const parsed = parseOutcome(read.value);
  if (!parsed) return { status: 400, body: { error: "invalid_post_call_payload" } };

  const result = parsed.leadId === undefined ? "unknown_lead" : await app.store.addOutcome(parsed.leadId, parsed.outcome);
  app.log(JSON.stringify({ event: "post_call_received", leadId: parsed.leadId ?? null, callId: parsed.outcome.callId, result }));
  if (result === "unknown_lead") return { status: 404, body: { error: "unknown_lead" } };
  return { status: 200, body: { accepted: true, duplicate: result === "duplicate" } };
}

async function showLead(app: App, request: IncomingMessage, id: string): Promise<Answer> {
  if (!sameSecret(request.headers.authorization ?? "", `Bearer ${app.config.adminToken}`)) {
    return { status: 401, body: { error: "unauthorized" } };
  }
  const lead = await app.store.get(id);
  return lead ? { status: 200, body: lead } : { status: 404, body: { error: "unknown_lead" } };
}

async function route(app: App, request: IncomingMessage): Promise<Answer> {
  const path = (request.url ?? "").split("?")[0] ?? "";
  const webhookSecret = /^\/webhooks\/omnidimension\/([^/]+)$/.exec(path)?.[1];
  const leadId = /^\/leads\/([^/]+)$/.exec(path)?.[1];

  if (request.method === "GET" && path === "/healthz") return { status: 200, body: { ok: true } };
  if (request.method === "POST" && path === "/leads") return createLead(app, request);
  if (request.method === "GET" && leadId) return showLead(app, request, leadId);
  if (request.method === "POST" && webhookSecret && sameSecret(webhookSecret, encodeURIComponent(app.config.webhookSecret))) {
    return receiveOutcome(app, request);
  }
  return { status: 404, body: { error: "not_found" } };
}

export function createApp(app: App): (request: IncomingMessage, response: ServerResponse) => void {
  return (request, response) => {
    const send = ({ status, body }: Answer): void => {
      response.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
      response.end(JSON.stringify(body));
    };
    void route(app, request).then(send).catch((error: unknown) => {
      app.log(error instanceof Error ? error.message : "request_failed");
      send({ status: 500, body: { error: "internal_error" } });
    });
  };
}
