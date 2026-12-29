"""Spreads requests over several model servers. Run: .venv/bin/python balancer.py LISTEN_PORT BACKEND_PORT...

Servers keep no conversations: each request carries its whole history, so any server can answer any turn. A server does keep a
cache of text it has already read, so a conversation stays on one server while that server is healthy and not overloaded.
"""
import asyncio
import contextlib
import hashlib
import json
import sys
from functools import partial

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

HEALTH_SECONDS = 5
MAX_BODY = 1_000_000  # Bytes. The model reads 8,192 tokens, so real requests are far smaller.
BUSY = 4  # Requests one server runs at once (max_num_seqs). More than this would queue.
PASS_ON = {"authorization", "content-type", "accept"}


class Forwarded(StreamingResponse):
    """Always frees the server's place, even if the client hangs up. A background task would be skipped then."""

    def __init__(self, *args, finish, **kwargs):
        super().__init__(*args, **kwargs)
        self.finish = finish

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.finish()


class Balancer:
    def __init__(self, ports):
        self.active = {f"http://127.0.0.1:{port}": 0 for port in ports}
        self.healthy = set()
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5))

    async def probe(self):
        async def one(server):
            try:
                good = (await self.http.get(server + "/health", timeout=4)).status_code == 200
            except httpx.HTTPError:
                good = False
            (self.healthy.add if good else self.healthy.discard)(server)
        await asyncio.gather(*map(one, self.active))

    async def watch(self):
        while True:
            await self.probe()
            await asyncio.sleep(HEALTH_SECONDS)

    def order(self, key):
        """Healthy servers, best first. Losing or adding a server moves only the conversations that must move."""
        ranked = sorted(self.healthy, key=lambda server: hashlib.sha256(f"{key}|{server}".encode()).digest())
        if ranked and self.active[ranked[0]] >= BUSY:
            ranked.sort(key=self.active.get)
        return ranked

    async def forward(self, request):
        headers = {k: v for k, v in request.headers.items() if k in PASS_ON}
        if "authorization" not in headers and request.url.path.startswith("/v1/"):
            return problem(401, "An API key is needed.")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return problem(413, "The request is too large.")
        for server in self.order(conversation(body, headers.get("authorization", ""))):
            self.active[server] += 1
            try:
                answer = await self.http.send(
                    self.http.build_request(request.method, server + request.url.path, content=body, headers=headers), stream=True)
            except httpx.HTTPError as error:
                self.active[server] -= 1
                self.healthy.discard(server)
                if isinstance(error, httpx.TimeoutException) and not isinstance(error, httpx.ConnectTimeout):
                    break  # It may still be working on this, so do not run it twice.
                continue  # No answer had started, so another server can take it.
            except BaseException:
                self.active[server] -= 1
                raise
            return Forwarded(answer.aiter_raw(), answer.status_code, finish=partial(self.finish, server, answer),
                             headers={"content-type": answer.headers.get("content-type", "application/json"),
                                      "x-served-by": server.rsplit(":", 1)[1]})
        return problem(503, "No model server is available.")

    async def finish(self, server, answer):
        self.active[server] -= 1
        await answer.aclose()

    async def health(self, _request):
        return JSONResponse({"healthy": len(self.healthy), "servers": len(self.active)}, 200 if self.healthy else 503)


def problem(status, message):
    return JSONResponse({"error": {"message": message, "code": status}}, status)


def conversation(body, auth):
    """The opening of a conversation is the same on every turn, so it identifies the conversation without a session ID."""
    opening = []
    with contextlib.suppress(ValueError, TypeError, AttributeError, KeyError):
        for message in json.loads(body)["messages"]:
            opening.append([message["role"], message["content"]])
            if message["role"] == "user":
                break
    return json.dumps([auth, opening])


def build(ports):
    balancer = Balancer(ports)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        watcher = asyncio.create_task(balancer.watch())
        yield
        watcher.cancel()

    app = Starlette(lifespan=lifespan, routes=[
        Route("/health", balancer.health),
        Route("/v1/models", balancer.forward),
        Route("/metrics", balancer.forward),
        Route("/v1/chat/completions", balancer.forward, methods=["POST"]),
    ])
    app.state.balancer = balancer
    return app


if __name__ == "__main__":
    listen, *backends = map(int, sys.argv[1:])
    sys.exit(uvicorn.run(build(backends), host="127.0.0.1", port=listen, access_log=False))
