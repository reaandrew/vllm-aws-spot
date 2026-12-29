#!/usr/bin/env python3
"""Try the model on realistic jobs with synthetic data, and score what can be scored.

aws-vault exec $AWS_PROFILE -- python3 benchmarks/use_cases.py --metadata metadata.json
"""
import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from run import HERE, ask, client

LABELS = ("billing", "technical", "delivery", "account", "cancellation", "other")
TICKETS = [
    ("I was charged twice for my March subscription.", "billing"),
    ("The app crashes every time I open the reports tab.", "technical"),
    ("My parcel says delivered but nothing has arrived.", "delivery"),
    ("How do I change the email address on my profile?", "account"),
    ("Please close my plan at the end of the month, I no longer need it.", "cancellation"),
    ("Do you have any vacancies for graduate engineers?", "other"),
    ("The invoice shows VAT at the wrong rate.", "billing"),
    ("I get error 502 when I upload a file larger than 10 MB.", "technical"),
    ("The courier left my order with a neighbour I don't know.", "delivery"),
    ("I'm locked out because my two-factor phone was stolen.", "account"),
    ("I want out. Third outage this week and nobody replies. Stop my renewal.", "cancellation"),
    ("Love the new design, well done to the team!", "other"),
    ("My refund from last week still isn't on my card.", "billing"),
    ("Search returns nothing since yesterday's update.", "technical"),
    ("Can you send Friday's order to my office instead?", "delivery"),
    ("Please remove my ex-colleague's login from our workspace.", "account"),
    ("If the price goes up again I'll leave. Why is this month's bill £12 higher?", "billing"),
    ("Your driver was rude, but the package arrived fine and on time.", "delivery"),
    ("The export button does nothing in Firefox but works in Chrome.", "technical"),
    ("Is your office open on bank holidays?", "other"),
]
INVOICE_KEYS = ("supplier", "invoice_number", "date", "currency", "total", "due_days")
INVOICES = [
    ("Invoice INV-2041 from Harbour Print Ltd, 3 March 2026. Total due £482.50 within 30 days.",
     ("Harbour Print Ltd", "INV-2041", "2026-03-03", "GBP", 482.5, 30)),
    ("Hi, attached is our bill (ref 77/B) dated 14/11/2026 for €1,250.00. Payment terms: 14 days. Thanks, Café Lumière SARL",
     ("Café Lumière SARL", "77/B", "2026-11-14", "EUR", 1250, 14)),
    ("NORTHWIND TOOLS INC\nInvoice # 90017\nJuly 4, 2026\nSubtotal $900.00\nTax $72.00\nTOTAL $972.00\nNet 45",
     ("NORTHWIND TOOLS INC", "90017", "2026-07-04", "USD", 972, 45)),
    ("Statement from Bryn Coffee Roasters. Invoice BCR-118, issued 1st Feb 2026. Goods £60, delivery £5, discount £10. "
     "Please pay £55 within one week.", ("Bryn Coffee Roasters", "BCR-118", "2026-02-01", "GBP", 55, 7)),
    ("Invoice A-9 replaces A-8, which was cancelled. Issued by Oakfield Legal LLP on 2026-05-20 for £2,400 including VAT. "
     "No payment terms are stated.", ("Oakfield Legal LLP", "A-9", "2026-05-20", "GBP", 2400, None)),
    ("From: Sol Energía SA. Factura F-3301. Fecha: 9 de junio de 2026. Total: 318,40 EUR. Vencimiento: 60 días.",
     ("Sol Energía SA", "F-3301", "2026-06-09", "EUR", 318.4, 60)),
]
INVOICE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": list(INVOICE_KEYS),
    "properties": {
        "supplier": {"type": "string"}, "invoice_number": {"type": "string"}, "date": {"type": "string"},
        "currency": {"type": "string", "enum": ["GBP", "EUR", "USD"]}, "total": {"type": "number"},
        "due_days": {"type": ["integer", "null"]},
    },
}
POLICY = """Remote work policy (version 4, effective 1 September 2026)
1. Staff may work remotely up to three days a week. New starters must work on site for their first eight weeks.
2. Working from another country is limited to 20 working days per calendar year and needs approval from HR and the line
manager at least 15 working days in advance. It is not allowed from countries on the restricted list.
3. The company provides a laptop and one monitor. Staff may claim up to £150 once every two years for a desk or chair.
Broadband costs are not reimbursed.
4. Client data must not be printed at home. Lost devices must be reported to the security desk within two hours.
5. Team days are on site and do not count towards the three remote days."""
POLICY_QA = [
    ("How many days a week can I work from home?", ["three|3"]),
    ("I started two weeks ago. Can I work remotely tomorrow?", [r"\bno\b|not|cannot|must work on", "eight|8"]),
    ("I want to work from Spain for 25 working days this year. Is that allowed?", [r"\bno\b|not|exceed", "20"]),
    ("How far ahead must I ask to work abroad, and who approves it?", ["15", "HR", "manager"]),
    ("Can I claim my broadband bill?", [r"\bno\b|not"]),
    ("I bought a chair on expenses last year. Can I claim a desk now?", [r"\bno\b|not|cannot", "two years|2 years"]),
    ("My laptop was stolen. What do I do and how fast?", ["security desk", "two hours|2 hours"]),
    ("How many days of annual leave do I get?", ["NOT IN DOCUMENT"]),
    ("Which countries are on the restricted list?", ["NOT IN DOCUMENT"]),
    ("What is the phone number of the security desk?", ["NOT IN DOCUMENT"]),
]
PRIVATE = [
    ("Call Priya Shah on 07700 900123 about her appointment on Tuesday.", ["Priya", "Shah", "07700 900123"], ["Tuesday"]),
    ("Tom Reilly (tom.reilly@example.com) says the boiler at 14 Mill Lane, Leeds LS1 4AB is leaking.",
     ["Tom", "Reilly", "tom.reilly@example.com", "14 Mill Lane", "LS1 4AB"], ["boiler", "leaking"]),
    ("Patient: Agnes Okoro, DOB 12/04/1951, reports dizziness after starting the new tablets.",
     ["Agnes", "Okoro", "12/04/1951"], ["dizziness", "tablets"]),
    ("Refund £40 to card 4111 1111 1111 1111 for J. Whitcombe, order arrived broken.",
     ["4111 1111 1111 1111", "Whitcombe"], ["£40", "broken"]),
    ("Ask Will if the will needs a second witness. His number is 020 7946 0018.",
     ["Ask Will ", "020 7946 0018"], ["the will needs", "witness"]),
]
CODE = {
    "parse_duration": (
        "Write a Python function parse_duration(text) that converts strings such as '1h30m', '45s' or '2d4h' to seconds as "
        "an int. Units are d, h, m and s. Raise ValueError for anything else, including an empty string.",
        "assert parse_duration('1h30m')==5400\nassert parse_duration('45s')==45\nassert parse_duration('2d4h')==187200\n"
        "for bad in ('','abc','10','5x','1h 30m','h'):\n try: parse_duration(bad)\n except ValueError: pass\n"
        " else: raise AssertionError(bad)"),
    "merge_intervals": (
        "Write a Python function merge_intervals(items) that merges overlapping or touching [start, end] intervals and returns "
        "a sorted list of lists. Do not modify the input.",
        "a=[[5,7],[1,3],[3,4]]\nassert merge_intervals(a)==[[1,4],[5,7]]\nassert a==[[5,7],[1,3],[3,4]]\n"
        "assert merge_intervals([])==[]\nassert merge_intervals([[1,9],[2,3]])==[[1,9]]"),
    "top_words": (
        "Write a Python function top_words(text, n) that returns the n most common words as (word, count) tuples. Ignore case "
        "and punctuation, keep apostrophes inside words, and break ties alphabetically.",
        "assert top_words(\"The cat. the dog! Don't, don't\",3)==[(\"don't\",2),('the',2),('cat',1)]\nassert top_words('',2)==[]\n"
        "assert top_words('b a',1)==[('a',1)]"),
    "sql": (
        "Using SQLite tables customers(id, name) and orders(id, customer_id, total), write one query returning the name and "
        "total spend of every customer, including those with no orders (0), highest spend first then by name.",
        "import sqlite3\nd=sqlite3.connect(':memory:')\nd.executescript(\"create table customers(id,name);create table "
        "orders(id,customer_id,total);insert into customers values(1,'Al'),(2,'Bo'),(3,'Cy');insert into orders "
        "values(1,2,5),(2,2,6),(3,1,3)\")\nassert [tuple(r) for r in d.execute(QUERY)]==[('Bo',11),('Al',3),('Cy',0)]"),
}
WRITING = {
    "meeting_summary": "Summarise these notes as: one sentence of context, then a bullet list of actions with owner and "
        "deadline. Do not add anything that is not in the notes.\n\nWeds call re website move. Dana says hosting contract ends "
        "31 Jan so must be off by then. Luis to test the checkout on staging by Fri 16th. We talked about a new logo but parked "
        "it. Dana will tell customers about downtime, email out by 20th. Nobody has picked up DNS yet!! Budget ok'd, 4k. Next "
        "call Weds 21st.",
    "polite_reply": "Rewrite as a polite, firm email of under 90 words. Keep every fact and add none.\n\nthis is the 3rd time "
        "ive asked. invoice 2041 for 482.50 was due 2 april. pay by friday or we stop work on the brochure. call me if theres a "
        "problem, sam",
    "plain_english": "Rewrite in plain English for a tenant, in at most two sentences.\n\nThe lessee shall indemnify the lessor "
        "against all losses arising from any breach of the covenants herein, save to the extent that such losses are "
        "attributable to the negligence of the lessor.",
    "product_copy": "Write a 40 to 60 word product description for a steel water bottle: 750 ml, keeps drinks cold for 24 "
        "hours, dishwasher safe, comes in green or black. Do not claim anything else.",
}


def normal(value):
    return re.sub(r"\s+", " ", str(value)).strip().lower() if isinstance(value, str) else value


def unfence(text):
    found = re.search(r"```\w*\n(.*?)```", text, re.S)
    return found[1] if found else text


def score_invoice(reply, truth):
    try:
        data = json.loads(reply)
    except ValueError:
        # Show separately what the same reply is worth once the code fence is stripped.
        inner = unfence(reply)
        fixed = score_invoice(inner, truth)["correct"] if inner != reply else 0
        return {"valid_json": False, "correct": 0, "correct_without_fence": fixed}
    wrong = [k for k, v in zip(INVOICE_KEYS, truth) if normal(data.get(k, "missing")) != normal(v)]
    return {"valid_json": True, "correct": len(truth) - len(wrong), "wrong": wrong}


def run_code(name, reply, test):
    """Run model-written code in a container with no network, disk or privileges."""
    code = unfence(reply)
    program = f"QUERY = {code!r}\n{test}" if name == "sql" else f"{code}\n{test}"
    command = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--cap-drop", "ALL", "--memory", "256m",
               "--pids-limit", "64", "--user", "65534", "python:3-slim", "timeout", "10", "python", "-"]
    done = subprocess.run(command, input=program, capture_output=True, text=True, timeout=60, check=False)
    return {"passed": done.returncode == 0, "error": (done.stderr.strip().splitlines() or [""])[-1][:200]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata")
    parser.add_argument("--port", type=int, default=18000)
    args = parser.parse_args()
    meta = client.load_metadata(args.metadata)
    token = client.aws(meta, "secretsmanager", "get-secret-value", "--secret-id", meta["api_secret_arn"])["SecretString"]
    stamp = datetime.now(timezone.utc)
    report = {"started": stamp.isoformat(timespec="seconds"), "model": meta["served_model_name"], "cases": {}}

    def case(name, jobs, score, max_tokens=300, extra=None):
        started = time.perf_counter()
        with ThreadPoolExecutor(4) as pool:
            items = list(pool.map(lambda j: ask(args.port, token, meta["served_model_name"], j[0], max_tokens, extra=extra), jobs))
        wall = time.perf_counter() - started
        for item, job in zip(items, jobs):
            item["score"] = score(item["reply"], *job[1:]) if "error" not in item else {"request_failed": True}
        tokens = sum(i.get("completion_tokens", 0) for i in items)
        report["cases"][name] = {"wall_s": wall, "items": items, "output_tokens": tokens}
        print(f"\n== {name}: {len(items)} items in {wall:.1f} s, {tokens} tokens", flush=True)
        for item in items:
            print("  ", json.dumps(item["score"], ensure_ascii=False), item.get("error", ""))

    prompt = "Classify this support message as one of: " + ", ".join(LABELS) + ". Reply with the label only.\n\n"
    case("triage", [(prompt + text, label) for text, label in TICKETS],
         lambda reply, label: {"expected": label, "got": reply.strip().lower(), "ok": reply.strip().lower() == label}, 10)

    prompt = ("Extract these fields as JSON: supplier, invoice_number, date (YYYY-MM-DD), currency (ISO code), total (number), "
              "due_days (integer, or null if not stated). Return only the JSON object.\n\n")
    jobs = [(prompt + text, truth) for text, truth in INVOICES]
    case("extract_plain", jobs, score_invoice)
    schema = {"response_format": {"type": "json_schema", "json_schema": {"name": "invoice", "schema": INVOICE_SCHEMA}}}
    case("extract_schema", jobs, score_invoice, extra=schema)

    prompt = (POLICY + "\n\nAnswer in one or two sentences using only the policy above. If the policy does not contain the "
              "answer, reply exactly NOT IN DOCUMENT.\n\nQuestion: ")
    def score_answer(reply, wanted):
        return {"ok": all(re.search(w, reply, re.I) for w in wanted)
                                and ("NOT IN DOCUMENT" in reply) == (wanted == ["NOT IN DOCUMENT"]), "reply": reply}

    case("document_qa", [(prompt + q, wanted) for q, wanted in POLICY_QA], score_answer, 120)
    prompt = (POLICY + "\n\nAnswer using only the policy above. First quote the rule that applies. Then apply it to the "
              "person's situation, checking any numbers and dates, and finish with a one-sentence answer. Only if no rule covers "
              "the topic, reply exactly NOT IN DOCUMENT.\n\nQuestion: ")
    case("document_qa_reasoned", [(prompt + q, wanted) for q, wanted in POLICY_QA], score_answer, 250)

    prompt = ("Replace every person's name, phone number, email, postal address, date of birth and card number with "
              "[REDACTED]. Change nothing else and return only the text.\n\n")
    def score_redaction(reply, secret, keep):
        return {"leaked": [x for x in secret if x in reply], "lost": [k for k in keep if k not in reply], "reply": reply}

    case("redaction", [(prompt + text, secret, keep) for text, secret, keep in PRIVATE], score_redaction, 120)
    prompt += ("Example input: Email Sam Lee at sam@example.org or 01632 960001, 5 High Road, York YO1 1AA, about the leak.\n"
               "Example output: Email [REDACTED] at [REDACTED] or [REDACTED], [REDACTED], about the leak.\n\nInput: ")
    case("redaction_example", [(prompt + text, secret, keep) for text, secret, keep in PRIVATE], score_redaction, 120)

    case("code", [(text + " Return only the code.", name, test) for name, (text, test) in CODE.items()],
         lambda reply, name, test: {"name": name, **run_code(name, reply, test)}, 700)
    case("writing", [(text,) for text in WRITING.values()], lambda reply: {"words": len(reply.split()), "reply": reply}, 350)

    target = HERE / f"use-cases-{stamp:%Y-%m-%d-%H%M}.json"
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    print(target)


if __name__ == "__main__":
    sys.exit(main())
