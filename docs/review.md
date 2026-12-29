# Quality and security review

29 December 2026, before the first publication. This was one full read of the code by the AI assistant that wrote most of it, plus
automatic scanners. It was **not** an independent review.

## Fixed

| Problem | Risk | Fix |
| --- | --- | --- |
| The direct private address passed on every vLLM path. vLLM's key [protects only some of them](https://docs.vllm.ai/en/latest/usage/security/) | Another device on the private network could use the model without the key | Confirmed live: `/invocations` answered without a key. Only `/v1` is passed on now. The optional AWS load balancer and the guarded gateway already did this |
| The load balancer lost count when a client hung up mid-reply | A server could look full for ever, so conversations would move for no reason | The place is always freed. A test failed before the fix and passes now |
| The gateway checked each message alone, and did not check a requested reply format | An attack split across messages, or hidden in a JSON schema, could get through | All the caller's text is now also checked together |
| Requests arriving together at start-up each loaded their own copy of a model | The gateway could run out of memory and stop | Each model loads once, with tests |
| A library used by Presidio downloaded a public list of web domains on first use | An unexpected outside connection, though it sent no message text | It uses its built-in copy. The first pipeline run caught this |
| Guardrail packages were not fully pinned | A later install could bring in different or altered code | Every package has a fixed version and checksum |
| The notes held an AWS account number, a private host name and a support case number | Unneeded exposure in a public repository | Removed before the first commit |

## Second review: separate AI reviewers

After publication, the Claude Security scanner read the repository with separate AI reviewers and a panel that challenged each finding.
It confirmed three low-severity issues. Its first planning step failed, so one reviewer read the whole project instead of several
sharing it.

| Problem | Fix |
| --- | --- |
| The load balancer read a request of any size before anyone checked the key | It refuses requests with no key, and stops reading at 1 MB |
| The tests could send the API key to another account's program waiting on the tunnel's port | On Linux, the key is sent only if this user owns the port |
| The README did not say to share only `/v1` over Tailscale | It does now. The local tunnel itself still passes on every path: see the known limits |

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

- The tests check who owns the tunnel's port once, just before they start. Another account that took the port during a test could still
  receive the key.
- Other programs on the same computer can use some vLLM paths through the tunnel without the key, and so keep the worker awake.
- Personal data is hidden in each message on its own. If it is split across messages, or put in a JSON schema, our model still gets it.
- The gateway reads a whole request before checking its size. Only a caller with the key gets that far.
- Requests to the guard model alone do not count as activity, so the worker could stop during them.
- If a worker stops reporting activity, it keeps running and an alert is sent.
- The vLLM image is fixed by version, not by checksum.
