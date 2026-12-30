<p align="center">
  <a href="https://omnidim.io">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/omnidim-icon-dark.png">
      <source media="(prefers-color-scheme: light)" srcset="./assets/omnidim-icon-light.png">
      <img src="./assets/omnidim-icon-light.png" width="84" alt="OmniDimension">
    </picture>
  </a>
</p>

<h1 align="center">OmniDimension examples</h1>

<p align="center">Reference implementations for connecting voice agents to the systems you already use.</p>

<p align="center">
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-0d9488" alt="MIT license"></a>
  <a href="https://docs.omnidim.io/docs"><img src="https://img.shields.io/badge/docs-OmniDimension-0d9488" alt="OmniDimension developer documentation"></a>
  <a href="https://discord.gg/kdjzykMTHJ"><img src="https://img.shields.io/badge/community-Discord-5865F2?logo=discord&logoColor=white" alt="Join our Discord community"></a>
</p>

## Solve a whole job

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="./lead-callback"><strong>Call back a website lead</strong></a><br>
      Call people right after they ask, and save the outcome on the lead.
    </td>
    <td width="50%" valign="top">
      <a href="./whatsapp-follow-up"><strong>Follow up a missed call on WhatsApp</strong></a><br>
      Send an approved template when nobody answers, and let your agent take the reply.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="./agent-tests"><strong>Test an agent before callers hear it</strong></a><br>
      Play scripted chats against your latest edits, and fail CI when the agent misbehaves.
    </td>
  </tr>
</table>

## Connect your product

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="./web-voice"><strong>Add voice to your website</strong></a><br>
      Browser calls with live transcripts, mute, and hang-up controls.
    </td>
    <td width="50%" valign="top">
      <a href="./custom-api"><strong>Connect the agent to your backend</strong></a><br>
      Let an agent look up data or take an approved action through your API.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="./outbound-calls"><strong>Run outbound calls from your data</strong></a><br>
      Validate a lead list, review a dry run, then dispatch a campaign.
    </td>
    <td width="50%" valign="top">
      <a href="./webhooks"><strong>Receive completed-call outcomes</strong></a><br>
      Deliver summaries and extracted data to a workflow you control.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="./bulk-campaigns"><strong>Operate a campaign end to end</strong></a><br>
      Draft it, batch in contacts, rotate numbers, steer it live, read results.
    </td>
    <td width="50%" valign="top">
      <a href="./reseller-onboarding"><strong>Onboard a client as a reseller</strong></a><br>
      Create it, fund it, verify it on a carrier, buy it a number.
    </td>
  </tr>
</table>

## Run it your way

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="./mcp"><strong>Manage agents from your coding client</strong></a><br>
      Connect OmniDimension to Claude Code, Codex, Grok Build, or VS Code.
    </td>
    <td width="50%" valign="top">
      <a href="https://n8n.io/integrations/omnidimension-trigger/"><strong>Build it without code ↗</strong></a><br>
      Our verified n8n node runs calls and reacts to them from a workflow editor.
    </td>
  </tr>
</table>

## Let your coding assistant read the docs

Docs MCP lets a coding assistant search the OmniDimension docs and API reference and find the right API call. It needs no sign-in.

```bash
claude mcp add --transport http omnidim-docs https://docs.omnidim.io/mcp --scope user
```

For every other client, see the [Docs MCP guide](https://docs.omnidim.io/docs/mcp/docs-server).

## How they fit together

```mermaid
%%{init: {'theme': 'neutral'}}%%
flowchart TB
  Website[Website or product] <--> |web-voice| Agent[OmniDimension agent]
  Agent <--> |custom-api| Backend[Backend or REST API]
  Leads[Lead list or CRM] --> |outbound-calls| Agent
  Ops[Campaign operator] --> |bulk-campaigns| Agent
  Agent --> |webhooks| Destination[CRM, workflow, or data store]
  Client[AI coding client] <--> |mcp| Agent
  Reseller[Reseller product] --> |reseller-onboarding| Tenant[Client account and its number]
  Tenant --> Agent
```

Want a finished agent rather than the wiring? See [example
builds](https://docs.omnidim.io/docs/examples) for booking, support, recruiting,
and more.

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md). Never put API keys, recordings, or
customer data in an issue or pull request. [SECURITY.md](./SECURITY.md) covers
reporting a vulnerability.
