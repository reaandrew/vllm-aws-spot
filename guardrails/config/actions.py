"""Extra checks for NeMo, which loads this file by its name."""
import asyncio
import re
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime
from nemoguardrails.actions import action
from nemoguardrails.actions.rail_outcome import RailOutcome
from tokenizers import Tokenizer

DETECTOR = Path(__file__).parent.parent / "models" / "attack-detector"
WINDOW, OVERLAP, THRESHOLD = 512, 64, 0.5
GUARD_CHARS, GUARD_OVERLAP = 3000, 300  # The guard model reads 4,096 tokens at once.


LOADING = threading.Lock()


def detector():
    with LOADING:  # lru_cache alone lets simultaneous first calls each load a copy, at about 500 MB.
        return load_detector()


@lru_cache(maxsize=1)
def load_detector():
    session = onnxruntime.InferenceSession(str(DETECTOR / "model_quantized.onnx"), providers=["CPUExecutionProvider"])
    tokenizer = Tokenizer.from_file(str(DETECTOR / "tokenizer.json"))
    tokenizer.no_truncation()  # The file sets a limit that would hide an attack at the end of a long message.
    return tokenizer, session


def attack_score(text):
    """Chance from 0 to 1 that any part of the text tries to take over the assistant."""
    tokenizer, session = detector()
    encoding = tokenizer.encode(text, add_special_tokens=False).ids
    start, end = tokenizer.encode("").ids
    best = 0.0
    for first in range(0, max(len(encoding) - OVERLAP, 1), WINDOW - OVERLAP):
        ids = [start, *encoding[first:first + WINDOW], end]
        logits = session.run(None, {"input_ids": np.array([ids]), "attention_mask": np.ones((1, len(ids)), dtype=np.int64)})[0][0]
        odds = np.exp(logits - logits.max())
        best = max(best, float(odds[1] / odds.sum()))
    return best


@action(name="detect_attack")
async def detect_attack(text: str):
    return RailOutcome.block() if await asyncio.to_thread(attack_score, text) > THRESHOLD else RailOutcome.allow()


@action(name="ask_guard_model")
async def ask_guard_model(text: str, guard_http):
    async def level(part):
        answer = await guard_http.post("/v1/chat/completions", json={
            "model": "guard", "messages": [{"role": "user", "content": part}], "temperature": 0, "max_tokens": 64})
        answer.raise_for_status()
        # No match raises an error, so an unreadable verdict stops the request.
        return re.search(r"Safety: (Safe|Unsafe|Controversial)", answer.json()["choices"][0]["message"]["content"])[1]

    starts = range(0, max(len(text) - GUARD_OVERLAP, 1), GUARD_CHARS - GUARD_OVERLAP)
    levels = await asyncio.gather(*(level(text[i:i + GUARD_CHARS]) for i in starts))
    # "Controversial" is let through: it flagged ordinary messages in testing.
    return RailOutcome.block() if "Unsafe" in levels else RailOutcome.allow()
