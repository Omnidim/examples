// SPDX-License-Identifier: MIT

export type LeadInput = {
  name: string;
  phone: string;
  interest?: string;
};

export type IgnoredAction = {
  channel: string | null;
  code: string;
  message: string;
};

export type SettledDispatch =
  | { status: "dry_run" }
  | { status: "dispatched"; requestId: number | null; postCallActionsIgnored: IgnoredAction[] }
  | { status: "dispatch_rejected"; reason: string }
  | { status: "dispatch_unknown"; reason: string };

export type Dispatch = { status: "pending" } | SettledDispatch;

export type Outcome = {
  callId: number;
  status: string;
  summary: string | null;
  extractedVariables: Record<string, unknown>;
};

export type Lead = LeadInput & {
  id: string;
  consent: true;
  createdAt: string;
  dispatch: Dispatch;
  outcomes: Outcome[];
};

export function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined;
}

function text(value: unknown, maxLength: number): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed.length > 0 && trimmed.length <= maxLength ? trimmed : undefined;
}

export function parseLead(value: unknown): { ok: true; lead: LeadInput } | { ok: false; errors: string[] } {
  const body = asRecord(value) ?? {};
  const errors: string[] = [];
  const name = text(body.name, 100);
  const phone = typeof body.phone === "string" && /^\+[1-9]\d{6,14}$/.test(body.phone) ? body.phone : undefined;
  const hasInterest = body.interest !== undefined && body.interest !== "";
  const interest = hasInterest ? text(body.interest, 500) : undefined;

  if (!name) errors.push("name is required, up to 100 characters");
  if (!phone) errors.push("phone must be in E.164 form, such as +15551234567");
  if (hasInterest && !interest) errors.push("interest must be text, up to 500 characters");
  if (body.consent !== true) errors.push("consent must be true");

  if (errors.length > 0 || !name || !phone) return { ok: false, errors };
  return { ok: true, lead: interest ? { name, phone, interest } : { name, phone } };
}

export function parseOutcome(value: unknown): { leadId: string | undefined; outcome: Outcome } | undefined {
  const body = asRecord(value);
  if (!body || typeof body.call_id !== "number" || typeof body.call_status !== "string") return undefined;
  const report = asRecord(body.call_report);
  const leadId = asRecord(body.metadata)?.lead_id;
  return {
    leadId: typeof leadId === "string" ? leadId : undefined,
    outcome: {
      callId: body.call_id,
      status: body.call_status,
      summary: typeof report?.summary === "string" ? report.summary : null,
      extractedVariables: asRecord(report?.extracted_variables) ?? {},
    },
  };
}
