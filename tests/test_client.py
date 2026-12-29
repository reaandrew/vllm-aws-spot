import contextlib
import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import client  # noqa: E402

SECRET = "s3cret-value-never-printed"
META = {
    "region": "eu-west-3", "controller_name": "ctl", "served_model_name": "ministral-8b", "log_group_name": "/ecs/x",
    "api_secret_arn": "arn:secret", "target_group_arn": None,
}
SCHEDULE = {"enabled": True, "cron": "cron(0 9 ? * MON-FRI *)", "timezone": "Europe/London"}


def host(**changes):
    return {"lifecycle": "InService", "status": "ACTIVE", "agent": True, "telemetry": True,
            "tasks": [{"status": "RUNNING", "health": "HEALTHY"}], **changes}


def status(**changes):
    return {
        "phase": "serving", "paused": False, "budget_blocked": False, "desired": 1, "observed": 1,
        "hosts": {"i-1": host()}, "idle_seconds": 120, "idle_timeout_seconds": 1800,
        "last_action": {"at": 0, "action": "set capacity to 1", "reason": "manual start"},
        "last_failure": {"at": 0, "message": "old failure"}, "scaling_failures": ["no capacity"], "month": "2026-12",
        "worker_hours_used": 1.5, "worker_hours_remaining": 111.5, "estimated_worker_usd": 0.4, "schedule": SCHEDULE,
        **changes,
    }


def fake_aws(ping="Online"):
    def call(_meta, service, *args, **_kw):
        if service == "ssm":
            ids = args[2].split("Values=")[1].split(",")
            return {"InstanceInformationList": [{"InstanceId": i, "PingStatus": ping} for i in ids]}
        if service == "secretsmanager":
            return {"SecretString": SECRET}
        if service == "elbv2":
            return {"TargetHealthDescriptions": [{"TargetHealth": {"State": "healthy"}}]}
        raise AssertionError(service)
    return mock.Mock(side_effect=call)


def invoke(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(client, "load_metadata", return_value=META):
        code = client.main(list(argv))
    return code, out.getvalue() + err.getvalue()


class ScheduleTests(unittest.TestCase):
    def next(self, now, **changes):
        return client.next_start({**SCHEDULE, **changes}, datetime.fromisoformat(now).replace(tzinfo=timezone.utc))

    def test_next_start(self):
        self.assertEqual(self.next("2026-12-29T08:59:00"), "Tue 29 Dec 2026 09:00 GMT")
        self.assertEqual(self.next("2026-12-29T09:00:00"), "Wed 30 Dec 2026 09:00 GMT")
        self.assertEqual(self.next("2027-01-01T10:00:00"), "Mon 04 Jan 2027 09:00 GMT")
        self.assertEqual(self.next("2027-06-28T07:00:00"), "Mon 28 Jun 2027 09:00 BST")
        self.assertEqual(self.next("2026-12-29T00:00:00", enabled=False), "disabled")
        self.assertIn("see cron", self.next("2026-12-29T00:00:00", cron="cron(0 9 L * ? *)"))
        self.assertEqual(self.next("2026-12-29T10:00:00", cron="cron(30 7 1/10 JAN,MAR ? *)"), "Fri 01 Jan 2027 07:30 GMT")


class TunnelTests(unittest.TestCase):
    def tunnel(self, *statuses, wait="0", ping="Online", free=True, claim=True, extra=()):
        with mock.patch.object(client, "control", side_effect=statuses) as self.control, \
                mock.patch.object(client, "aws", fake_aws(ping)), \
                mock.patch.object(client, "port_free", return_value=free), \
                mock.patch.object(client.time, "sleep"), \
                mock.patch.object(client, "claim", return_value=claim), \
                mock.patch.object(client.os, "killpg") as self.kill, \
                mock.patch.object(client.subprocess, "Popen") as self.ssm:
            self.ssm.return_value.wait.side_effect = [0]
            return invoke("tunnel", "--wait", wait, *extra)

    def test_ready(self):
        code, _ = self.tunnel(status())
        self.assertEqual(code, 0)
        self.kill.assert_called_once()
        command = self.ssm.call_args.args[0]
        self.assertEqual(command[command.index("--target") + 1], "i-1")
        self.assertEqual(command[command.index("--document-name") + 1], "AWS-StartPortForwardingSession")
        self.assertEqual(json.loads(command[-1]), {"portNumber": ["8000"], "localPortNumber": ["18000"]})

    def test_worker_already_used_by_another_tunnel(self):
        code, _ = self.tunnel(status(), claim=False)
        self.assertEqual(code, 1)
        self.ssm.assert_not_called()

    def test_claim_is_exclusive_until_released(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder}):
            held = []
            with mock.patch.object(client, "CLAIMS", held):
                self.assertTrue(client.claim("i-1", 8000))
                self.assertFalse(client.claim("i-2", 8000))  # One tunnel, one worker.
            with mock.patch.object(client, "CLAIMS", []) as other:
                self.assertFalse(client.claim("i-1", 8000))
                self.assertTrue(client.claim("i-2", 8000))
                other.pop().close()
            held.pop().close()
            with mock.patch.object(client, "CLAIMS", []) as later:
                self.assertTrue(client.claim("i-1", 8000))
                later.pop().close()

    def test_guard_model_port(self):
        self.tunnel(status(), extra=("--port", "18002", "--remote-port", "8001"))
        self.assertEqual(json.loads(self.ssm.call_args.args[0][-1]), {"portNumber": ["8001"], "localPortNumber": ["18002"]})

    def test_off_paused_blocked_and_port_taken_exit_at_once(self):
        for state, text in (
            (status(desired=0, phase="sleeping"), "Run wake"),
            (status(desired=0, phase="budget-blocked", budget_blocked=True), "allowance"),
            (status(paused=True), "resume"),
        ):
            code, output = self.tunnel(state, wait="1800")
            self.assertEqual(code, 1)
            self.assertIn(text, output)
            self.ssm.assert_not_called()
        code, output = self.tunnel(free=False)
        self.assertIn("in use", output)
        self.control.assert_not_called()

    def test_unusable_hosts_hit_the_deadline(self):
        cold = host(tasks=[{"status": "RUNNING", "health": "UNKNOWN"}])
        for bad in (cold, host(status="DRAINING"), host(agent=False), host(lifecycle="Pending"), host(tasks=[])):
            code, output = self.tunnel(status(hosts={"i-1": bad}))
            self.assertEqual(code, 1)
            self.assertIn("No worker was ready", output)
        code, _ = self.tunnel(status(), ping="ConnectionLost")
        self.assertEqual(code, 1)

    def test_waits_and_finds_the_replacement(self):
        code, _ = self.tunnel(status(hosts={"i-1": host(status="DRAINING")}), status(hosts={"i-2": host()}), wait="600")
        self.assertEqual(code, 0)
        self.assertIn("i-2", self.ssm.call_args.args[0])

    def test_dead_worker_is_dropped_but_a_blip_is_not(self):
        waiting = client.subprocess.TimeoutExpired("aws", 15)
        down, up = client.ClientError("down"), (200, "")
        session = mock.Mock()
        session.wait.side_effect = [waiting] * 5 + [0]
        with mock.patch.object(client, "request", side_effect=[down, down, down, up, down]):
            self.assertEqual(client.hold(session, 1), 0)
        session.wait.side_effect = [waiting] * 4
        with mock.patch.object(client, "request", side_effect=[down, (503, ""), down, down]), \
                self.assertRaisesRegex(client.ClientError, "stopped responding"):
            client.hold(session, 1)

    def test_port_probe(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            self.assertFalse(client.port_free(taken.getsockname()[1]))


class ApiKeyTests(unittest.TestCase):
    def test_key_goes_only_to_this_users_listener(self):
        me = client.os.getuid()
        for owners, allowed in (({me}, True), (None, True), (set(), False), ({me + 1}, False), ({me, me + 1}, False)):
            with self.subTest(owners=owners), mock.patch.object(client, "listener_owners", return_value=owners), \
                    mock.patch.object(client, "aws", return_value={"SecretString": "k"}) as fetch:
                if allowed:
                    self.assertEqual(client.api_key({"api_secret_arn": "a"}, 18000), "k")
                else:
                    with self.assertRaises(client.ClientError):
                        client.api_key({"api_secret_arn": "a"}, 18000)
                    fetch.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_finds_a_real_listener(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            port = server.getsockname()[1]
            self.assertEqual(client.listener_owners(port), set())
            server.listen()
            self.assertEqual(client.listener_owners(port), {client.os.getuid()})


class SmokeTests(unittest.TestCase):
    """Runs the real HTTP path against a loopback server."""

    def smoke(self, **behaviour):
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, code, body="", headers=()):
                self.send_response(code)
                for key, value in headers:
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self):
                token = self.headers.get("Authorization")
                seen.append((self.path, token))
                if self.path == "/health":
                    return self.reply(200)
                if token != f"Bearer {SECRET}":
                    if token is None and behaviour.get("anonymous"):
                        return self.reply(200)
                    if token and behaviour.get("any_key"):
                        return self.reply(200)
                    return self.reply(401)
                if behaviour.get("redirect"):
                    return self.reply(302, headers=[("Location", "/stolen")])
                return self.reply(200, json.dumps({"data": [{"id": "ministral-8b"}]}))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if body["stream"]:
                    return self.reply(200, behaviour.get("stream", 'data: {"choices":[{"delta":{"content":"ready"}}]}\n\ndata: [DONE]\n\n'))
                return self.reply(200, behaviour.get("chat", '{"choices":[{"message":{"content":"ready"}}]}'))

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        try:
            with mock.patch.object(client, "aws", fake_aws()) as self.aws:
                code, output = invoke("smoke", "--port", str(server.server_port))
        finally:
            server.shutdown()
            server.server_close()
        self.assertNotIn(SECRET, output)
        return code, output

    def test_pass(self):
        code, output = self.smoke()
        self.assertEqual((code, output.count("ok  ")), (0, 6))

    def test_open_endpoint_aborts_before_the_secret_is_read(self):
        for flaw in ("anonymous", "any_key"):
            code, _ = self.smoke(**{flaw: True})
            self.assertEqual(code, 1)
            self.aws.assert_not_called()

    def test_redirect_is_not_followed(self):
        self.assertEqual(self.smoke(redirect=True)[0], 1)
        self.assertNotIn("/stolen", [path for path, _ in self.seen])

    def test_malformed_replies(self):
        for stream in ("", "data: [DONE]\n", 'data: {"choices":[{"delta":{"content":"x"}}]}\n', "data: {oops\ndata: [DONE]\n"):
            self.assertEqual(self.smoke(stream=stream)[0], 1, stream)
        for chat in ("{}", "oops", '{"choices":[{"message":{"content":" "}}]}'):
            self.assertEqual(self.smoke(chat=chat)[0], 1, chat)

    def test_no_tunnel(self):
        with mock.patch.object(client.http.client.HTTPConnection, "request", side_effect=ConnectionRefusedError):
            self.assertIn("Is the tunnel open?", invoke("smoke")[1])


class CommandTests(unittest.TestCase):
    def test_status(self):
        with mock.patch.object(client, "control", return_value=status()), mock.patch.object(client, "aws", fake_aws()), \
                mock.patch.dict(META, target_group_arn="arn:tg"):
            code, output = invoke("status")
        self.assertEqual(code, 0)
        for text in ("serving", "i-1", "2 of 30 minutes", "Not billed spend", "no capacity", "old failure", "healthy"):
            self.assertIn(text, output)

    def test_controls(self):
        for command in ("wake", "stop", "pause", "resume"):
            with mock.patch.object(client, "control", return_value={"result": "fine", "target": 1}) as control:
                self.assertEqual(invoke(command)[0], 0)
            control.assert_called_once_with(META, command)
        with mock.patch.object(client, "control", return_value={"result": "rejected", "reason": "paused"}):
            code, output = invoke("wake")
        self.assertEqual(code, 1)
        self.assertIn("paused", output)

    def test_logs(self):
        with mock.patch.object(client.subprocess, "run") as run:
            invoke("logs")
        self.assertIn("30m", run.call_args.args[0])

    def test_control_invokes_lambda(self):
        def fake(_meta, *args, **_kw):
            Path(args[-1]).write_text('{"result": "ok"}')
            return {}
        with mock.patch.object(client, "aws", side_effect=fake):
            self.assertEqual(client.control(META, "wake"), {"result": "ok"})
        with mock.patch.object(client, "aws", return_value={"FunctionError": "Unhandled"}), \
                self.assertRaises(client.ClientError):
            client.control(META, "wake")

    def test_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.json"
            path.write_text(json.dumps({"controller_name": {"value": "ctl"}, "region": "eu-west-3", "extra": 1}))
            self.assertEqual(client.load_metadata(path), {"controller_name": "ctl", "region": "eu-west-3"})
        with mock.patch.object(client, "run", return_value="{}"), self.assertRaises(client.ClientError):
            client.load_metadata()

    def test_run_errors(self):
        self.assertEqual(client.run([sys.executable, "-c", "print(1)"]).strip(), "1")
        for command in (["no-such-command-here"], [sys.executable, "-c", "raise SystemExit(3)"]):
            with self.assertRaises(client.ClientError):
                client.run(command)


if __name__ == "__main__":
    unittest.main()
