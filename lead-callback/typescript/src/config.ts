// SPDX-License-Identifier: MIT

import { existsSync } from "node:fs";

export function loadDotEnv(): void {
  if (existsSync(".env")) process.loadEnvFile(".env");
}

export type Config = {
  live: boolean;
  apiBaseUrl: string;
  apiKey: string;
  agentId: number;
  fromNumberId: number | undefined;
  publicUrl: string;
  webhookSecret: string;
  adminToken: string;
  dedupeWindowMs: number;
  dispatchTimeoutMs: number;
};

export const dryRunDefaults = {
  webhookSecret: "dry-run-webhook-secret",
  adminToken: "dry-run-admin-token",
  agentId: "123456",
  publicUrl: "https://your-server.example",
};

export function readConfig({ env, live }: { env: Record<string, string | undefined>; live: boolean }): Config {
  const setting = (name: string, dryRunDefault: string): string => env[name] || (live ? "" : dryRunDefault);

  const config: Config = {
    live,
    apiBaseUrl: (env.OMNIDIM_API_BASE_URL || "https://omnidim.io/api/v1").replace(/\/+$/, ""),
    apiKey: env.OMNIDIM_API_KEY ?? "",
    agentId: Number(setting("OMNIDIM_AGENT_ID", dryRunDefaults.agentId)),
    fromNumberId: env.OMNIDIM_FROM_NUMBER_ID ? Number(env.OMNIDIM_FROM_NUMBER_ID) : undefined,
    publicUrl: setting("PUBLIC_URL", dryRunDefaults.publicUrl).replace(/\/+$/, ""),
    webhookSecret: setting("WEBHOOK_SECRET", dryRunDefaults.webhookSecret),
    adminToken: setting("ADMIN_TOKEN", dryRunDefaults.adminToken),
    dedupeWindowMs: Number(env.DEDUPE_MINUTES || 10) * 60_000,
    dispatchTimeoutMs: 15_000,
  };

  const require = (valid: boolean, message: string): void => {
    if (!valid) throw new Error(message);
  };
  const isId = (value: number): boolean => Number.isInteger(value) && value > 0;
  const isSecret = (value: string): boolean => value.length >= 16 && !value.startsWith("replace-with");

  require(config.dedupeWindowMs > 0, "DEDUPE_MINUTES must be a number above 0");
  require(config.fromNumberId === undefined || isId(config.fromNumberId), "OMNIDIM_FROM_NUMBER_ID must be a phone number id");
  if (live) {
    require(config.apiKey !== "", "OMNIDIM_API_KEY is required for live calls");
    require(isId(config.agentId), "OMNIDIM_AGENT_ID must be an agent id");
    require(
      config.publicUrl.startsWith("https://") && !config.publicUrl.startsWith(dryRunDefaults.publicUrl),
      "PUBLIC_URL must be the public https URL of this server",
    );
    require(isSecret(config.webhookSecret), "WEBHOOK_SECRET must be a random string of 16 or more characters");
    require(isSecret(config.adminToken), "ADMIN_TOKEN must be a random string of 16 or more characters");
  }
  return config;
}
