# GreyDevs_ByteCity_Mission_01

Night Watch is GreyDevs' HTTP service for Byte City Mission 01.

## Run locally

From the repository root, use Python 3.10 or newer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app
```

`GET /health` returns `{"status":"ok"}`. `POST /decide` applies the banking
events in sequence order, keeps a ledger per night, and replays the original
response when a request is retried. Session state lives in one server process.

The service compiles English rules on `SESSION_START` and `RULES_UPDATE`, then
evaluates them against the current event and the night's history. Run the suite
with `python -m unittest discover -s tests -v`. The Night 0 replay uses the
organizer's JSON from the sibling `problem_set` folder when present.

AI assistant used for development: OpenAI Codex.
