// SPDX-License-Identifier: MIT

import type { Dispatch, Lead, Outcome } from "./lead.js";

export interface LeadStore {
  claimPhone(lead: Lead, windowMs: number): Promise<{ created: boolean; lead: Lead }>;
  get(id: string): Promise<Lead | undefined>;
  setDispatch(id: string, dispatch: Dispatch): Promise<void>;
  addOutcome(id: string, outcome: Outcome): Promise<"recorded" | "duplicate" | "unknown_lead">;
}

export class MemoryLeadStore implements LeadStore {
  readonly #leads = new Map<string, Lead>();
  readonly #latestByPhone = new Map<string, string>();

  async claimPhone(lead: Lead, windowMs: number): Promise<{ created: boolean; lead: Lead }> {
    const latest = this.#leads.get(this.#latestByPhone.get(lead.phone) ?? "");
    const blocks = latest
      && latest.dispatch.status !== "dispatch_rejected"
      && Date.parse(lead.createdAt) - Date.parse(latest.createdAt) < windowMs;
    if (blocks) return { created: false, lead: latest };
    this.#leads.set(lead.id, lead);
    this.#latestByPhone.set(lead.phone, lead.id);
    return { created: true, lead };
  }

  async get(id: string): Promise<Lead | undefined> {
    return this.#leads.get(id);
  }

  async setDispatch(id: string, dispatch: Dispatch): Promise<void> {
    const lead = this.#leads.get(id);
    if (lead) lead.dispatch = dispatch;
  }

  async addOutcome(id: string, outcome: Outcome): Promise<"recorded" | "duplicate" | "unknown_lead"> {
    const lead = this.#leads.get(id);
    if (!lead) return "unknown_lead";
    if (lead.outcomes.some((stored) => stored.callId === outcome.callId)) return "duplicate";
    lead.outcomes.push(outcome);
    return "recorded";
  }
}
