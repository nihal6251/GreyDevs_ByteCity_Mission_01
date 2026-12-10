import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .ledger import Session
from .openapi import DECIDE_REQUEST_BODY
from .ordering import Night
from .schemas import EVENT_MODELS, SessionStart


app = FastAPI(title="Night Watch")
nights: dict[str, Night] = {}


def error_response(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide", openapi_extra={"requestBody": DECIDE_REQUEST_BODY})
async def decide(request: Request) -> JSONResponse:
    try:
        payload = json.loads(await request.body(), parse_constant=reject_json_constant)
    except ValueError:
        return error_response(400, "MALFORMED_JSON")
    if not isinstance(payload, dict):
        return error_response(400, "MALFORMED_JSON")

    event_type = payload.get("type")
    if event_type is None:
        return error_response(400, "MISSING_FIELD")
    if not isinstance(event_type, str):
        return error_response(400, "INVALID_FIELD")
    event_model = EVENT_MODELS.get(event_type)
    if event_model is None:
        return error_response(400, "UNKNOWN_TYPE")
    try:
        event = event_model.model_validate(payload)
    except ValidationError as exc:
        if any(error["type"] == "missing" or error["input"] is None for error in exc.errors()):
            return error_response(400, "MISSING_FIELD")
        return error_response(400, "INVALID_FIELD")

    night = nights.get(event.session_id)
    if night is None:
        if not isinstance(event, SessionStart):
            return error_response(400, "UNKNOWN_SESSION")
        night = Night(Session(event.config))
        nights[event.session_id] = night

    status, body = await night.submit(event)
    return JSONResponse(body, status_code=status)
