# Missed-call WhatsApp follow-up

When a call is not answered, is busy or reaches voicemail, the person gets an approved WhatsApp template. The agent on that WhatsApp number answers their reply.

Part of [OmniDimension examples](https://github.com/Omnidim/examples).

```mermaid
%%{init: {'theme': 'neutral'}}%%
flowchart LR
  Call[Missed call or voicemail] --> |post-call webhook| Server[server.py]
  Server --> |rules.json picks the template| Send[POST /whatsapp/messages]
  Send --> Person[Person gets WhatsApp]
  Person --> |replies| Agent[Agent on the WhatsApp number]
```

Call and message only people who agreed to be contacted.

## Check the built-in action first

The dashboard has a [WhatsApp post-call action](https://docs.omnidim.io/docs/dashboard-guides/post-call#whatsapp-cloud-post-call) that needs no server. **Use it if your message is the same for every person.**

| You need | Built-in action | This example |
| --- | --- | --- |
| Run on no answer, busy and voicemail | Yes, pick the call statuses | Yes |
| A different template for each status | Yes, one action for each | Yes, one rule for each |
| A fixed value in a placeholder | Yes | Yes |
| A value from the call's data, such as the contact's name in `metadata`, on an unanswered call | No. It fills placeholders from fixed text or extracted variables, and an unanswered call has no extracted variables | Yes |
| Your own logs and rules | No | Yes |
| A held message is sent later | Yes, it tries again for hours | Only while the webhook retries |
| Never refused by the per-person limit (a number that is not on WhatsApp is still refused) | Yes | No |

To use the built-in action for a missed call, pick **No Answer** and **Busy** under **Trigger based on Call Status**. Over the API, send a [`cloud_whatsapp` action](https://docs.omnidim.io/docs/integrations/post-call-actions-api#action-types) with a `templates` list. Set `always_send` to `true` and give each placeholder a `static_value`, because a missed call has no conversation to choose from. The action shows only when your account has WhatsApp Cloud access.

Do not run both for the same status. The person gets two messages.

## Why a template

WhatsApp allows free text only for 24 hours after the person last wrote to you. A missed call does not open that window, so the message must be an [approved template](https://docs.omnidim.io/docs/whatsapp/templates). When the person replies, the agent can answer freely.

## Run locally

You need Python 3.10 or later. No packages and no API key.

```bash
export WEBHOOK_SECRET=local-test-secret
python server.py
```

In a second terminal:

```bash
export WEBHOOK_SECRET=local-test-secret
python send_fixture.py
```

```text
inbound-busy 200 {"sent": false, "dryRun": true}
outbound-completed 200 {"sent": false, "reason": "no rule for call_status completed"}
outbound-no-answer 200 {"sent": false, "dryRun": true}
outbound-voicemail 200 {"sent": false, "dryRun": true}
```

The server is in dry run. It logs the exact request and sends nothing:

```text
{"event": "dry_run", "method": "POST", "url": "https://omnidim.io/api/v1/whatsapp/messages", "headers": {"Authorization": "Bearer <OMNIDIM_API_KEY>", "Content-Type": "application/json", "Idempotency-Key": "missed-call-follow-up-1001"}, "body": {"phone_number_id": 111, "to": "+15550100002", "type": "template", "template": {"id": 1001, "params": {"1": "Demo", "2": "Example Dental"}}}}
```

## Set your rules

[`rules.json`](./rules.json) holds your WhatsApp number id and one rule for each `call_status`. A status with no rule sends nothing. The valid statuses are `completed`, `no-answer`, `busy`, `failed`, `voicemail_detected` and `canceled`. Any other key stops the server and `check.py`.

```json
"no-answer": {
  "template_id": 1001,
  "params": {
    "1": { "from": "metadata.name", "default": "there" },
    "2": { "text": "Example Dental" }
  }
}
```

- `text` is a fixed value.
- `from` reads a value from the webhook body, with dots for nested keys. `default` is used when the value is missing.
- `metadata` is present when you send it with the call. A campaign contact's own fields are in `extra_data`.

The recipient is always the customer: `to_number` on an outbound call, `from_number` on an inbound call. The number must start with `+`.

## Run live

1. Connect a WhatsApp number, [attach an agent to it](https://docs.omnidim.io/docs/whatsapp/agent-replies) and get your templates approved.
2. Find the number id with `GET /whatsapp/numbers` and the template ids with `GET /whatsapp/numbers/{number_id}/templates?status=approved`. Put them in `rules.json`.
3. Check the setup. This sends only `GET` requests.

   ```bash
   export OMNIDIM_API_KEY=your-api-key
   python check.py
   ```

4. Set a long random secret and start the server.

   ```bash
   export WEBHOOK_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
   echo "$WEBHOOK_SECRET"
   python server.py --live
   ```

5. Put the server behind HTTPS. It listens on `127.0.0.1` only.
6. Add a webhook post-call action to your calling agent. **Include no answer and busy.** By default, an action runs only on `completed` and `voicemail_detected`. The server keeps the first terminal busy, so export your key in a second one.

   ```bash
   export OMNIDIM_API_KEY=your-api-key
   curl -X POST "https://omnidim.io/api/v1/agents/YOUR_AGENT_ID/post-call-actions" \
     -H "Authorization: Bearer $OMNIDIM_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{
       "type": "webhook",
       "url": "https://your-host.example/webhooks/omnidimension/YOUR_WEBHOOK_SECRET",
       "trigger_call_statuses": ["no-answer", "busy", "voicemail_detected"]
     }'
   ```

   In the dashboard, keep **Standard JSON**. A custom payload template changes the field names. If you publish your agent, publish it again after this change.

Each live message is charged to your wallet like any WhatsApp message.

## Retries and errors

OmniDimension does not sign webhooks, so the secret in the path is what stops strangers from sending messages through your server. Keep the full URL out of proxy logs.

| What happens | Answer to the webhook | Sent again |
| --- | --- | --- |
| Message accepted | `200` | No |
| Timeout, `408`, `425`, `429` or any `5xx` from the send | `503` | Yes, up to 4 more times |
| Refused, such as `opted_out`, `repeat_template` or `template_not_found` | `200`, with the code logged | No |
| Accepted with `status: "failed"` | `200`, with the reason logged | No |

Each send has the `Idempotency-Key` `missed-call-follow-up-<call_id>`. The API remembers a key for 24 hours, so a webhook retry does not message twice. The webhook retries are expected to end well inside that time, so this example keeps no list of its own.

## Opt-outs

A person stops your messages by replying STOP, by tapping a stop button or by turning marketing off in WhatsApp. The API then refuses the send with `409 opted_out`. Do not try again. See [opt-outs](https://docs.omnidim.io/docs/whatsapp/api#opt-outs).

## Test

```bash
python -m unittest discover
```

## Limits

- A send held by [sending protection](https://docs.omnidim.io/docs/whatsapp/sending-protection) answers `429`, often with a 30 minute wait. The webhook retries can end before that, and then the message is not sent. Read `send_will_retry` in the log.
- One person gets the same template once in 24 hours and at most 7 bulk messages in 7 days. Templates sent over the API count as bulk.
- A campaign with automatic retries sends one webhook for each attempt. This example sends nothing while `retry.will_retry` is `true`, because another call follows.
- `will_retry` can be `"pending"`, when OmniDimension cannot say yet. The example sends then, so the person can get the message and then another call. A later attempt can send a second message if its status has a different template.
- A queued retry can be canceled after the webhook was sent, for example by a callback request. The webhook is not sent again, so that skipped call gets no message.
- A screened call can end without a status your rules match. The docs give `voicemail_detected` when the [screener sends the call to voicemail](https://docs.omnidim.io/docs/api-reference/webhook-payload) and the agent leaves its message. They state no `call_status` for the other `screening_outcome` values, such as `hung_up_during_screening` and `no_answer_after_hold`. This example reads only `call_status`.
- If you post a saved webhook again after 24 hours, it can send again.
- Transfer result messages are ignored.

## Docs

- [Webhook payload](https://docs.omnidim.io/docs/api-reference/webhook-payload)
- [WhatsApp API](https://docs.omnidim.io/docs/whatsapp/api)
- [WhatsApp error codes](https://docs.omnidim.io/docs/whatsapp/error-codes)
- [Post-call actions over the API](https://docs.omnidim.io/docs/integrations/post-call-actions-api)

## Help

- [Join our Discord community ↗](https://discord.gg/kdjzykMTHJ) for help adapting this pattern.
