// SPDX-License-Identifier: MIT

import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import test, { type TestContext } from "node:test";
import fixture from "../../fixtures/outcome.json" with { type: "json" };
import { createApp } from "../src/app.js";
import { readConfig, type Config } from "../src/config.js";
import type { dispatchRequest } from "../src/dispatch.js";
import type { Dispatch, IgnoredAction, Lead } from "../src/lead.js";
import { MemoryLeadStore } from "../src/store.js";

type Reply = { status: number; body: unknown; headers?: Record<string, string> } | "hang";
type Sent = { url: string; authorization: string | undefined; body: ReturnType<typeof dispatchRequest>["body"] };
type Posted = { leadId: string; status: Dispatch["status"]; duplicate: boolean; accepted: boolean; error: string; postCallActionsIgnored: IgnoredAction[] };
type Shown = Omit<Lead, "dispatch"> & { dispatch: { postCallActionsIgnored?: IgnoredAction[] } };

const secret = "test-webhook-secret-0000";
const adminToken = "test-admin-token-0000000";
const lead = { name: "Asha Example", phone: "+15551234567", interest: "Pricing", consent: true };
const dispatched: Reply = {
  status: 200,
  body: { success: true, status: "dispatched", requestId: 91422, post_call_actions_applied: ["webhook"], post_call_actions_ignored: [] },
};

async function listen(context: TestContext, server: Server): Promise<string> {
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  context.after(() => {
    server.closeAllConnections();
    server.close();
  });
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

async function setup(context: TestContext, options: { replies?: Reply[]; env?: Record<string, string>; live?: boolean } = {}) {
  const sent: Sent[] = [];
  const replies = [...(options.replies ?? [])];
  const logs: string[] = [];
  const clock = { now: Date.parse("2026-12-25T10:00:00Z") };
  const apiUrl = await listen(context, createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(Buffer.from(chunk));
    sent.push({ url: request.url ?? "", authorization: request.headers.authorization, body: JSON.parse(Buffer.concat(chunks).toString("utf8")) });
    const reply = replies.shift() ?? dispatched;
    if (reply === "hang") return;
    response.writeHead(reply.status, { "content-type": "application/json", ...reply.headers });
    response.end(JSON.stringify(reply.body));
  }));
  const config: Config = readConfig({
    live: options.live ?? true,
    env: {
      OMNIDIM_API_BASE_URL: `${apiUrl}/api/v1`,
      OMNIDIM_API_KEY: "test-key",
      OMNIDIM_AGENT_ID: "158910",
      PUBLIC_URL: "https://callbacks.example.com/",
      WEBHOOK_SECRET: secret,
      ADMIN_TOKEN: adminToken,
      ...options.env,
    },
  });
  const url = await listen(context, createServer(createApp({
    config: { ...config, dispatchTimeoutMs: 100 },
    store: new MemoryLeadStore(),
    now: () => clock.now,
    log: (line) => logs.push(line),
  })));

  const post = async (path: string, body: unknown, contentType = "application/json") => {
    const response = await fetch(`${url}${path}`, { method: "POST", headers: { "content-type": contentType }, body: typeof body === "string" ? body : JSON.stringify(body) });
    return { status: response.status, body: (await response.json()) as Posted };
  };
  const read = async (id: string, token: string | null = adminToken) => {
    const response = await fetch(`${url}/leads/${id}`, { headers: token === null ? {} : { authorization: `Bearer ${token}` } });
    return { status: response.status, body: (await response.json()) as Shown };
  };
  const outcome = (leadId: string, changes: Record<string, unknown> = {}) =>
    post(`/webhooks/omnidimension/${secret}`, { ...fixture, metadata: { lead_id: leadId }, ...changes });
  return { sent, logs, clock, post, read, outcome };
}

test("dispatches a consented lead with context, metadata and a per-call webhook", async (context) => {
  const app = await setup(context, { env: { OMNIDIM_FROM_NUMBER_ID: "23" } });
  const response = await app.post("/leads", lead);

  assert.equal(response.status, 201);
  assert.equal(response.body.status, "dispatched");
  assert.equal(app.sent.length, 1);
  const request = app.sent[0]!;
  assert.equal(request.url, "/api/v1/calls/dispatch");
  assert.equal(request.authorization, "Bearer test-key");
  assert.equal(request.body.agent_id, 158910);
  assert.equal(request.body.to_number, lead.phone);
  assert.equal(request.body.from_number_id, 23);
  assert.equal(request.body.call_context.customer_name, lead.name);
  assert.equal(request.body.call_context.interest, lead.interest);
  assert.deepEqual(request.body.metadata, { lead_id: response.body.leadId });
  const webhook = request.body.__post_call_actions.webhook;
  assert.equal(webhook.enabled, true);
  assert.equal(webhook.url, `https://callbacks.example.com/webhooks/omnidimension/${secret}`);
  assert.deepEqual(webhook.include, ["summary", "extracted_variables"]);
  assert.deepEqual(webhook.extracted_variables.map((variable) => variable.key), ["callback_outcome", "follow_up_time"]);
  for (const status of ["completed", "voicemail_detected", "no-answer", "busy", "failed", "canceled"]) {
    assert.ok(webhook.trigger_call_statuses.includes(status), status);
  }
});

test("leaves out from_number_id and interest when they are not set", async (context) => {
  const app = await setup(context);
  await app.post("/leads", { name: lead.name, phone: lead.phone, consent: true });
  assert.equal("from_number_id" in app.sent[0]!.body, false);
  assert.equal("interest" in app.sent[0]!.body.call_context, false);
});

test("rejects leads without consent, a name or an E.164 phone, and never dials them", async (context) => {
  const app = await setup(context);
  const invalid: unknown[] = [
    { ...lead, consent: false },
    { ...lead, consent: "true" },
    { name: lead.name, phone: lead.phone },
    { ...lead, name: "   " },
    { ...lead, phone: "15551234567" },
    { ...lead, phone: "+1 555 123 4567" },
    { ...lead, interest: 4 },
    "not json",
    "null",
  ];
  for (const body of invalid) assert.equal((await app.post("/leads", body)).status, 400, JSON.stringify(body));
  assert.equal(app.sent.length, 0);
});

test("does not call the same phone twice inside the window, even for simultaneous submissions", async (context) => {
  const app = await setup(context);
  const [first, second] = await Promise.all([app.post("/leads", lead), app.post("/leads", lead)]);
  assert.equal(app.sent.length, 1);
  assert.deepEqual([first.body.duplicate, second.body.duplicate].sort(), [false, true]);

  app.clock.now += 10 * 60_000;
  const later = await app.post("/leads", lead);
  assert.equal(app.sent.length, 2);
  assert.ok(later.body.leadId);
});

test("tells a repeat submitter nothing about the lead already on file", async (context) => {
  const ignored = [{ channel: "webhook", code: "invalid_url", message: "Unreachable." }];
  const app = await setup(context, {
    replies: [{ status: 200, body: { success: true, requestId: 1, post_call_actions_ignored: ignored } }],
  });
  await app.post("/leads", lead);
  const repeat = await app.post("/leads", { ...lead, name: "Someone Else" });
  assert.equal(repeat.status, 200);
  assert.deepEqual(repeat.body, { duplicate: true });
});

test("keeps the phone blocked when the dispatch times out, because the call may be placed", async (context) => {
  const app = await setup(context, { replies: ["hang"] });
  const response = await app.post("/leads", lead);
  assert.equal(response.status, 202);
  assert.equal(response.body.status, "dispatch_unknown");

  const again = await app.post("/leads", lead);
  assert.deepEqual(again.body, { duplicate: true });
  assert.equal(app.sent.length, 1);
});

test("treats a server error or an unreadable answer as unknown and does not redial", async (context) => {
  for (const reply of [{ status: 502, body: { error: "bad_gateway" } }, { status: 200, body: {} }]) {
    const app = await setup(context, { replies: [reply] });
    assert.equal((await app.post("/leads", lead)).body.status, "dispatch_unknown");
    await app.post("/leads", lead);
    assert.equal(app.sent.length, 1);
  }
});

test("lets the person submit again when the API says the call was not placed", async (context) => {
  const refusals: Reply[] = [
    ...[400, 401, 402, 403, 404, 405, 429].map((status) => ({ status, body: { error: "refused" } })),
    { status: 200, body: { success: false, error: "Concurrency call limit exceeded" } },
  ];
  for (const refusal of refusals) {
    const app = await setup(context, { replies: [refusal] });
    const response = await app.post("/leads", lead);
    assert.equal(response.status, 502);
    assert.equal(response.body.status, "dispatch_rejected");
    assert.equal((await app.post("/leads", lead)).body.status, "dispatched");
    assert.equal(app.sent.length, 2);
  }
});

test("does not follow a redirect, which would send the call request a second time", async (context) => {
  const app = await setup(context, { replies: [{ status: 307, body: {}, headers: { location: "/api/v1/elsewhere" } }] });
  assert.equal((await app.post("/leads", lead)).body.status, "dispatch_unknown");
  assert.equal(app.sent.length, 1);
});

test("refuses a lead that is not sent as JSON, so a plain cross-site form cannot dial", async (context) => {
  const app = await setup(context);
  const response = await app.post("/leads", lead, "text/plain");
  assert.equal(response.status, 415);
  assert.equal(app.sent.length, 0);
});

test("refuses bodies over the size limit", async (context) => {
  const app = await setup(context);
  assert.equal((await app.post("/leads", { ...lead, padding: "x".repeat(17_000) })).status, 413);
  assert.equal(app.sent.length, 0);
  assert.equal((await app.outcome("any-lead", { padding: "x".repeat(5_100_000) })).status, 413);
});

test("surfaces post-call actions the API ignored", async (context) => {
  const ignored = [{ channel: "webhook", code: "invalid_url", message: "Webhook URL must point to an address reachable from the internet." }];
  const app = await setup(context, {
    replies: [{ status: 200, body: { success: true, requestId: 1, post_call_actions_applied: [], post_call_actions_ignored: ignored } }],
  });
  const response = await app.post("/leads", lead);
  assert.deepEqual(response.body.postCallActionsIgnored, ignored);
  assert.deepEqual((await app.read(response.body.leadId)).body.dispatch.postCallActionsIgnored, ignored);
  assert.ok(app.logs.some((line) => line.includes("invalid_url")));
});

test("stores the outcome once per call_id", async (context) => {
  const app = await setup(context);
  const { leadId } = (await app.post("/leads", lead)).body;

  assert.deepEqual((await app.outcome(leadId)).body, { accepted: true, duplicate: false });
  const stored = (await app.read(leadId)).body;
  assert.equal(stored.outcomes.length, 1);
  assert.equal(stored.outcomes[0]!.status, "completed");
  assert.equal(stored.outcomes[0]!.summary, fixture.call_report.summary);
  assert.deepEqual(stored.outcomes[0]!.extractedVariables, fixture.call_report.extracted_variables);

  const repeat = await app.outcome(leadId, { call_status: "failed", call_report: { summary: "changed" } });
  assert.equal(repeat.status, 200);
  assert.equal(repeat.body.duplicate, true);
  assert.deepEqual((await app.read(leadId)).body, stored);
});

test("stores an outcome on the lead it names and on no other", async (context) => {
  const app = await setup(context);
  const first = (await app.post("/leads", lead)).body.leadId;
  const second = (await app.post("/leads", { ...lead, phone: "+15557654321" })).body.leadId;
  await app.outcome(second);
  assert.deepEqual((await app.read(first)).body.outcomes, []);
  assert.equal((await app.read(second)).body.outcomes.length, 1);
});

test("stores the outcome from a body marked call.ended", async (context) => {
  const app = await setup(context);
  const { leadId } = (await app.post("/leads", lead)).body;
  await app.outcome(leadId, { event: "call.ended" });
  assert.equal((await app.read(leadId)).body.outcomes.length, 1);
});

test("stores a call nobody answered, which has no summary or variables", async (context) => {
  const app = await setup(context);
  const { leadId } = (await app.post("/leads", lead)).body;
  await app.outcome(leadId, { call_status: "no-answer", call_report: { interactions: [], tool_calls: [] } });
  const stored = (await app.read(leadId)).body.outcomes[0]!;
  assert.equal(stored.status, "no-answer");
  assert.equal(stored.summary, null);
  assert.deepEqual(stored.extractedVariables, {});
});

test("ignores a transfer result so it cannot overwrite or pose as the call outcome", async (context) => {
  const app = await setup(context);
  const { leadId } = (await app.post("/leads", lead)).body;
  const response = await app.outcome(leadId, { event: "call.transfer_result", call_status: undefined });
  assert.equal(response.status, 200);
  assert.deepEqual((await app.read(leadId)).body.outcomes, []);
});

test("answers clearly for an unknown lead, a bad payload and a wrong secret", async (context) => {
  const app = await setup(context);
  const unknown = await app.outcome("no-such-lead");
  assert.equal(unknown.status, 404);
  assert.equal(unknown.body.error, "unknown_lead");
  assert.equal((await app.post(`/webhooks/omnidimension/${secret}`, { metadata: { lead_id: "x" } })).status, 400);

  const { leadId } = (await app.post("/leads", lead)).body;
  const forged = await app.post("/webhooks/omnidimension/wrong-secret", { ...fixture, metadata: { lead_id: leadId } });
  assert.equal(forged.status, 404);
  assert.deepEqual((await app.read(leadId)).body.outcomes, []);
});

test("shows a lead only with the admin token", async (context) => {
  const app = await setup(context);
  const { leadId } = (await app.post("/leads", lead)).body;
  assert.equal((await app.read(leadId, null)).status, 401);
  assert.equal((await app.read(leadId, "wrong")).status, 401);
  assert.equal((await app.read(leadId)).body.phone, lead.phone);
  assert.equal((await app.read("missing")).status, 404);
});

test("dry run logs the request without secrets and does not dial", async (context) => {
  const app = await setup(context, { live: false });
  const response = await app.post("/leads", lead);
  assert.equal(response.body.status, "dry_run");
  assert.equal(app.sent.length, 0);
  const output = app.logs.join("\n");
  assert.match(output, /calls\/dispatch/);
  assert.match(output, /"to_number": "\+15551234567"/);
  assert.doesNotMatch(output, new RegExp(`${secret}|test-key`));
});

test("refuses to start live without real settings", () => {
  const env = {
    OMNIDIM_API_KEY: "test-key",
    OMNIDIM_AGENT_ID: "158910",
    PUBLIC_URL: "https://callbacks.example.com",
    WEBHOOK_SECRET: secret,
    ADMIN_TOKEN: adminToken,
  };
  assert.equal(readConfig({ live: true, env }).live, true);
  const broken: Record<string, string>[] = [
    { OMNIDIM_API_KEY: "" },
    { OMNIDIM_AGENT_ID: "your-agent-id" },
    { PUBLIC_URL: "http://callbacks.example.com" },
    { PUBLIC_URL: "https://your-server.example" },
    { WEBHOOK_SECRET: "" },
    { WEBHOOK_SECRET: "replace-with-a-long-random-string" },
    { ADMIN_TOKEN: "short" },
  ];
  for (const change of broken) {
    assert.throws(() => readConfig({ live: true, env: { ...env, ...change } }), new RegExp(Object.keys(change)[0]!));
  }
  assert.equal(readConfig({ live: false, env: {} }).live, false);
});
