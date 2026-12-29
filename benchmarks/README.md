# Benchmark, 29 December 2026

Ministral 3 8B on one Spot GPU, measured from this workstation through the SSM tunnel. Every prompt, full reply and raw
timing is in [2026-12-29-0549.json](2026-12-29-0549.json). To repeat it with a tunnel open:

```bash
aws-vault exec $AWS_PROFILE -- python3 benchmarks/run.py --metadata metadata.json
```

## Setup

| Item | Value |
| --- | --- |
| Worker | `g6.xlarge` Spot in `eu-west-3b`, NVIDIA L4 (23,034 MiB), driver 580.196.11 |
| Model | `mistralai/Ministral-3-8B-Instruct-2512` at `d2ff65a33fc5f72d77a65a2bc366feefd44ca320` |
| Server | vLLM v0.36.0, eager mode, 8,192-token context, 4 active sequences |
| Requests | Temperature 0, streamed, unique prompts so the prefix cache could not help |

## Simultaneous requests

Each reply was forced to exactly 200 tokens.

| At once | Requests | Failed | Tokens/s each | Tokens/s total | First token, median |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 0 | 26.7 | 26.5 | 0.08 s |
| 2 | 4 | 0 | 26.4 | 52.3 | 0.09 s |
| 4 | 8 | 0 | 26.4 | 104.3 | 0.12 s |
| 8 | 16 | 0 | 26.3 | 103.9 | 7.76 s |

Total speed scales cleanly up to 4 requests. Beyond that they queue, because `max_num_seqs` is 4.

## Prompt length

One request at a time, 32 tokens out.

| Prompt tokens | First token, median | Tokens/s |
| ---: | ---: | ---: |
| 435 | 0.19 s | 26.8 |
| 1,836 | 0.40 s | 25.0 |
| 7,016 | 1.64 s | 23.9 |

## Machine

| Reading | Peak |
| --- | ---: |
| GPU memory | 20,397 of 23,034 MiB (vLLM reserves this up front) |
| GPU use | 100% |
| Power and temperature | 73 W, 71 °C |
| Cold start | About 10 minutes from launch to serving |

## Answers

Judged by reading them. One question each, so this is a first impression and not a quality score.

| Test | Tokens | Result |
| --- | ---: | --- |
| Fact: why Canberra | 84 | Correct, three sentences as asked |
| Arithmetic: 21 pens | 159 | Correct, £14 |
| Logic: bloops | 105 | Correct |
| Code: longest palindrome | 400 | Working function. The explanation was cut off by the 400-token limit. |
| JSON only, no code fence | 32 | Right data, but it added the code fence it was told not to |
| One-sentence summary | 34 | Good |
| French translation | 23 | Wrong. "Correspondance" means a connection, and "the later one" became "the afternoon train". |
| Unknowable: 2031 World Cup | 115 | Correctly said it could not know |

## Cost per million output tokens

Worker, disk and IPv4 only, at full use. Idle and startup time make the real figure higher.

| Load | At $0.1265/h Spot | At the $0.25/h ceiling |
| --- | ---: | ---: |
| 1 request at a time | $1.51 | $2.80 |
| 4 at a time | $0.38 | $0.71 |

## Limits

Small samples from one short run on one worker. Times include the tunnel from this workstation. No comparison with
another model or with non-eager mode was made.

## Second run: the cheaper T4 GPU

The same test on `g4dn.xlarge` at 06:51 UTC, with the same model files. Raw data is in
[2026-12-29-0651.json](2026-12-29-0651.json).

| Measure | L4 (`g6.xlarge`) | T4 (`g4dn.xlarge`) |
| --- | ---: | ---: |
| Tokens/s, one request | 26.7 | 23.5 |
| Tokens/s in total, four requests | 104.3 | 91.3 |
| First token, 435-token prompt | 0.19 s | 0.41 s |
| First token, 1,836-token prompt | 0.40 s | 2.68 s |
| First token, 7,016-token prompt | 1.64 s | 23.47 s |
| Spot price an hour | about $0.12 | about $0.07 |
| Failed requests | 0 | 0 |

The T4 writes about 12% slower. It reads long prompts far slower: a 7,000-token prompt waits 23 seconds, 14 times as long. Use
it for short messages, and an L4 for long documents.
