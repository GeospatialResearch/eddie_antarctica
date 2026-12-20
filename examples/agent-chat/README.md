# Agent chat (local demo)

A chat page beside the twin's own Terria map. An agent answers from the MCP adapter's tools
(`src/eddie_antarctica/mcp_server.py`) only. A layer it maps with `run_process` is added to the map on the
right, and a point it queries is drawn as a chart under the chat. It runs on your machine and is not part of the
Docker images; your API key stays in this process and never reaches the twin.

## Run it

Needs the twin up (`docker compose up -d`, which starts the adapter on `127.0.0.1:8765`) and
[uv](https://docs.astral.sh/uv/).

```bash
cd examples/agent-chat
export OPENAI_API_KEY=...                        # or, for Claude:
# export ANTHROPIC_API_KEY=... CHAT_MODEL=anthropic/claude-sonnet-5-5
export WWW_PORT=8080                             # the port Terria is on, as in the twin's .env
uv run chat.py                                   # then open http://localhost:7860
```

Settings: `CHAT_MODEL` (a bare name goes to OpenAI, default: the Agents SDK's default; `provider/model` goes
through LiteLLM), `TERRIA_URL` (default `http://localhost:$WWW_PORT`, or `:3001`), `EDDIE_MCP_URL` (default
`http://127.0.0.1:8765/mcp`).

Try: "What layers can you query?", "What is the sea ice forecast at lon 175, lat -75?",
"Map week 3 of the sea ice forecast, smoothed."

## How the map updates

Terria loads layers from init data in its URL (`#start=`). After a turn that mapped something, the map pane reloads
with every layer mapped so far turned on. "Open this map in its own tab" opens the same view full size.

## Tests

`uv run pytest` checks the Terria link and the tool-result parsing; no model, key or twin needed.
