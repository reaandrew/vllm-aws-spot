"""Host-local idle observer. Runs on each GPU worker under systemd (Python 3.9)."""
import json
import math
import os
import re
import time
import urllib.request
import uuid

POLL_SECONDS = 15
MAX_GAP_SECONDS = 45
VLLM = "http://127.0.0.1:8000"
IMDS = "http://169.254.169.254/latest"
GAUGES = ("vllm:num_requests_running", "vllm:num_requests_waiting")
COUNTERS = (
    "vllm:request_success_total",
    "vllm:prompt_tokens_total",
    "vllm:generation_tokens_total",
)
SAMPLE = re.compile(r"^([A-Za-z_:][\w:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+-?\d+)?$")
MODEL = re.compile(r'(?:^|,)\s*model_name="((?:[^"\\]|\\.)*)"')


def parse_metrics(text, model):
    """Sum each required metric for the model. Raise ValueError if any is absent or ambiguous."""
    totals = {}
    for line in text.splitlines():
        match = SAMPLE.match(line.strip())
        if not match or match.group(1) not in GAUGES + COUNTERS:
            continue
        label = MODEL.search(match.group(2) or "")
        if not label or label.group(1) != model:
            continue
        value = float(match.group(3))
        if not math.isfinite(value) or value < 0:
            raise ValueError("unusable value for " + match.group(1))
        totals[match.group(1)] = totals.get(match.group(1), 0.0) + value
    missing = [name for name in GAUGES + COUNTERS if name not in totals]
    if missing:
        raise ValueError("missing metrics: " + ", ".join(missing))
    return totals


class Observer:
    """Tracks uninterrupted idle time. Anything uncertain restarts the clock."""

    def __init__(self):
        self.last_sample = None
        self.counters = None
        self.idle_since = None
        self.ever_ready = False

    def sample(self, now, metrics):
        """Record one probe. metrics is None when the probe failed."""
        if self.last_sample is not None and now - self.last_sample > MAX_GAP_SECONDS:
            self.counters = self.idle_since = None
        self.last_sample = now
        if metrics is None:
            self.counters = self.idle_since = None
            return {"ready": False, "busy": False, "idle_seconds": 0}

        self.ever_ready = True
        counters = tuple(metrics[name] for name in COUNTERS)
        busy = any(metrics[name] > 0 for name in GAUGES)
        if busy:
            self.idle_since = None
        elif self.idle_since is None or counters != self.counters:
            self.idle_since = now
        self.counters = counters
        idle = 0 if self.idle_since is None else int(now - self.idle_since)
        return {"ready": True, "busy": busy, "idle_seconds": idle}


def fetch(url, headers=None, method="GET"):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        return response.read().decode()


def probe(model):
    try:
        fetch(VLLM + "/health")
        return parse_metrics(fetch(VLLM + "/metrics"), model)
    except (OSError, ValueError):
        return None


def instance_id():
    token = fetch(IMDS + "/api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "300"}, "PUT")
    return fetch(IMDS + "/meta-data/instance-id", {"X-aws-ec2-metadata-token": token})


def record(host, identity, sequence, state, ever_ready, wall):
    return {
        "pk": {"S": "worker#" + host},
        "identity": {"S": identity},
        "sequence": {"N": str(sequence)},
        "observed_at": {"N": str(int(wall))},
        "expires_at": {"N": str(int(wall) + 86400)},
        "ready": {"BOOL": state["ready"]},
        "busy": {"BOOL": state["busy"]},
        "ever_ready": {"BOOL": ever_ready},
        "idle_seconds": {"N": str(state["idle_seconds"])},
    }


def main():
    # Installed by the worker bootstrap, absent from the offline test environment.
    import boto3
    from botocore.config import Config

    table, model = os.environ["TABLE_NAME"], os.environ["MODEL_NAME"]
    client = boto3.client(
        "dynamodb",
        region_name=os.environ["AWS_REGION"],  # boto3 itself only reads AWS_DEFAULT_REGION
        config=Config(connect_timeout=3, read_timeout=3, retries={"total_max_attempts": 2}),
    )
    host, identity = instance_id(), uuid.uuid4().hex
    observer, sequence, previous = Observer(), 0, None
    while True:
        started = time.monotonic()
        state = observer.sample(started, probe(model))
        sequence += 1
        try:
            client.put_item(
                TableName=table,
                Item=record(host, identity, sequence, state, observer.ever_ready, time.time()),
            )
        except Exception as error:  # keep observing through any AWS outage
            print(json.dumps({"event": "publish_failed", "error": type(error).__name__}), flush=True)
        summary = (state["ready"], state["busy"])
        if summary != previous:
            print(json.dumps({"event": "transition", **state}), flush=True)
            previous = summary
        time.sleep(max(0.0, POLL_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
