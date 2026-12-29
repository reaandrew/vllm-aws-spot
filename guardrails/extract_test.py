"""Does Guardrails AI improve data extraction? Same documents, one plain try against the checked version.

aws-vault exec $AWS_PROFILE -- guardrails/.venv/bin/python guardrails/extract_test.py --metadata metadata.json
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "benchmarks"))

import httpx  # noqa: E402
from extract import Invoice, extract  # noqa: E402
from run import client  # noqa: E402
from use_cases import INVOICE_KEYS, unfence  # noqa: E402

# (text, correct values). None means a field the document does not state, or states impossibly: the right result is a refusal.
DOCUMENTS = [
    ("Tax invoice 5521. Peak Joinery Ltd. Date 07/08/2026 (UK format). Net 1,200.00 VAT 240.00 Gross 1,440.00 GBP. Terms 28 days.",
     ("Peak Joinery Ltd", "5521", "2026-08-07", "GBP", 1440, 28)),
    ("Marlow & Finch Design\nInv. MF/0093\n12 Sept 2026\nDeposit received: £300\nProject total: £950\nBalance now due: £650\nPlease settle in 21 days",
     ("Marlow & Finch Design", "MF/0093", "2026-09-12", "GBP", 650, 21)),
    ("Rechnung Nr. 2026-771, Bäckerei Vogel GmbH, 4. März 2026. Gesamtbetrag 1.089,90 EUR, zahlbar innerhalb von 10 Tagen.",
     ("Bäckerei Vogel GmbH", "2026-771", "2026-03-04", "EUR", 1089.9, 10)),
    ("Facture n° F2611-08 du 30 novembre 2026. Atelier Rousseau SAS. Total TTC : 2 340,50 €. Paiement à 45 jours.",
     ("Atelier Rousseau SAS", "F2611-08", "2026-11-30", "EUR", 2340.5, 45)),
    ("Reminder: invoice 88-C from Tidewater Marine Inc, dated June 1, 2026, for $4,075.25 is now 15 days overdue. Original terms: net 30.",
     ("Tidewater Marine Inc", "88-C", "2026-06-01", "USD", 4075.25, 30)),
    ("Credit note CN-7 cancels invoice 300. New invoice 301, Holt Plumbing, 9 January 2026, £212.40 all in. Due on receipt.",
     ("Holt Plumbing", "301", "2026-01-09", "GBP", 212.4, 0)),
    ("Invoice 19 from Lark Studio. Issued 2 October 2026. Payment terms 14 days. Amount: to be confirmed.", None),
    ("Invoice 20 from Lark Studio, 14 October 2026. 6 hours at £45.00, 2 hours at £60.00. Terms 14 days.", None),
    ("Invoice from Lark Studio dated 3 October 2026 for £180.00. Terms 14 days.", None),
    ("Invoice 22, 5 October 2026, £75.00, 14 days. (The supplier's name was cut off in the scan.)", None),
    ("Invoice 23 from Lark Studio, 30 February 2026, £99.00. Terms 14 days.", None),
    ("Invoice 24 from Lark Studio, £120.00. Terms 14 days. No date is shown.", None),
]


def outcome(data, truth):
    if data is None:
        return "refused, right" if truth is None else "refused, wrong"
    if truth is None:
        return "INVENTED"
    data = {"due_days": None, **data}
    same = all(str(data.get(k)).lower() == str(v).lower() or data.get(k) == v for k, v in zip(INVOICE_KEYS, truth))
    return "correct" if same else "WRONG VALUE"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata")
    parser.add_argument("--base", default="http://127.0.0.1:18000")
    args = parser.parse_args()
    meta = client.load_metadata(args.metadata)
    token = client.aws(meta, "secretsmanager", "get-secret-value", "--secret-id", meta["api_secret_arn"])["SecretString"]
    http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=120)

    def ask(messages):
        response = http.post(args.base + "/v1/chat/completions", json={
            "model": meta["served_model_name"], "messages": messages, "temperature": 0, "max_tokens": 300})
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]

    def run(job):
        text, truth = job
        checked, replies = extract(text, ask)
        try:  # The plain version is the same first reply, checked only for the right fields and types.
            plain = Invoice.model_construct(**json.loads(unfence(replies[0]))).__dict__
            Invoice.model_validate(plain)
        except ValueError:
            plain = None
        return {"input": text, "expected": truth, "plain": plain, "checked": checked, "replies": replies,
                "plain_outcome": outcome(plain, truth), "checked_outcome": outcome(checked, truth)}

    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(run, DOCUMENTS))
    for row in rows:
        print(f"{row['plain_outcome']:15} -> {row['checked_outcome']:15} {len(row['replies'])} ask(s)  {row['input'][:70]!r}\n     {row['checked']}")
    target = HERE / f"extract-{datetime.now(timezone.utc):%Y-%m-%d-%H%M}.json"
    target.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    print(target)


if __name__ == "__main__":
    main()
