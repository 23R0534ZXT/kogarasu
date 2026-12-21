"""Explicit feedback delivery, separate from cases, evidence and remote credentials."""

from __future__ import annotations

import asyncio
import json
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from fireblade.web import offline

DEFAULT_RECEIVER = "https://kogarasu-feedback-23r.tuftedmill16.chatgpt.site"
MAX_BYTES = 48 * 1024
MAX_RESPONSE = 4096
DELIVERY_TIMEOUT = 20.0
IDENTIFIER = re.compile(r"[0-9a-f]{32}\Z")


def _receiver():
    value = os.environ.get("FIREBLADE_FEEDBACK_URL", DEFAULT_RECEIVER).strip()
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or parsed.port == 0
            or any(character.isspace() or ord(character) < 32 for character in value)
        ):
            return None
        httpx.URL(value)
    except (ValueError, httpx.InvalidURL, UnicodeError):
        return None
    return value.rstrip("/")


async def _payload(request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415, "A JSON message is required.")
    length = request.headers.get("content-length")
    if length is not None and (not length.isdecimal() or int(length) > MAX_BYTES):
        raise HTTPException(413, "The message is too large.")
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(413, "The message is too large.")
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeError) as error:
        raise HTTPException(400, "The JSON message is invalid.") from error
    fields = {"submission_id", "kind", "message", "contact"}
    if not isinstance(value, dict) or set(value) != fields:
        raise HTTPException(400, "The message is invalid.")
    identifier, kind, message, contact = (
        value[key] for key in ("submission_id", "kind", "message", "contact")
    )
    valid = (
        isinstance(identifier, str)
        and IDENTIFIER.fullmatch(identifier)
        and kind in ("bug", "suggestion")
        and isinstance(message, str)
        and bool(message.strip())
        and len(message) <= 10000
        and isinstance(contact, str)
        and len(contact) <= 254
        and (not contact or re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact))
    )
    if not valid:
        raise HTTPException(400, "Check the feedback type, message and optional reply email.")
    try:
        message.encode("utf-8")
        contact.encode("utf-8")
    except UnicodeError as error:
        raise HTTPException(400, "The text contains an invalid Unicode character.") from error
    return {"submission_id": identifier, "kind": kind, "message": message, "contact": contact}


async def _response(client, method, url, *, content=None):
    async with client.stream(method, url, content=content) as response:
        if response.status_code == 429:
            delay = response.headers.get("retry-after", "60")
            delay = str(min(3600, max(1, int(delay)))) if delay.isdecimal() else "60"
            raise HTTPException(
                429,
                "Too many attempts. Please wait before trying again.",
                headers={"Retry-After": delay},
            )
        if response.status_code not in {200, 201}:
            raise HTTPException(503, "Delivery is not confirmed. Your text is kept.")
        chunks = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE:
                raise HTTPException(503, "The feedback service returned an invalid response.")
            chunks.append(chunk)
        try:
            value = json.loads(b"".join(chunks).decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise HTTPException(
                503, "The feedback service returned an invalid response."
            ) from error
        if not isinstance(value, dict):
            raise HTTPException(503, "The feedback service returned an invalid response.")
        return response.status_code, value


def feedback_router(version: str) -> APIRouter:
    router = APIRouter()

    @router.get("/api/feedback/status")
    def status():
        configured = _receiver() is not None
        disconnected = offline.enabled()
        return JSONResponse(
            {
                "available": configured and not disconnected,
                "offline": disconnected,
                "configured": configured,
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/feedback")
    async def send(request: Request):
        if offline.enabled():
            raise HTTPException(
                409,
                "Sending feedback requires an Internet connection. Copy your message to send it later.",
            )
        receiver = _receiver()
        if receiver is None:
            raise HTTPException(503, "The feedback service is not configured.")
        value = await _payload(request)
        try:
            async with (
                asyncio.timeout(DELIVERY_TIMEOUT),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(10, connect=5),
                    trust_env=True,
                    follow_redirects=False,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "Kogarasu-Feedback/" + version,
                    },
                ) as client,
            ):
                _, authorization = await _response(
                    client, "GET", receiver + "/api/feedback/challenge"
                )
                challenge = authorization.get("challenge")
                if not isinstance(challenge, str) or not IDENTIFIER.fullmatch(challenge):
                    raise HTTPException(503, "The feedback service returned an invalid response.")
                wire = json.dumps(
                    {**value, "version": version, "challenge": challenge},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(wire) > MAX_BYTES:
                    raise HTTPException(413, "The message is too large.")
                code, receipt = await _response(
                    client, "POST", receiver + "/api/feedback", content=wire
                )
        except (httpx.TimeoutException, TimeoutError) as error:
            raise HTTPException(
                504,
                "The delivery timed out. Receipt is not confirmed; your text is kept.",
            ) from error
        except httpx.HTTPError as error:
            raise HTTPException(
                503, "The service could not be reached. Your text is kept."
            ) from error
        identifier = receipt.get("id")
        if (
            receipt.get("received") is not True
            or not isinstance(identifier, str)
            or not IDENTIFIER.fullmatch(identifier)
        ):
            raise HTTPException(503, "The service did not confirm receiving your feedback.")
        return JSONResponse(
            {"id": identifier, "received": True},
            status_code=code,
            headers={"Cache-Control": "no-store"},
        )

    return router
