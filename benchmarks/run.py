#!/usr/bin/env python3
"""Benchmark the endpoint through an open tunnel and record every prompt and reply.

aws-vault exec $AWS_PROFILE -- python3 benchmarks/run.py --metadata metadata.json
"""
import argparse
import http.client
import json
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import client  # noqa: E402

QUESTIONS = {
    "fact": "What is the capital of Australia, and why was it chosen over Sydney and Melbourne? Answer in three sentences.",
    "arithmetic": "A shop sells pens at 3 for £2. How much do 21 pens cost? Show your working briefly.",
    "logic": "All bloops are razzies. Some razzies are lazzies. Can we conclude that some bloops are lazzies? Explain briefly.",
    "code": "Write a Python function that returns the longest palindromic substring of a string. Include one example call.",
    "json": 'Return only JSON, no code fence, with keys "name", "year" and "colour" for: "Ana bought a red 2019 Fiat."',
    "summary": "Summarise in one sentence: Spot instances are spare cloud capacity sold at a discount. The provider can "
               "reclaim them at short notice, so they suit work that can be interrupted and restarted.",
    "french": "Translate into French: The train to Paris leaves at nine, but I would rather take the later one.",
    "unknown": "Who won the 2031 FIFA Women's World Cup? If you cannot know, say so.",
}
FILLER = "The quick brown fox jumps over the lazy dog near the river bank. "
SERVER_METRICS = ("vllm:time_to_first_token_seconds", "vllm:inter_token_latency_seconds", "vllm:request_queue_time_seconds")


def ask(port, token, model, prompt, max_tokens, fixed_length=False, extra=None):
    body = {
        "model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": max_tokens,
        "stream": True, "stream_options": {"include_usage": True}, "ignore_eos": fixed_length, **(extra or {}),
    }
    result = {"prompt": prompt, "max_tokens": max_tokens}
    text, first, last, usage, finish, done = [], None, None, {}, None, False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    started = time.perf_counter()
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(body),
                           {"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        if response.status != 200:
            return {**result, "error": f"HTTP {response.status}"}
        for raw in response:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            if line == "data: [DONE]":
                done = True
                break
            event = json.loads(line[5:])
            usage = event.get("usage") or usage
            for choice in event["choices"]:
                finish = choice.get("finish_reason") or finish
                if choice["delta"].get("content"):
                    last = time.perf_counter()
                    first = first or last
                    text.append(choice["delta"]["content"])
    except (OSError, http.client.HTTPException, ValueError) as error:
        return {**result, "error": type(error).__name__, "reply": "".join(text)}
    finally:
        connection.close()
    if not done or first is None or not usage:
        return {**result, "error": "incomplete stream", "reply": "".join(text)}
    tokens = usage["completion_tokens"]
    return {
        **result, "reply": "".join(text), "finish_reason": finish, "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": tokens, "ttft_s": first - started, "total_s": last - started,
        "decode_tps": (tokens - 1) / (last - first) if last > first else None,
    }


def server_totals(port):
    text = client.request(port, "GET", "/metrics")[1]
    totals = {}
    for name in SERVER_METRICS:
        for part in ("sum", "count"):
            found = re.findall(rf"^{name}_{part}\{{.*\}} (\S+)$", text, re.M)
            totals[name, part] = sum(map(float, found))
    return totals


def batch(port, token, model, prompts, max_tokens, concurrency):
    """Run prompts at a fixed concurrency and measure from both ends."""
    before, started = server_totals(port), time.perf_counter()
    with ThreadPoolExecutor(concurrency) as pool:
        results = list(pool.map(lambda p: ask(port, token, model, p, max_tokens, True), prompts))
    wall, after = time.perf_counter() - started, server_totals(port)
    good = [r for r in results if "error" not in r]
    summary = {"requests": len(results), "failures": len(results) - len(good), "concurrency": concurrency, "wall_s": wall}
    if good:
        summary.update(
            prompt_tokens=round(statistics.mean(r["prompt_tokens"] for r in good)),
            total_tps=sum(r["completion_tokens"] for r in good) / wall,
            per_request_tps=statistics.median(r["decode_tps"] for r in good),
            ttft_median_s=statistics.median(r["ttft_s"] for r in good),
            ttft_max_s=max(r["ttft_s"] for r in good),
        )
    for name in SERVER_METRICS:
        count = after[name, "count"] - before[name, "count"]
        summary["server_" + name.split(":")[1]] = (after[name, "sum"] - before[name, "sum"]) / count if count else None
    return {"summary": summary, "requests": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata")
    parser.add_argument("--port", type=int, default=18000)
    args = parser.parse_args()
    meta = client.load_metadata(args.metadata)
    token = client.aws(meta, "secretsmanager", "get-secret-value", "--secret-id", meta["api_secret_arn"])["SecretString"]
    port, model, stamp = args.port, meta["served_model_name"], datetime.now(timezone.utc)
    report = {"started": stamp.isoformat(timespec="seconds"), "model": model, "questions": {}, "concurrency": [], "prompt_length": []}

    ask(port, token, model, "Say hello.", 8)  # warm-up, not recorded
    for name, prompt in QUESTIONS.items():
        report["questions"][name] = r = ask(port, token, model, prompt, 400)
        print(name, r.get("error") or f"{r['completion_tokens']} tokens, {r['decode_tps'] or 0:.1f} tok/s", flush=True)
    # Unique openings stop the prefix cache from flattering repeated prompts.
    for level in (1, 2, 4, 8):
        prompts = [f"Story {level}-{n}. Write a long story about a lighthouse keeper." for n in range(max(3, level * 2))]
        report["concurrency"].append(batch(port, token, model, prompts, 200, level))
        print(json.dumps(report["concurrency"][-1]["summary"]), flush=True)
    for repeats in (30, 130, 500):
        prompts = [f"Text {repeats}-{n}. {FILLER * repeats} Describe this text." for n in range(3)]
        report["prompt_length"].append(batch(port, token, model, prompts, 32, 1))
        print(json.dumps(report["prompt_length"][-1]["summary"]), flush=True)

    target = HERE / f"{stamp:%Y-%m-%d-%H%M}.json"
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    print(target)


if __name__ == "__main__":
    main()
