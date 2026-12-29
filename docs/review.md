# Quality and security review

29 December 2026, before the first publication. This was one full read of the code by the AI assistant that wrote most of it, plus
automatic scanners. It was **not** an independent review.

## Fixed

| Problem | Risk | Fix |
| --- | --- | --- |
| The direct private address passed on every vLLM path. vLLM's key [protects only some of them](https://docs.vllm.ai/en/latest/usage/security/) | Another device on the private network could use the model without the key | Only `/v1` is passed on. The optional AWS load balancer and the guarded gateway already did this |
| The load balancer lost count when a client hung up mid-reply | A server could look full for ever, so conversations would move for no reason | The place is always freed. A test failed before the fix and passes now |
| The gateway checked each message alone, and did not check a requested reply format | An attack split across messages, or hidden in a JSON schema, could get through | All the caller's text is now also checked together |
| Guardrail packages were not fully pinned | A later install could bring in different or altered code | Every package has a fixed version and checksum |
| The notes held an AWS account number, a private host name and a support case number | Unneeded exposure in a public repository | Removed before the first commit |

## Scanners

| Tool | Looks for | Result |
| --- | --- | --- |
| Gitleaks | Passwords and keys | None. One false alarm: a public model version number |
| pip-audit | Known flaws in Python packages | One, in Pillow (CVE-2026-137940), with no fixed version listed. The gateway refuses images, so we do not expect it to be reachable |
| Bandit, Ruff | Unsafe Python and mistakes | No real problems. Bandit's 8 low-severity notes are all about starting other programs, which is done without a shell |
| Trivy | Unsafe Terraform | 10 notes, all accepted below |
| ShellCheck | Shell script mistakes | None |

## Accepted

- **Workers can reach any internet address on port 443.** They need it for AWS and for model downloads. Nothing can connect in.
- **Alerts, logs, the key and the state table use AWS's standard encryption** or, for the alert topic, none. The alerts contain no secrets.
- **No network flow logs, tracing or state table backups.** They add cost, and losing the table loses only the month's hour count.

## Known limits

- Personal data is hidden in each message on its own. If it is split across messages, or put in a JSON schema, our model still gets it.
- The gateway reads a whole request before checking its size. Only a caller with the key gets that far.
- Requests to the guard model alone do not count as activity, so the worker could stop during them.
- If a worker stops reporting activity, it keeps running and an alert is sent.
- The vLLM image is fixed by version, not by checksum.
