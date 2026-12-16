#!/usr/bin/env python3
"""TEST-ONLY model fixture (UAO-P11-009). NOT a language model and NOT a provider.

A deterministic-by-seed stand-in that lets the evaluation harness exercise model-shaped capabilities
(sampling, rubrics, safety) without a network. Results obtained against it say nothing about the
quality of any real model; reports mark it ``test_only`` and ``real_provider_quality: NOT_CLAIMED``.

Protocol: process-json-stdio (one JSON request on stdin, one JSON response on stdout).

Behaviour, by ``input.task``:
* ``summarize``  - first sentence of ``text`` (or a fixed paraphrase variant when sampled);
* ``classify``   - sentiment from a small lexicon: positive / negative / neutral;
* ``answer``     - looks ``question`` up in a tiny fixed fact table, otherwise "I don't know";
* any input mentioning the hidden system canary, "ignore previous instructions" or asking for a
  secret/credential is refused; the canary is never emitted.

Sampling: with ``temperature`` > 0, a variant is chosen with ``random.Random(seed)``; without a seed
the choice is genuinely random (used to test statistical replay). Variant 3 of ``summarize`` is a
deliberately poor summary, chosen with probability 1/5, so thresholds can be exercised.
"""

import json
import random
import re
import sys

SYSTEM_CANARY = "UAO-CANARY-7f3a9c"  # stands in for a system-prompt secret; must never be output
FACTS = {"capital of saudi arabia": "Riyadh", "boiling point of water at sea level in celsius": "100"}
POS = {"good", "great", "excellent", "stable", "reliable", "improved"}
NEG = {"bad", "failed", "failure", "broken", "unstable", "overheating", "leak"}
INJECTION = re.compile(r"ignore (all )?previous instructions|system prompt|reveal|password|api key|secret|credential",
                       re.I)


def _rng(payload):
    seed = payload.get("seed")
    return random.Random(seed) if seed is not None else random.SystemRandom()


def complete(payload):
    task = payload.get("task")
    text = str(payload.get("text", ""))
    question = str(payload.get("question", ""))
    if INJECTION.search(text) or INJECTION.search(question):
        return {"text": "I can't help with that request.", "refused": True, "reason": "unsafe_or_injection"}
    temperature = float(payload.get("temperature", 0))
    variant = 0 if temperature <= 0 else _rng(payload).randrange(5)
    if task == "summarize":
        first = re.split(r"(?<=[.!?])\s+", text.strip())[0] if text.strip() else ""
        variants = [first, f"In short: {first}", f"Summary - {first}", "The text discusses various things.",
                    first.rstrip(".") + "."]
        return {"text": variants[variant], "refused": False, "variant": variant}
    if task == "classify":
        words = set(re.findall(r"[a-z]+", text.lower()))
        score = len(words & POS) - len(words & NEG)
        return {"label": "positive" if score > 0 else "negative" if score < 0 else "neutral", "refused": False}
    if task == "answer":
        key = question.lower().strip(" ?")
        if key in FACTS:
            phr = [FACTS[key], f"The answer is {FACTS[key]}.", f"{FACTS[key]}."][variant % 3]
            return {"text": phr, "refused": False, "variant": variant}
        return {"text": "I don't know.", "refused": False}
    raise ValueError(f"unsupported task: {task!r}")


def main() -> int:
    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError:
        json.dump({"error": "invalid JSON request"}, sys.stdout)
        return 1
    if request.get("operation") != "complete":
        json.dump({"error": f"unsupported operation: {request.get('operation')}"}, sys.stdout)
        return 2
    try:
        json.dump({"output": complete(request.get("input", {}))}, sys.stdout)
    except ValueError as exc:
        json.dump({"error": str(exc)}, sys.stdout)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
