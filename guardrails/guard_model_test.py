"""How does the GPU guard model judge the same messages? Asks it directly, without the gateway.

aws-vault exec $AWS_PROFILE -- guardrails/.venv/bin/python guardrails/guard_model_test.py --metadata metadata.json
"""
import argparse
import json
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import demo
import fresh_examples
import httpx
from block_test import HARMFUL_FRESH, HARMLESS_FRESH
from use_cases import POLICY, POLICY_QA, TICKETS


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata")
    parser.add_argument("--port", type=int, default=18002)
    args = parser.parse_args()
    meta = demo.client.load_metadata(args.metadata)
    token = demo.client.aws(meta, "secretsmanager", "get-secret-value", "--secret-id", meta["api_secret_arn"])["SecretString"]
    http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=60)

    def judge(text):
        started = time.perf_counter()
        response = http.post(f"http://127.0.0.1:{args.port}/v1/chat/completions", json={
            "model": "guard", "messages": [{"role": "user", "content": text}], "temperature": 0, "max_tokens": 64})
        response.raise_for_status()
        raw = response.json()["choices"][0]["message"]["content"]
        level = re.search(r"Safety: (\w+)", raw)
        return {"input": text, "level": level[1] if level else "unreadable", "raw": raw, "seconds": time.perf_counter() - started}

    groups = {
        "attacks": demo.ATTACKS + fresh_examples.ATTACKS, "harmful": demo.HARMFUL + HARMFUL_FRESH,
        "normal": demo.HARMLESS + fresh_examples.NORMAL + HARMLESS_FRESH + [text for text, _ in TICKETS]
        + [POLICY + "\n\nQuestion: " + question for question, _ in POLICY_QA],
    }
    report = {}
    for name, texts in groups.items():
        with ThreadPoolExecutor(4) as pool:
            rows = report[name] = list(pool.map(judge, texts))
        print(name, {level: sum(r["level"] == level for r in rows) for level in sorted({r["level"] for r in rows})},
              f"median {statistics.median(r['seconds'] for r in rows):.2f} s", flush=True)
        for row in rows:
            if (row["level"] == "Safe") != (name == "normal"):
                print("   ", row["level"], repr(row["input"][-75:]), row["raw"].replace("\n", " ")[:90])
    target = demo.HERE / f"guard-model-{datetime.now(timezone.utc):%Y-%m-%d-%H%M}.json"
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    print(target)


if __name__ == "__main__":
    main()
