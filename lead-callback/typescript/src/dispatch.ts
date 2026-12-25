// SPDX-License-Identifier: MIT

import type { Config } from "./config.js";
import { asRecord, type IgnoredAction, type Lead, type SettledDispatch } from "./lead.js";

const statusesThatMeanNoCall = new Set([400, 401, 402, 403, 404, 405, 429]);

function nothingIfNotJson(error: unknown): undefined {
  if (!(error instanceof SyntaxError)) throw error;
}

export function dispatchRequest(config: Config, lead: Lead) {
  return {
    method: "POST",
    url: `${config.apiBaseUrl}/calls/dispatch`,
    headers: { authorization: `Bearer ${config.apiKey}`, "content-type": "application/json" },
    body: {
      agent_id: config.agentId,
      to_number: lead.phone,
      ...(config.fromNumberId === undefined ? {} : { from_number_id: config.fromNumberId }),
      call_context: {
        customer_name: lead.name,
        ...(lead.interest === undefined ? {} : { interest: lead.interest }),
        reason_for_call: "They asked for a call back through the website form.",
      },
      metadata: { lead_id: lead.id },
      __post_call_actions: {
        webhook: {
          enabled: true,
          url: `${config.publicUrl}/webhooks/omnidimension/${encodeURIComponent(config.webhookSecret)}`,
          include: ["summary", "extracted_variables"],
          extracted_variables: [
            { key: "callback_outcome", prompt: "One of: interested, not_interested, call_later, wrong_number." },
            { key: "follow_up_time", prompt: "When the person wants a follow-up, in their words. Empty if they gave no time." },
          ],
          trigger_call_statuses: ["completed", "voicemail_detected", "no-answer", "busy", "failed", "canceled"],
        },
      },
    },
  };
}

export function redactedRequest(config: Config, lead: Lead): string {
  const request = dispatchRequest({ ...config, apiKey: "<OMNIDIM_API_KEY>", webhookSecret: "" }, lead);
  request.body.__post_call_actions.webhook.url += "<WEBHOOK_SECRET>";
  return JSON.stringify(request, null, 2);
}

export async function dispatchCall(config: Config, lead: Lead): Promise<SettledDispatch> {
  const { url, body, ...init } = dispatchRequest(config, lead);
  try {
    const response = await fetch(url, {
      ...init,
      body: JSON.stringify(body),
      redirect: "error",
      signal: AbortSignal.timeout(config.dispatchTimeoutMs),
    });
    const answer = asRecord(await response.json().catch(nothingIfNotJson));
    const reason = String(answer?.error_description ?? answer?.error ?? `HTTP ${response.status}`);

    if (statusesThatMeanNoCall.has(response.status)) return { status: "dispatch_rejected", reason };
    if (!response.ok) return { status: "dispatch_unknown", reason };
    if (answer?.success === false) return { status: "dispatch_rejected", reason };
    if (answer?.success !== true) return { status: "dispatch_unknown", reason: "The answer did not confirm the call" };

    const ignored = answer.post_call_actions_ignored;
    return {
      status: "dispatched",
      requestId: typeof answer.requestId === "number" ? answer.requestId : null,
      postCallActionsIgnored: Array.isArray(ignored) ? (ignored as IgnoredAction[]) : [],
    };
  } catch (error) {
    return { status: "dispatch_unknown", reason: error instanceof Error ? error.message : "request failed" };
  }
}
