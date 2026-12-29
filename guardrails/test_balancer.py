"""Offline tests with two fake model servers. Run: .venv/bin/python -m unittest test_balancer"""
import asyncio
import json
import threading
import time
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from starlette.requests import ClientDisconnect

import balancer


class FakeServer(BaseHTTPRequestHandler):
    delay = 0

    def log_message(self, *args):
        pass

    def reply(self, data):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(b"{}")

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(FakeServer.delay)
        self.reply(str(self.server.server_port).encode())


def turns(topic, count=1):
    messages = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": topic}]
    for i in range(count - 1):
        messages += [{"role": "assistant", "content": f"Answer {i}"}, {"role": "user", "content": f"Follow-up {i}"}]
    return messages


class BalancerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeServer.delay = 0
        self.servers = [ThreadingHTTPServer(("127.0.0.1", 0), FakeServer) for _ in range(2)]
        for server in self.servers:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.app = app = balancer.build([s.server_port for s in self.servers])
        self.balancer = app.state.balancer
        await self.balancer.probe()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://balancer",
                                        headers={"Authorization": "Bearer x"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.balancer.http.aclose()
        for server in self.servers:
            server.shutdown()
            server.server_close()

    async def ask(self, messages):
        return await self.client.post("/v1/chat/completions", json={"messages": messages})

    def stop(self, port):
        server = next(s for s in self.servers if str(s.server_port) == port)
        server.shutdown()
        server.server_close()

    async def test_a_conversation_stays_on_one_server(self):
        for topic in ("bread", "cakes", "pies", "buns"):
            used = {(await self.ask(turns(topic, n))).text for n in range(1, 6)}
            self.assertEqual(len(used), 1)

    async def test_conversations_use_both_servers(self):
        used = Counter([(await self.ask(turns(f"topic {i}"))).text for i in range(60)])
        self.assertEqual(len(used), 2)
        self.assertGreater(min(used.values()), 15)

    async def test_a_lost_server_moves_only_its_own_conversations(self):
        before = {t: (await self.ask(turns(t))).text for t in map(str, range(20))}
        lost = before["0"]
        self.stop(lost)
        for topic, server in before.items():
            answer = await self.ask(turns(topic, 2))
            self.assertEqual(answer.status_code, 200)
            self.assertNotEqual(answer.text, lost)
            if server != lost:
                self.assertEqual(answer.text, server)

    async def test_a_full_server_shares_its_load(self):
        FakeServer.delay = 0.3
        used = Counter(a.text for a in await asyncio.gather(*(self.ask(turns("same", 1)) for _ in range(8))))
        self.assertEqual(sorted(used.values()), [4, 4])
        self.assertEqual(set(self.balancer.active.values()), {0})

    async def test_a_client_that_hangs_up_frees_its_place(self):
        body = json.dumps({"messages": turns("x")}).encode()
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "method": "POST", "path": "/v1/chat/completions",
                 "raw_path": b"/v1/chat/completions", "query_string": b"", "headers": [(b"authorization", b"Bearer x")], "app": None}

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(_message):
            raise OSError("gone")

        with self.assertRaises(ClientDisconnect):
            await self.app(scope, receive, send)
        self.assertEqual(set(self.balancer.active.values()), {0})

    async def test_no_key_is_refused_before_reading(self):
        async def body():
            self.fail("the body was read")
            yield b""
        del self.client.headers["Authorization"]
        self.assertEqual((await self.client.post("/v1/chat/completions", content=body())).status_code, 401)

    async def test_endless_body_is_cut_off(self):
        sent = 0

        async def body():
            nonlocal sent
            while sent < 50:
                sent += 1
                yield b"x" * 100_000
        self.assertEqual((await self.client.post("/v1/chat/completions", content=body())).status_code, 413)
        self.assertLess(sent, 15)

    async def test_nothing_available(self):
        for server in list(self.servers):
            self.stop(str(server.server_port))
        self.assertEqual((await self.ask(turns("x"))).status_code, 503)
        self.assertEqual((await self.client.get("/health")).status_code, 503)

    async def test_odd_bodies_are_passed_on(self):
        for body in (b"", b"[]", b"not json", json.dumps({"messages": "x"}).encode()):
            self.assertEqual((await self.client.post("/v1/chat/completions", content=body)).status_code, 200)


if __name__ == "__main__":
    unittest.main()
