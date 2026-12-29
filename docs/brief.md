# What we could do with local models using vLLM

## In short

- **A local model is one we run ourselves.** Here that is a rented GPU in our own AWS account. The same software also runs on a GPU in
  an office. Prompts and documents do not go to a model company.
- **vLLM is the server software.** It loads an open model and gives apps the same kind of address that OpenAI does, so most existing
  tools can use it by changing one URL.
- **Good first uses:** sorting messages, pulling data out of documents, and answering from a supplied document. All three worked well in
  our tests.
- **Poor first uses:** anything that must always be available, and anything customers see without a person checking it.
- **The case is control, not price.** At four requests at once we estimate about $0.38 for a million written tokens. That holds only
  while the machine is busy, because an idle GPU costs the same as a working one.

## Where a local model fits

| Choose a local model when | Choose a hosted model when |
| --- | --- |
| The data should stay in our own account | The task needs the strongest reasoning or writing |
| The same small job runs thousands of times | Use is rare or unpredictable |
| We need a fixed model version that never changes | It must be available at all times |
| We want to train it on our own examples | Nobody can look after a server |

## What our tests already support

| Idea | Evidence | Before real use |
| --- | --- | --- |
| **Sort incoming messages** by topic or urgency | 18 of 20 correct, 20 messages in 1.1 seconds | Try 200 real messages |
| **Read invoices into a system** | 36 of 36 fields correct with a fixed format | A person checks totals. On harder documents, 3 of 12 had a wrong but real value |
| **Answer from a policy or manual** | 10 of 10, after improving the prompt on the same questions | Test on new questions, and show the quoted rule |
| **Help with small scripts and SQL** | 4 of 4 passed | Review the code as usual |
| **Summarise meetings** | Owners and dates right, some details lost | A person reads it before sending |
| **A safety gateway for other AI tools** | 20 of 24 attacks blocked, and no false alarms in 72 normal messages | Test on new attacks |

The full results are in the chapters that follow. The tests are small, so treat them as a reason to try, not as proof.

## What vLLM could add next

vLLM supports all of these. We have **not** tried them.

| Idea | What it uses | First small test |
| --- | --- | --- |
| **Search our own documents by meaning**, then answer from them | [Embedding and scoring models](https://docs.vllm.ai/en/latest/models/supported_models/) | 50 documents and 20 questions with known answers |
| **Overnight bulk work**, such as tagging an archive | [Offline batches](https://docs.vllm.ai/en/latest/serving/offline_inference/), with no server to keep awake | 1,000 items, measuring cost and errors |
| **One model, several specialists**, each trained on one job | [LoRA adapters](https://docs.vllm.ai/en/latest/features/lora/), small add-ons chosen per request | One adapter for message sorting, compared with today's 18 of 20 |
| **Assistants that use our tools** | [Tool calling](https://docs.vllm.ai/en/latest/features/tool_calling/) | One read-only tool, such as an order lookup |
| **Read scans, photos and screenshots** | [Models that accept images](https://docs.vllm.ai/en/latest/models/supported_models/) | The same invoices as pictures |
| **Replies that always fit a form** | [Structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs/): a list of choices, a pattern or a schema | Already used for invoices. Add it to message sorting |
| **Larger models** | [Several GPUs together](https://docs.vllm.ai/en/latest/serving/parallelism_scaling/) | Only if the 8B model fails a job we care about |

## What it costs

| Item | Figure | Source |
| --- | --- | --- |
| GPU machine | $0.11 to $0.16 an hour for `g6`, about $0.07 for `g4dn.xlarge` | AWS Spot prices in Paris, 29 December 2026 |
| Monthly plan | $35, which allows 113 worker-hours | Set in the Terraform |
| A million written tokens | About $0.38 on `g6.xlarge`, about $0.27 on `g4dn.xlarge` | Our estimate: price divided by measured speed at four requests at once |

The per-token figure covers the machine, its disk and its network address. It leaves out start-up time, idle time and people's time.

## What to watch

- **Availability.** Spot machines are cheap because AWS can take them back. It did so several times in one morning, and a new start takes
  about 10 minutes. Ordinary machines avoid this at a higher price.
- **Errors that look right.** A small model can choose the wrong real number or add a small detail. Checks catch invented values, not
  wrong choices.
- **Personal data.** The model alone missed some. Use a dedicated tool such as Presidio, and still expect misses.
- **Security.** vLLM's API key [does not protect every address](https://docs.vllm.ai/en/latest/usage/security/). Always put something in
  front that passes on only what is needed.
- **Licences.** Open models have different terms. Check each one before business use.

## Suggested next steps

1. **Choose one real job.** Sorting messages or reading invoices has the strongest evidence.
2. **Collect 100 to 200 real examples** with the right answers, and agree what "good enough" means.
3. **Run the same examples through this model and one hosted model.** Without that comparison we cannot say which is better value.
4. **Then try document search.** It is useful in most organisations and uses the same server software.
