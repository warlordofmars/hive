# MCP tools overview

Hive exposes MCP tools that your AI agent can call during a conversation. You don't invoke these directly — your agent decides when to use them based on your instructions.

## Tool summary

| Tool | What it does |
| --- | --- |
| [`remember`](/tools/remember) | Store or update a memory |
| [`remember_blob`](/tools/remember-blob) | Store a binary memory sent as Base64 |
| [`blob_upload_url`](/tools/blob-upload-url) | Get a short-lived URL to upload an image from disk, without the model carrying the bytes |
| [`blob_commit`](/tools/blob-upload-url#blob-commit) | Verify an uploaded image and make it a memory |
| [`blob_download_url`](/tools/blob-download-url) | Get a short-lived link to download a file memory to disk |
| [`share_file`](/tools/share-file) | Save an image from ChatGPT into memory (Hive fetches the file) |
| [`checkin`](/tools/agent-mail#checkin) | Tell Hive which agent you are, so mail addressed to you reaches you |
| [`inbox`](/tools/agent-mail#inbox) | Read your unread agent mail, optionally waiting for it to arrive |
| [`checkout`](/tools/agent-mail#checkout) | End your check-in when your session is over |
| [`agents`](/tools/agent-mail#agents) | List the agents in your workspace with presence and unread mail |
| [`recall`](/tools/recall) | Retrieve a memory by its key |
| [`forget`](/tools/forget) | Delete a memory by its key |
| [`list_memories`](/tools/list-memories) | List all memories with a given tag |
| [`search_memories`](/tools/search-memories) | Search memories by semantic similarity |
| [`summarize_context`](/tools/summarize-context) | Summarise all memories on a topic |
| [`pack_context`](/tools/pack-context) | Token-budget-aware context pack for agents |

## Scopes

OAuth tokens may carry `memories:read` and/or `memories:write`. Each scope grants the tools listed below; `ping` is the one tool that needs only a valid Bearer token.

| Scope | Grants access to |
| --- | --- |
| `memories:read` | `recall`, `list_memories`, `list_tags`, `memory_history`, `relate_memories`, `search_memories`, `summarize_context`, `pack_context`, `blob_download_url`, `agents`, `inbox` with `peek=true` |
| `memories:write` | `remember`, `remember_if_absent`, `remember_blob`, `blob_upload_url`, `blob_commit`, `share_file`, `forget`, `forget_all`, `redact_memory`, `restore_memory`, `checkin`, `checkout`, `inbox` |
| _(none required)_ | `ping` — health check, requires only a valid Bearer token |

Tokens issued through the standard OAuth flow get both scopes by default.

## How your agent uses the tools

You typically don't need to tell your agent which tool to use — just give natural language instructions:

- *"Remember that..."* → `remember`
- *"What did we decide about...?"* → `recall` or `search_memories`
- *"List everything tagged..."* → `list_memories`
- *"Forget the..."* → `forget`
- *"Give me a summary of..."* → `summarize_context`
- *"Fill my remaining context window with..."* → `pack_context`
- *"Upload ./diagram.png to Hive"* → `blob_upload_url`, then `blob_commit`
- *"Save the diagram from Hive to disk"* → `blob_download_url`
- *"Save this image to Hive"* (in ChatGPT) → `share_file`
- *"Check my Hive mail"* → `inbox`
- *"Ask mc-code and wait for the answer"* → `agents`, `remember`, then `inbox` with `wait_s`

## Progress notifications

Tools whose expected duration exceeds ~2 seconds emit MCP [`notifications/progress`](https://modelcontextprotocol.io/specification/2025-06-18/basic/utilities/progress) events at each major stage of work. Supporting clients (Claude Desktop, Claude Code) render these as a progress indicator or streaming status line.

Currently emitted by:

- `search_memories` — reports at 3 stages (vector search → hydrate → rank)
- `summarize_context` — reports at 2 stages (retrieve → synthesise)

Clients that don't support progress notifications ignore them — the tool still returns its normal final result. Emission is best-effort: if the transport rejects a notification, the tool continues without raising.
