import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from .ledger import Session
from .openapi import DECIDE_REQUEST_BODY
from .ordering import Night
from .schemas import EVENT_MODELS, SessionStart


app = FastAPI(title="Night Watch")
nights: dict[str, Night] = {}
MAX_BODY_BYTES = 1024 * 1024
BODY_TIMEOUT_SECONDS = 4
MAX_INTEGER_DIGITS = 1000


def error_response(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def parse_json_integer(value: str) -> int:
    if len(value.lstrip("-")) > MAX_INTEGER_DIGITS:
        raise ValueError("JSON integer exceeds the supported size")
    return int(value)


class RequestTooLarge(ValueError):
    pass


async def read_body(request: Request) -> bytearray:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise RequestTooLarge
        body.extend(chunk)
    return body


def unique_json_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON member")
        key.encode("utf-8")
        if isinstance(value, str):
            value.encode("utf-8")
        result[key] = value
    return result


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide", openapi_extra={"requestBody": DECIDE_REQUEST_BODY})
async def decide(request: Request) -> JSONResponse:
    try:
        async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
            data = await read_body(request)
        payload = json.loads(
            data.decode("utf-8"),
            parse_constant=reject_json_constant,
            parse_int=parse_json_integer,
            object_pairs_hook=unique_json_members,
        )
    except RequestTooLarge:
        return error_response(400, "INVALID_FIELD")
    except (ValueError, RecursionError, TimeoutError, ClientDisconnect):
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
