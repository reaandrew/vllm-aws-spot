"""Guarded, OpenAI-compatible front for the vLLM tunnel. Run: .venv/bin/python gateway.py

NeMo's own server is not used: it listens on every address, does not check the caller's key, lets a caller switch rails
off, and drops response_format.
"""
import json
import logging
import os
import sys
from pathlib import Path

# Both libraries report usage to their makers unless told not to. This must come before they are imported.
os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] = "1"
os.environ["OTEL_SDK_DISABLED"] = "true"

import httpx
import tldextract.tldextract
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from nemoguardrails import LLMRails, RailsConfig
from nemoguardrails.rails.llm.options import RailStatus, RailType

# Presidio checks email domains with this library, which downloads a domain list on first use. Use its built-in copy.
tldextract.tldextract.TLD_EXTRACTOR = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

UPSTREAM = "http://127.0.0.1:18000"
GUARD = "http://127.0.0.1:18002"
CONFIG = Path(__file__).parent / "config"
REFUSAL = "This request was blocked by the guardrails."
MAX_CHARS = 60_000  # About twice the model's 8,192-token context.
# Anything else is refused, because the rails would not see it (tools, images, several choices, log probabilities).
ALLOWED = {"model", "messages", "max_tokens", "max_completion_tokens", "temperature", "top_p", "stop", "seed",
           "presence_penalty", "frequency_penalty", "response_format", "stream", "stream_options"}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
http = httpx.AsyncClient(base_url=UPSTREAM, timeout=httpx.Timeout(600, connect=5))
log = logging.getLogger("gateway")
engines = {}


def build_rails(key):
    config = RailsConfig.from_path(str(CONFIG))
    config.models[0].parameters = {"base_url": UPSTREAM + "/v1", "api_key": key}
    rails = LLMRails(config)
    rails.register_action_param("guard_http", httpx.AsyncClient(
        base_url=GUARD, headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(60, connect=5)))
    return rails


async def upstream(method, path, auth, **kwargs):
    try:
        return await http.request(method, path, headers={"Authorization": auth}, **kwargs)
    except httpx.HTTPError as error:
        raise HTTPException(503, "The model is asleep, starting or unreachable.") from error


async def rails_for(auth):
    """vLLM decides whether a key is good. The key stays in memory, because the rails ask the model questions too."""
    if auth not in engines:
        answer = await upstream("GET", "/v1/models", auth)
        if answer.status_code != 200:
            raise HTTPException(answer.status_code, "The model did not accept this API key.")
        if auth not in engines:  # Another request may have built them meanwhile. Each set needs about 500 MB.
            engines.clear()
            engines[auth] = build_rails(auth.removeprefix("Bearer "))
    return engines[auth]


async def check(rails, messages, kind):
    """Return (text, rail name if blocked). Any failure blocks the request instead of letting it through."""
    try:
        result = await rails.check_async(messages, rail_types=[kind])
    except Exception as error:
        log.error("%s check failed: %s", kind.value, type(error).__name__)
        raise HTTPException(503, "A guardrail check failed, so the request was not completed.") from error
    if result.status == RailStatus.BLOCKED:
        return None, result.rail or "unknown"
    return result.content, None


def validate(body):
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
        raise HTTPException(400, "messages must be a non-empty list.")
    if extra := sorted(set(body) - ALLOWED):
        raise HTTPException(400, f"Not supported through the guardrails: {', '.join(extra)}.")
    for message in body["messages"]:
        if (not isinstance(message, dict) or set(message) != {"role", "content"} or not isinstance(message["content"], str)
                or message["role"] not in ("system", "user", "assistant")):
            raise HTTPException(400, "Each message needs a system, user or assistant role and text content only.")
    if not isinstance(body.get("response_format") or {}, dict):
        raise HTTPException(400, "response_format must be an object.")
    if sum(map(len, parts(body))) > MAX_CHARS:
        raise HTTPException(413, "The messages are too long.")


def parts(body):
    """Every piece of the caller's text. A schema counts, because it can dictate the words of the reply."""
    pieces = [message["content"] for message in body["messages"]]
    if (wanted := body.get("response_format")) and wanted not in ({"type": "text"}, {"type": "json_object"}):
        pieces.append(json.dumps(wanted, ensure_ascii=False))
    return pieces


def reply(source, text, blocked, masked, stream):
    choice = source.get("choices", [{}])[0]
    done = {
        "id": source.get("id", "chatcmpl-blocked"), "object": "chat.completion", "created": source.get("created", 0),
        "model": source.get("model"), "usage": source.get("usage"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "content_filter" if blocked else choice.get("finish_reason")}],
        "guardrails": {"blocked_by": blocked, "masked_input": masked[0], "masked_output": masked[1]},
    }
    if not stream:
        return JSONResponse(done)
    # Sent in one piece: a reply cannot be checked until it is complete.
    done["object"] = "chat.completion.chunk"
    done["choices"][0]["delta"] = done["choices"][0].pop("message")
    return StreamingResponse(iter([f"data: {json.dumps(done)}\n\n", "data: [DONE]\n\n"]), media_type="text/event-stream")


@app.post("/v1/chat/completions")
async def chat(request: Request):
    auth = request.headers.get("authorization", "")
    rails = await rails_for(auth)
    try:
        body = await request.json()
    except ValueError as error:
        raise HTTPException(400, "The body is not valid JSON.") from error
    validate(body)
    stream = bool(body.pop("stream", False))
    body.pop("stream_options", None)

    # Every message is checked, whatever its role: a caller chooses the roles.
    masked = [False, False]
    for message in body["messages"]:
        if not message["content"].strip():
            continue
        text, blocked = await check(rails, [{"role": "user", "content": message["content"]}], RailType.INPUT)
        if blocked:
            return reply({"model": body.get("model")}, REFUSAL, blocked, masked, stream)
        masked[0] |= text != message["content"]
        message["content"] = text
    if len(pieces := parts(body)) > 1:  # Together as well, or an attack could be split into harmless-looking pieces.
        _, blocked = await check(rails, [{"role": "user", "content": " ".join(pieces)}], RailType.INPUT)
        if blocked:
            return reply({"model": body.get("model")}, REFUSAL, blocked, masked, stream)

    answer = await upstream("POST", "/v1/chat/completions", auth, json=body)
    if answer.status_code != 200:
        return Response(answer.content, answer.status_code, media_type=answer.headers.get("content-type"))
    source = answer.json()
    original = source["choices"][0]["message"].get("content") or ""
    if not original.strip():
        return reply(source, original, None, masked, stream)
    # The user turn is needed by NeMo for context. Its text is not checked again.
    turns = [{"role": "user", "content": body["messages"][-1]["content"]}, {"role": "assistant", "content": original}]
    text, blocked = await check(rails, turns, RailType.OUTPUT)
    masked[1] = not blocked and text != original
    return reply(source, REFUSAL if blocked else text, blocked, masked, stream)


@app.get("/v1/models")
async def models(request: Request):
    answer = await upstream("GET", "/v1/models", request.headers.get("authorization", ""))
    return Response(answer.content, answer.status_code, media_type=answer.headers.get("content-type"))


@app.get("/health")
async def health():
    return Response(status_code=(await upstream("GET", "/health", "")).status_code)


if __name__ == "__main__":
    sys.exit(uvicorn.run(app, host="127.0.0.1", port=18001, access_log=False))
