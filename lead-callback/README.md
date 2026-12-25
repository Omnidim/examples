# Call back a website lead

Someone fills in a "call me" form on your site. Your voice agent calls them right away, and the result of the call is saved against that lead.

```mermaid
sequenceDiagram
  participant Form as Website form
  participant Server as This server
  participant Omni as OmniDimension
  participant Lead as Person
  Form->>Server: POST /leads with consent
  Server->>Omni: POST /calls/dispatch
  Omni->>Lead: The agent calls
  Omni->>Server: POST webhook with summary and variables
  Server->>Server: Save the outcome on the lead
```

Call only people who agreed to be contacted. Follow the calling laws where they live.

Part of [OmniDimension examples](https://github.com/Omnidim/examples).

## Run it locally

You need Node 22. No account or API key is needed. The server starts in dry run mode, which places no calls.

```bash
cd typescript
npm ci
npm start
```

In a second terminal, in the same folder, send a sample lead:

```bash
npm run lead
```

```text
201 {"leadId":"LEAD_ID","status":"dry_run","duplicate":false}
```

The server prints the request it would send:

```json
{
  "method": "POST",
  "url": "https://omnidim.io/api/v1/calls/dispatch",
  "headers": {
    "authorization": "Bearer <OMNIDIM_API_KEY>",
    "content-type": "application/json"
  },
  "body": {
    "agent_id": 123456,
    "to_number": "+15551234567",
    "call_context": {
      "customer_name": "Asha Example",
      "interest": "A product demo",
      "reason_for_call": "They asked for a call back through the website form."
    },
    "metadata": {
      "lead_id": "LEAD_ID"
    },
    "__post_call_actions": {
      "webhook": {
        "enabled": true,
        "url": "https://your-server.example/webhooks/omnidimension/<WEBHOOK_SECRET>",
        "include": [
          "summary",
          "extracted_variables"
        ],
        "extracted_variables": [
          {
            "key": "callback_outcome",
            "prompt": "One of: interested, not_interested, call_later, wrong_number."
          },
          {
            "key": "follow_up_time",
            "prompt": "When the person wants a follow-up, in their words. Empty if they gave no time."
          }
        ],
        "trigger_call_statuses": [
          "completed",
          "voicemail_detected",
          "no-answer",
          "busy",
          "failed",
          "canceled"
        ]
      }
    }
  }
}
```

Then post a sample outcome for that lead. Replace `LEAD_ID` with the `leadId` from your own run:

```bash
npm run outcome -- LEAD_ID
```

```text
200 {"accepted":true,"duplicate":false}
200 {"name":"Asha Example","phone":"+15551234567","interest":"A product demo","id":"LEAD_ID","consent":true,"createdAt":"2026-12-25T05:19:20.301Z","dispatch":{"status":"dry_run"},"outcomes":[{"callId":7651752,"status":"completed","summary":"The person wants a demo and asked for a follow-up tomorrow morning.","extractedVariables":{"callback_outcome":"interested","follow_up_time":"tomorrow morning"}}]}
```

## Run it live

1. Create an outbound agent in the OmniDimension dashboard. Tell it to use `customer_name`, `interest` and `reason_for_call`.
2. Give this server a public HTTPS address. For a test, use a tunnel to port 8788.
3. Copy `.env.example` to `.env`.
4. Set `LIVE=1`, `OMNIDIM_API_KEY`, `OMNIDIM_AGENT_ID` and `PUBLIC_URL`.
5. Set `WEBHOOK_SECRET` and `ADMIN_TOKEN` to two different random strings.
6. If you want to choose the calling number, set `OMNIDIM_FROM_NUMBER_ID`.
7. Run `npm start`.
8. Run `npm run lead -- +15551234567`, with `+15551234567` replaced by your own number. This places a real call.

The webhook is sent with each call, as [per-call post-call actions](https://docs.omnidim.io/docs/per-call-post-call-actions). For these calls it replaces the post-call actions saved on the agent. If your agent also updates a CRM or a sheet, those actions do not run for these calls.

## Endpoints

| Request | What it does |
| --- | --- |
| `POST /leads` | Takes `name`, `phone` (E.164), optional `interest` and `consent: true`, then calls. |
| `POST /webhooks/omnidimension/{secret}` | Saves the call status, summary and extracted variables. |
| `GET /leads/{id}` | Shows the lead. Needs `Authorization: Bearer <ADMIN_TOKEN>`. |

The `status` in the `POST /leads` answer says what happened:

| Status | HTTP | Meaning |
| --- | --- | --- |
| `dry_run` | 201 | Dry run. No call. |
| `dispatched` | 201 | The call is queued. |
| `dispatch_rejected` | 502 | The call was not placed. The person can submit again. |
| `dispatch_unknown` | 202 | No clear answer: a timeout, network error, server error or unexpected response. The call may or may not be placed. |

A repeat of the same phone inside 10 minutes places no call. It answers 200 with only `{"duplicate":true}`, so a stranger who types someone's number learns no lead id or call details. Change the window with `DEDUPE_MINUTES`.

This server never redials by itself. The dispatch endpoint has no idempotency key, so a retry after a timeout can call the person twice. See [errors and retries](https://docs.omnidim.io/docs/api-reference/errors). For `dispatch_unknown`, check your call logs before you call again.

If the API skips the webhook, the call still goes out and no outcome comes back. The server logs a warning and keeps `postCallActionsIgnored` on the lead. A common cause is a `PUBLIC_URL` that the internet cannot reach.

## Test

```bash
npm run check
npm test
```

The tests use a local stand-in for the API. They place no calls.

## Limits

- Leads live in memory and are lost on restart. Replace `MemoryLeadStore` in `src/store.ts` with a database. Take a lock per phone and hold it for both the duplicate check and the insert, for example Postgres `pg_advisory_xact_lock(hashtext(phone))`. A transaction alone does not stop two concurrent inserts at `READ COMMITTED`. Keep `call_id` unique.
- The duplicate guard is lost on restart too, so the same phone can be called again right after one.
- An outcome for a lead the server does not have gets a 404. OmniDimension does not retry a 404, so that outcome is not sent again.
- OmniDimension webhooks are not signed. The secret in the webhook URL is the only check, so use HTTPS and keep that URL out of your logs.
- `POST /leads` has no rate limit and cannot prove who typed the number. Before you go live, add bot protection and rate limits, or anyone can make your agent call any number.
- The server listens on `127.0.0.1` only. A tunnel or proxy still exposes every endpoint, so keep `ADMIN_TOKEN` secret.
- The server sends no CORS headers. Post the form to your own backend or proxy it on the same origin.
- Lead records hold personal data. Decide how long you keep them.

## Docs

- [Dispatch call](https://docs.omnidim.io/docs/api-reference/calls/dispatchCall)
- [Per-call post-call actions](https://docs.omnidim.io/docs/per-call-post-call-actions)
- [Webhook payload](https://docs.omnidim.io/docs/api-reference/webhook-payload)

## Help

- [Join our Discord community ↗](https://discord.gg/kdjzykMTHJ) for help adapting this pattern.
