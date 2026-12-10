# GreyDevs_ByteCity_Mission_01

Night Watch is GreyDevs' HTTP service for Byte City Mission 01.

## Run locally

From the repository root, use Python 3.11 or newer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --workers 1
```

`GET /health` returns `{"status":"ok"}`. `POST /decide` applies the banking
events in sequence order, keeps a ledger per night, and replays the original
response when a request is retried. Run a single Uvicorn worker
and a single service replica so all requests in a night share the same in-memory state.
A process restart clears that state.

The server reads at most 1 MiB of JSON per request and gives the client up to
4 seconds to send the body. Rule compilation has a two-second work budget
per ruleset and an 8,192-character limit per enabled rule.

The service compiles English rules on `SESSION_START` and `RULES_UPDATE`, then
evaluates them against the current event and the night's history. Run the suite
with `python -m unittest discover -s tests -v`. The Night 0 replay uses the
organizer's JSON from the sibling `problem_set` folder when present.

AI assistant used for development: OpenAI Codex.
