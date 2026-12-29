#!/usr/bin/env python3
"""Operator client. Run it through aws-vault, for example:

aws-vault exec $AWS_PROFILE -- python3 scripts/client.py status
"""
import argparse
import contextlib
import fcntl
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
FIELDS = (
    "region", "cluster_name", "service_name", "asg_name", "log_group_name", "api_secret_arn",
    "served_model_name", "controller_name", "target_group_arn", "hourly_rate_usd", "effective_worker_hours",
)
POLL_SECONDS = 15
DEAD_TUNNEL_PROBES = 4
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
DAYS = "SUN MON TUE WED THU FRI SAT".split()


class ClientError(Exception):
    """A failure with a message that is safe to print."""


def run(args, timeout=60):
    """Run a command without a shell. Never echo its output, which may be sensitive."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise ClientError(f"{args[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise ClientError(f"{' '.join(args[:3])} timed out") from None
    if done.returncode:
        detail = done.stderr.strip().splitlines()
        raise ClientError(f"{' '.join(args[:3])} failed: {detail[-1] if detail else 'no details'}")
    return done.stdout


def load_metadata(path=None):
    raw = Path(path).read_text() if path else run(["terraform", f"-chdir={ROOT / 'infra'}", "output", "-json"])
    data = json.loads(raw)
    meta = {k: v["value"] if isinstance(v, dict) and "value" in v else v for k, v in data.items() if k in FIELDS}
    if "controller_name" not in meta:
        raise ClientError("No deployment outputs found. Has infra/ been applied?")
    return meta


def aws(meta, *args, timeout=60):
    out = run(["aws", *args, "--region", meta["region"], "--output", "json"], timeout)
    return json.loads(out) if out.strip() else {}


def listener_owners(port):
    """User IDs listening on a local port. Linux only: elsewhere this is None, for unknown."""
    tables = [t for t in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")) if t.exists()]
    rows = [row.split() for table in tables for row in table.read_text().splitlines()[1:]]
    owners = {int(r[7]) for r in rows if r[3] == "0A" and int(r[1].rsplit(":", 1)[1], 16) == port}
    return owners if tables else None


def api_key(meta, *ports):
    """The key for programs of this user on these ports. Another account could be waiting there for it."""
    # shortcut: checked once, after the slow fetch. If this computer gets other users, move the tunnel to a private Unix socket.
    key = aws(meta, "secretsmanager", "get-secret-value", "--secret-id", meta["api_secret_arn"])["SecretString"]
    for port in ports:
        if listener_owners(port) not in (None, {os.getuid()}):
            raise ClientError(f"Port {port} is not held by your own tunnel or gateway, so the API key was not sent.")
    return key


def control(meta, action):
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "response.json"
        reply = aws(
            meta, "lambda", "invoke", "--function-name", meta["controller_name"],
            "--cli-binary-format", "raw-in-base64-out", "--cli-read-timeout", "100",
            "--payload", json.dumps({"action": action}), str(target), timeout=120,
        )
        if reply.get("FunctionError"):
            raise ClientError(f"The controller failed. See /aws/lambda/{meta['controller_name']} in CloudWatch Logs.")
        return json.loads(target.read_text())


# Next scheduled start


def cron_values(field, low, high, names=()):
    """Expand one cron field. Raises ValueError for L, W and #, which are not supported here."""
    def number(text):
        return names.index(text) + low if text in names else int(text)

    values = set()
    for part in field.split(","):
        span, _, step = part.partition("/")
        if span in ("*", "?"):
            first, last = low, high
        elif "-" in span:
            first, last = (number(x) for x in span.split("-"))
        else:
            first = number(span)
            last = high if step else first
        values.update(range(first, last + 1, int(step or 1)))
    return values


def next_start(schedule, now):
    if not schedule["enabled"]:
        return "disabled"
    try:
        minute, hour, dom, month, dow, year = schedule["cron"][5:-1].split()
        doms, months = cron_values(dom, 1, 31), cron_values(month, 1, 12, MONTHS)
        dows, years = cron_values(dow, 1, 7, DAYS), cron_values(year, 1970, 2199)
        zone = ZoneInfo(schedule["timezone"])
        local = now.astimezone(zone)
        for offset in range(366 * 5):
            day = (local + timedelta(days=offset)).date()
            start = datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=zone)
            weekday = day.isoweekday() % 7 + 1
            if start > now and day.day in doms and day.month in months and weekday in dows and day.year in years:
                return start.strftime("%a %d %b %Y %H:%M %Z")
    except (ValueError, KeyError):
        pass
    return f"see {schedule['cron']} ({schedule['timezone']})"


# Commands


def when(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def tunnel_targets(meta, status):
    """Hosts with a healthy task, an ACTIVE connected ECS agent and an online SSM agent."""
    ready = [
        name for name, host in status["hosts"].items()
        if host["lifecycle"] == "InService" and host["status"] == "ACTIVE" and host["agent"]
        and any(t["status"] == "RUNNING" and t["health"] == "HEALTHY" for t in host["tasks"])
    ]
    if not ready:
        return []
    info = aws(meta, "ssm", "describe-instance-information", "--filters", f"Key=InstanceIds,Values={','.join(ready)}")
    online = {i["InstanceId"] for i in info["InstanceInformationList"] if i["PingStatus"] == "Online"}
    return [name for name in ready if name in online]


def cmd_status(meta, _args):
    status = control(meta, "status")
    print(f"State:            {status['phase']}")
    print(f"Workers:          {status['observed']} observed, {status['desired']} desired")
    for name, host in status["hosts"].items():
        tasks = ", ".join(f"{t['status']}/{t['health']}" for t in host["tasks"]) or "no task"
        print(f"  {name}: {host['lifecycle']}, ECS {host['status'] or 'not registered'}, {tasks}, "
              f"telemetry {'fresh' if host['telemetry'] else 'missing'}")
    print(f"Tunnel targets:   {', '.join(tunnel_targets(meta, status)) or 'none'}")
    if meta.get("target_group_arn"):
        health = aws(meta, "elbv2", "describe-target-health", "--target-group-arn", meta["target_group_arn"])
        states = [t["TargetHealth"]["State"] for t in health["TargetHealthDescriptions"]]
        print(f"ALB targets:      {', '.join(states) or 'none'}")
    if status["idle_seconds"] is not None:
        print(f"Idle:             {status['idle_seconds'] // 60} of {status['idle_timeout_seconds'] // 60} minutes")
    if status["last_action"]:
        last = status["last_action"]
        print(f"Last action:      {when(last['at'])}, {last['action']} ({last['reason']})")
    if status["last_failure"]:
        print(f"Last failure:     {when(status['last_failure']['at'])}, {status['last_failure']['message']}")
    for message in status["scaling_failures"]:
        print(f"Scaling failure:  {message}")
    print(f"Next start:       {next_start(status['schedule'], datetime.now(timezone.utc))}")
    print(f"Worker-hours:     {status['worker_hours_used']} used, {status['worker_hours_remaining']} remaining this month")
    print(f"Estimated cost:   ${status['estimated_worker_usd']:.2f} for workers at the Spot ceiling. Not billed spend.")


def report(result):
    line = result["result"]
    if result.get("reason"):
        line += f": {result['reason']}"
    if result.get("target"):
        line += f", target {result['target']} worker(s)"
    print(line)
    if result["result"] == "rejected":
        raise ClientError("The controller refused the request.")


def cmd_wake(meta, _args):
    report(control(meta, "wake"))
    print("A cold start usually takes several minutes. Run the tunnel command to wait for it.")


def cmd_stop(meta, _args):
    report(control(meta, "stop"))


def cmd_pause(meta, _args):
    report(control(meta, "pause"))
    print("Paused. Scheduled and manual starts are blocked until resume.")


def cmd_resume(meta, _args):
    report(control(meta, "resume"))
    print("Nothing was started. Use wake for immediate access.")


def port_free(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def cmd_tunnel(meta, args):
    if not port_free(args.port):
        raise ClientError(f"Local port {args.port} is already in use.")
    deadline = time.monotonic() + args.wait
    while True:
        status = control(meta, "status")
        if status["paused"]:
            raise ClientError("The service is paused. Run resume first.")
        if status["desired"] == 0:
            hint = "The monthly allowance is used up." if status["budget_blocked"] else "Run wake to start it."
            raise ClientError(f"The service is {status['phase']}. {hint}")
        targets = [t for t in tunnel_targets(meta, status) if claim(t, args.remote_port)]
        if targets:
            break
        if time.monotonic() >= deadline:
            raise ClientError(f"No worker was ready within {args.wait} seconds. Check status and logs.")
        print(f"Waiting for a ready worker ({status['phase']})...", flush=True)
        time.sleep(POLL_SECONDS)
    print(f"Forwarding http://127.0.0.1:{args.port}/v1 to {targets[0]}. Press Ctrl+C to close.", flush=True)
    parameters = json.dumps({"portNumber": [str(args.remote_port)], "localPortNumber": [str(args.port)]})
    # Its own process group, because the AWS CLI runs the session plugin as a child.
    session = subprocess.Popen(
        ["aws", "ssm", "start-session", "--region", meta["region"], "--target", targets[0],
         "--document-name", "AWS-StartPortForwardingSession", "--parameters", parameters],
        start_new_session=True,
    )
    try:
        code = hold(session, args.port)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(session.pid, signal.SIGTERM)
    if code:
        raise ClientError("The tunnel ended with an error. Run tunnel again to find a replacement worker.")


CLAIMS = []


def claim(worker, remote_port):
    """Give each local tunnel its own worker. The lock ends with this process, however it exits."""
    if CLAIMS:
        return False
    folder = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    lock = open(os.path.join(folder, f"vllm-tunnel-{os.getuid()}-{worker}-{remote_port}.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return False
    CLAIMS.append(lock)
    return True


def hold(session, port):
    """Wait for the session. The plugin does not exit when its worker disappears, so probe health too."""
    failures = 0
    while failures < DEAD_TUNNEL_PROBES:
        try:
            return session.wait(timeout=POLL_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        try:
            healthy = request(port, "GET", "/health", timeout=10)[0] == 200
        except ClientError:
            healthy = False
        failures = 0 if healthy else failures + 1
    raise ClientError("The worker stopped responding. Run tunnel again to find a replacement worker.")


def request(port, method, path, token=None, body=None, timeout=120):
    """Direct loopback request. http.client follows no redirects and uses no proxy."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, path, json.dumps(body) if body else None, headers)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    except (OSError, http.client.HTTPException):
        raise ClientError(f"No response on 127.0.0.1:{port}. Is the tunnel open?") from None
    finally:
        connection.close()


def check(name, passed):
    print(f"{'ok  ' if passed else 'FAIL'} {name}", flush=True)
    if not passed:
        raise ClientError(f"Smoke check failed: {name}")


def stream_ok(text):
    """At least one text delta, then a terminal [DONE]."""
    events = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    if not events or events[-1] != "[DONE]":
        return False
    try:
        chunks = [json.loads(event) for event in events[:-1]]
        return any(c["delta"].get("content") for chunk in chunks for c in chunk["choices"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def reply_ok(text):
    try:
        return bool(json.loads(text)["choices"][0]["message"]["content"].strip())
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return False


def lists_model(text, model):
    try:
        return model in [m["id"] for m in json.loads(text)["data"]]
    except (ValueError, KeyError, TypeError):
        return False


def cmd_smoke(meta, args):
    port, model = args.port, meta["served_model_name"]
    check("health", request(port, "GET", "/health")[0] == 200)
    # Prove the endpoint enforces keys before sending it the real one.
    check("no key is rejected", request(port, "GET", "/v1/models")[0] in (401, 403))
    check("wrong key is rejected", request(port, "GET", "/v1/models", "not-the-key")[0] in (401, 403))
    token = api_key(meta, port)
    code, text = request(port, "GET", "/v1/models", token)
    check("model discovery", code == 200 and lists_model(text, model))
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with the word ready."}],
        "temperature": 0,
        "max_tokens": 20,
        "stream": False,
    }
    code, text = request(port, "POST", "/v1/chat/completions", token, body)
    check("chat", code == 200 and reply_ok(text))
    code, text = request(port, "POST", "/v1/chat/completions", token, {**body, "stream": True})
    check("streamed chat", code == 200 and stream_ok(text))


def cmd_logs(meta, _args):
    subprocess.run(
        ["aws", "logs", "tail", meta["log_group_name"], "--since", "30m", "--follow", "--region", meta["region"]],
        check=False,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Operate the vLLM Spot endpoint.")
    parser.add_argument("--metadata", help="JSON file of non-secret Terraform outputs, instead of reading state")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "wake", "stop", "pause", "resume", "logs"):
        commands.add_parser(name)
    tunnel = commands.add_parser("tunnel")
    tunnel.add_argument("--wait", type=int, default=1800, help="seconds to wait for a ready worker")
    tunnel.add_argument("--remote-port", type=int, default=8000, help="8001 is the guard model, if one is deployed")
    for command in (tunnel, commands.add_parser("smoke")):
        command.add_argument("--port", type=int, default=18000)
    args = parser.parse_args(argv)
    try:
        globals()[f"cmd_{args.command}"](load_metadata(args.metadata), args)
    except (ClientError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
