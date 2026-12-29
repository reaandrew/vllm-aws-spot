# Running Ministral 8B on AWS Spot: what we built and what we found

29 December 2026. All times are UTC.

## Summary

- We run our own copy of Ministral 3 8B on a rented GPU in Paris, reached through a private Tailscale address.
- It writes about 26 tokens a second for one request and 104 in total for four at once.
- It did well at sorting messages, extracting data, answering from a supplied document and small coding tasks.
- It is not safe for unattended redaction, and its writing needs checking for small invented details.
- Spot capacity is the main weakness. AWS took one worker back about nine minutes after it began serving.
- Automatic idle shutdown works. The worker stopped itself at 07:55 after 30 idle minutes, and its disk was deleted.

## What runs where

1. A Spot GPU machine (`g6.xlarge` or `g6.2xlarge`) in AWS Paris runs vLLM with the model.
2. A small controller in AWS starts it at 09:00 London time on weekdays, stops it after 30 idle minutes, and
   limits it to 113 worker-hours a month. The target is about $35 a month.
3. A secure tunnel runs as a service on the workstation and reconnects when the worker changes.
4. Tailscale gives your own devices an HTTPS address for the tunnel. Nothing is open to the internet.

| Item | Value |
| --- | --- |
| API address | `https://<machine>.<tailnet>.ts.net:8444/v1` (needs the API key) |
| Model name in requests | `ministral-8b` |
| Model | `mistralai/Ministral-3-8B-Instruct-2512`, revision `d2ff65a33fc5f72d77a65a2bc366feefd44ca320` |
| Terraform state | A private, versioned S3 bucket in London |

[README.md](README.md) explains how to operate it.

## What was done

| Time | Event |
| --- | --- |
| Before deploying | Confirmed the GPU Spot quota of 8 vCPUs was granted on 28 December. Built the Terraform, controller, idle observer, operator client and tests from the spec. |
| 04:43 | Deployed 42 resources and created the state bucket. |
| 04:44 | Started the first worker. |
| 04:47 | Found the idle observer crashing. Fixed it and replaced the worker. |
| 05:07 | First successful smoke test: health, key checks, chat and streaming. |
| 05:12–05:16 | Added the Tailscale address and tunnel service. Confirmed the alert emails and activated the `Project` cost tag. |
| 05:16 | AWS reclaimed the worker. |
| 05:28 | A replacement was serving. |
| 05:33 | Allowed `g6.2xlarge` for better odds of capacity. This update wrongly took down the working replacement. |
| 05:43 | Serving again. All smoke checks passed. |
| 05:49 | Ran the speed benchmark. |
| 05:52–05:54 | Tagged the scaling group and state bucket, and asked AWS to apply the cost tag back to 1 December. |
| 06:00 | Ran the use-case tests below. |
| 06:03 | AWS reclaimed the worker again. Guardrails were built while waiting for the next one. |
| 06:49 | First worker on the cheaper T4 GPU was serving. |
| 07:24 | First worker with a guard model beside the main one passed its tests. |
| 07:55 | The worker stopped itself after 30 idle minutes. |
| 08:11 | Started a worker to test the larger 4B guard model. |
| 08:23 | The 4B guard passed its test. The worker was stopped at once to save money. |
| 09:00 | First normal scheduled start. |
| 09:20 | The guarded address passed its full test with the 4B guard connected. |

### Problems found

| Problem | Cause | Outcome |
| --- | --- | --- |
| Idle observer crashed on start | The code relied on a region setting that boto3 does not read. The mocked test hid it. | Fixed, with a test |
| Tunnel hung after a worker disappeared | The AWS tunnel program does not exit by itself | Fixed. The client now checks health and drops dead tunnels. Tested offline, not yet in a live interruption. |
| A working worker was replaced | An update was applied without checking status first | Operator mistake. The README now warns about it. |
| Terraform tests read the live settings | Terraform loads `terraform.tfvars` automatically | Fixed. Tests now use the example file. |
| Launches failed | Little Spot capacity in Paris. Two workers shutting down also filled the quota. | A second worker size is allowed. The risk remains. |

## Decisions

| Date | Decision | Why | Change to the setup |
| --- | --- | --- | --- |
| 29 December | Allow `g4dn.xlarge` | Spot workers on `g6` were reclaimed three times in one morning. AWS scored `g4dn` 9 out of 10 for availability and `g6.xlarge` 1. | Added to `instance_types`. Proved live at 06:49. It is 12% slower than `g6` but about 40% cheaper. |
| 29 December | Keep the AI guard models, and use a bigger instance if they need a GPU | Small AI detectors caught far more attacks than pattern rules. Qwen3Guard was too slow without a GPU. | The worker is `g6.xlarge` or `g6.2xlarge` (24 GB GPU, $0.11 to $0.16 an hour). Qwen3Guard-Gen-4B shares its GPU through the new `guard_model` setting. The 0.6B version was tried first and raised false alarms. `g6.4xlarge` would be easier to get: availability 9 out of 10 instead of 1, about $0.20 an hour. It needs 16 vCPUs, so an increase of the Paris GPU Spot limit from 8 to 32 was requested (open). |

## Two servers and load balancing

**Status: built and tested with fake servers. Not live.** Two of the current workers need 16 vCPUs and the AWS limit is 8. An
increase to 32 has been requested and is open.

```text
your app ──> balancer :18000 ──┬─> tunnel :18010 ──> worker 1
                               └─> tunnel :18011 ──> worker 2
```

- **Context:** the servers do not store conversations. An app sends the whole conversation with every message, so either server
  can answer any turn and nothing is lost if one disappears.
- **Speed:** each server caches text it has already read. [The balancer](guardrails/balancer.py) recognises a conversation by its
  opening messages and keeps it on one server, so that cache is used. It moves a conversation only if its server fails or
  already has 4 requests running.
- **Failure:** a request that had not started is sent to the other server. A reply that was already arriving is cut off, and the
  app must ask again.
- **Not shared:** the caches themselves. LMCache can share them between servers, but it adds another service and copies large
  amounts of data between machines. It is worth trying only if many conversations reuse the same long documents.
- **Not the same thing:** this does not split one prompt or one larger model across two machines.
- **Cost:** two workers use the monthly allowance twice as fast. The limit on the month's spending plan does not change.

To switch it on after the limit is raised:

1. Set `workers = 2` in `infra/terraform.tfvars` and apply. The plan changes two settings and replaces no worker.
2. Run `stop`, wait until no worker is left, then run `wake`. A start sets the number of workers, and `wake` does nothing while
   one is already running.
3. Run one tunnel on port 18010 and one on 18011. Each picks a different worker.
4. Run `guardrails/.venv/bin/python guardrails/balancer.py 18000 18010 18011`. The guard model needs the same on its own ports.
5. Compare speed with one worker, and stop one worker during a test to prove the switch-over.

## Speed

| Requests at once | Tokens/s each | Tokens/s total | Wait for first token |
| ---: | ---: | ---: | ---: |
| 1 | 26.7 | 26.5 | 0.08 s |
| 2 | 26.4 | 52.3 | 0.09 s |
| 4 | 26.4 | 104.3 | 0.12 s |
| 8 | 26.3 | 103.9 | 7.76 s |

Four at once is the configured limit, so more requests wait. A cold start takes about 10 minutes.
[Full benchmark](benchmarks/README.md).

## Use cases

Seven jobs that suit a small private model, run on invented data. Temperature was 0. Every prompt and reply is in
[use-cases-2026-12-29-0600.json](benchmarks/use-cases-2026-12-29-0600.json).

| Use case | Result | Verdict |
| --- | --- | --- |
| Sorting support messages | 18 of 20 correct | Good |
| Extracting invoice data | 36 of 36 fields correct with a schema | Very good |
| Answering from a policy document | 7 of 10, then 10 of 10 with a better prompt | Good with the right prompt |
| Small coding tasks | 4 of 4 passed their tests | Good |
| Summarising meeting notes | All actions and owners right, some detail lost | Useful with a check |
| Rewriting and product copy | Fluent, but adds or shifts details | Draft only |
| Redacting personal data | Leaked in 2 of 5, then 1 of 5 with an example | Not safe unattended |

### Sorting support messages

Twenty messages took 1.1 seconds, so 1,000 would take about a minute and cost well under a cent while the worker is
already running. Both errors were arguable: a stolen two-factor phone went to "technical", not "account", and a
complaint about a rude driver went to "other", not "delivery".

### Extracting invoice data

The six invoices included a cancelled invoice number, a discount, a Spanish invoice and missing payment terms. Every
value was right. Without a schema, all six replies came wrapped in a code fence despite "return only the JSON", so a
program would have failed to read them. **Always send a JSON schema** (`response_format`), which fixed this completely.

### Answering from a document

With a short-answer prompt it never invented an answer to the three questions the policy did not cover. It did fail
three questions that needed a rule applied to someone's situation. It said "not in document" twice, and wrongly told
someone they could claim a desk a year after claiming a chair.

Asking it to quote the rule first, then apply it, corrected all three. **Ask for the quote and reasoning before the
answer.** The better prompt was tried on the same questions, so expect somewhat less than 10 of 10 on new ones.

### Small coding tasks

A duration parser, an interval merger, a word counter and an SQL report all passed on the first try, including awkward
inputs. The code ran in a container with no network. These are common exercises, so this says little about larger work.

### Writing

- **Meeting notes:** right owners and dates, and it flagged that nobody owned DNS. It left out the £4k budget and the
  parked logo.
- **Payment reminder:** clear and polite, but it added "please confirm receipt" after being told to add nothing.
- **Plain English:** readable, but it shifted the meaning. The original reduces what the tenant owes by the landlord's
  share of the blame. The rewrite suggests the tenant owes nothing if the landlord was at fault at all.
- **Product copy:** 37 words when asked for 40 to 60, and it added "stainless" and "durable", which it was not told.

### Redacting personal data

It missed a phone number, a first name and a full address. Adding one example fixed all but the first name. It also
blanked the word "will" in "the will" because a person was called Will. A missed name is a data leak, so use a dedicated
redaction tool, with this model as a second check at most.

## Recommendations

1. Use it for bulk sorting and data extraction. It is accurate, fast and cheap there, and prompts stay in our own AWS
   account.
2. Send a JSON schema whenever a program reads the reply.
3. For questions about rules, ask for the quote and reasoning first.
4. Keep a person in the loop for anything sent to customers, anything legal, and translation, which it got wrong in the
   speed benchmark.
5. Do not use it alone for redaction, or for anything that must always be available.

## Cost

By 06:01 it had used 1.57 worker-hours, about **$0.42** at the price ceiling. This is an estimate. Real billed figures can
take a day to appear. The README has the command to look them up by tag.

## Limits of these findings

- The tests are small: 4 to 20 items each, in one run, written by the same assistant that scored them.
- The writing was judged by reading, not measured.
- No other model was compared, so this does not show that Ministral is the best choice.

## Still open

- The tunnel needs a new MFA code after each AWS sign-in expires, at most every 8 hours. 
- If a worker stops reporting activity, nothing ends it automatically. It keeps billing and sends an alert email.

## Repeat the tests

With the tunnel open:

```bash
aws-vault exec personal -- python3 benchmarks/run.py --metadata metadata.json
aws-vault exec personal -- python3 benchmarks/use_cases.py --metadata metadata.json
```

`use_cases.py` also needs Docker, to run the model's code safely.
