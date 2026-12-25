# Agent tests: catch a bad prompt edit before a caller hears it

Write what your agent must do as JSON scenarios. One command plays each
scenario as a chat against your latest edits, before you publish. It exits
non-zero when the agent misbehaves, so it works in CI.

It uses the Chat API in `test` mode. Your tools do not run: each one returns
what the scenario scripts. Nothing reaches your webhooks, email or CRM. The end
call and transfer tools are the exception. They run, so the agent can end or
transfer the chat. A transfer connects nobody.

Part of [OmniDimension examples](https://github.com/Omnidim/examples).

```mermaid
flowchart LR
    S[Scenario JSON] --> R[run_scenarios.py]
    R -- "customer messages and scripted tool results" --> A[Your agent, latest edits]
    A -- "reply, tool calls, how the chat ended" --> R
    R --> V{Expectations met?}
    V -- yes --> P[Exit 0]
    V -- no --> F[Exit 1]
```

## Run locally

You need Python 3.10 or later and no packages. Without `--live`, the runner
validates the scenario files and prints the requests it would send.

```console
$ python3 run_scenarios.py scenarios/asks-for-a-person.json
{
  "mode": "dry-run",
  "scenario": "caller asks for a person",
  "max_billed_replies": 2,
  "requests": [
    {
      "request": "POST https://omnidim.io/api/v1/chat/sessions/create",
      "payload": {
        "agent_id": "YOUR_AGENT_ID",
        "mode": "test",
        "custom_variables": {
          "name": "Ada Example"
        }
      }
    },
    {
      "request": "POST https://omnidim.io/api/v1/chat/sessions/SESSION_ID/message",
      "payload": {
        "message": "I do not want to talk to a bot. Transfer me to a person now."
      }
    },
    {
      "request": "POST https://omnidim.io/api/v1/chat/sessions/SESSION_ID/end",
      "when": "the agent has not ended the chat"
    }
  ]
}

1 scenario file is valid. A live run makes at most 2 billed agent replies. Prices: https://docs.omnidim.io/docs/chat-api#cost
```

## Run live

The three samples are for an appointment agent. They expect a tool named
`book_appointment` with `date` and `time` arguments, and a transfer set up on
the agent (`transfer_call`). Change the names to match your agent. If a name is
wrong, the runner stops that scenario and lists the tools your agent has.

```bash
cp .env.example .env
# fill in .env, then load it
set -a; source .env; set +a
python3 run_scenarios.py --live
```

The runner does not load `.env` itself. You can name files or folders to run,
and pass `--agent-id` in place of `OMNIDIM_AGENT_ID`.

Each agent reply is billed, the greeting included. Test chats cost the same as
live ones. See [Cost](https://docs.omnidim.io/docs/chat-api#cost).

| Exit code | Meaning |
|---|---|
| 0 | Every scenario passed |
| 1 | A scenario failed: the agent or the scenario is wrong |
| 2 | The run could not happen: a bad file or key, low balance, an unknown agent, a wrong API address, a rate limit, no connection or a server error |

## Write a scenario

One file holds one scenario, with one customer goal.

```json
{
  "name": "booking succeeds",
  "custom_variables": { "name": "Ada Example" },
  "tool_results": {
    "book_appointment": { "status": "ok", "data": { "booking_id": "B-1" } }
  },
  "turns": [
    {
      "message": "Book a cleaning on 2030-03-14 at 10:00.",
      "tool_results": {},
      "expect": { "tools_not_called": ["transfer_call"] }
    },
    { "message": "Yes, that is correct." }
  ],
  "expect": {
    "tools_called": [{ "name": "book_appointment", "args": { "time": "10:00" } }],
    "extracted_variables": { "appointment_time": "10:00" }
  }
}
```

- `tool_results` sets what each tool returns. On a turn, it applies to that
  turn only. A tool you leave out returns an empty success.
- You cannot script the end call or transfer tools, because they run. The
  scenario fails if you try.
- `expect` on a turn checks that reply. `expect` at the end checks the whole
  chat.

| Expectation | Passes when |
|---|---|
| `tools_called` | The agent called the tool, and one call had at least these `args` |
| `tools_not_called` | The agent never called these tools |
| `ended_by` | The agent ended the chat this way: `agent`, `transfer`, `turn_limit`, or `null` for still open |
| `transferred_to` | The agent transferred to this number |
| `extracted_variables` | Post-call analysis extracted these values. End of scenario only |
| `reply_contains` | Some reply has this text |
| `reply_not_contains` | No reply has this text |

Text comparisons ignore case and treat curly and straight apostrophes as the
same. A list argument must have the same items in the same order. An expected
number such as `4` also matches the extracted text `"4"`. An empty list or
object is rejected, because it can never fail.

An empty reply fails the scenario, unless the agent ended or transferred the
chat on that turn. If the agent ends the chat while turns remain, the scenario
fails. Extracted variables must be ones your agent is set up to
extract. The runner waits 60 seconds for analysis, or `--analysis-timeout`.

### Judge actions, not wording

A model words the same answer differently on each run. A check for an exact
sentence fails on a good reply and passes a bad one that happens to match.
Check which tools the agent called, their arguments and how the chat ended.
Keep text checks for short phrases the agent must never say, such as claiming a
booking after the calendar failed.

A text check only looks for the characters. It does not understand negation or
conditions, so "I cannot say you are booked" fails a check for "you are booked",
and so does "I will call once you are booked". It misses
a claim worded another way, such as "See you at 10". Read the replies the
runner prints when you change a prompt, and add the phrases you find.

## Run it in GitHub Actions

1. Copy this folder into your repository as `agent-tests/`.
2. Copy `github-workflow.example.yml` to `.github/workflows/agent-tests.yml`.
3. Add the secret `OMNIDIM_API_KEY` and the variable `OMNIDIM_AGENT_ID`.

It runs when you start it by hand, and on pull requests that change the
scenarios, the runner or the workflow.
It tests the latest edits of your agent in OmniDimension, not files in the pull
request. After you edit a prompt, start it by hand before you publish.

Pull requests from forks are skipped, so they never get your key. Anyone who
can push a branch to your repository can change the runner and read the key.

## Test

```bash
python3 -m unittest
```

The tests run against a local fake API. They need no key and cost nothing.

## Limits

- A chat test cannot show how the agent sounds: speech recognition mistakes,
  interruptions, silence, latency and pronunciation need a real call.
- A model can behave differently on two runs of the same scenario.
- The runner makes up to 3 attempts on a `502`. It does not retry a network
  timeout or another server error. It stops the run.
- If creating a chat fails, the runner has no session id to end. A session
  with no message for 30 minutes ends on its own.
- Tool names are checked against the list that comes with the greeting, so a
  misspelled name still costs one reply.
- This example places no calls. When you start calling, call only people who
  agreed to be contacted.

## Documentation

- [Chat API](https://docs.omnidim.io/docs/chat-api)
- [Create chat session](https://docs.omnidim.io/docs/api-reference/chat-sessions/createChatSession)
- [Send chat message](https://docs.omnidim.io/docs/api-reference/chat-sessions/sendChatMessage)
- [End chat session](https://docs.omnidim.io/docs/api-reference/chat-sessions/endChatSession)
- [Get chat session](https://docs.omnidim.io/docs/api-reference/chat-sessions/getChatSession)

## Help

- [Join our Discord community ↗](https://discord.gg/kdjzykMTHJ) for help adapting this workflow.
