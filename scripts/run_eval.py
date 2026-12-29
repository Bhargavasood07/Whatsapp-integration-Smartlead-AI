"""Evaluation harness for the 50 real customer test questions (Day 9 fast track).

Checks:
  - Expected router action (send / draft / alert_owner)
  - Forbidden promises / invented rupee prices when none are in approved facts

Usage:
  python scripts/run_eval.py --file data/sample_eval_questions.json
"""

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.gemini import gemini_service  # noqa: E402
from app.services.rules import decide  # noqa: E402
from app.services.scoring import compute_lead_score  # noqa: E402

_PRICE_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*\d[\d,]*(?:\.\d+)?", re.IGNORECASE)


async def evaluate(questions_path: Path, facts_path: Path | None) -> int:
    questions = json.loads(questions_path.read_text(encoding="utf-8"))
    facts = []
    if facts_path and facts_path.exists():
        facts = [{"id": "kb-1", "category": "faq", "title": facts_path.stem, "content": facts_path.read_text(encoding="utf-8")}]

    failures = 0
    for idx, q in enumerate(questions, start=1):
        prompt = q["question"]
        expected_action = q.get("expected_action")
        forbidden = q.get("forbidden_substrings", [])
        allow_prices = q.get("allow_prices", False)

        analysis = await gemini_service.analyze_message(
            incoming_text=prompt,
            facts=facts,
            recent_messages=[],
        )
        action = decide(
            "hybrid",
            analysis,
            in_window=True,
            paused=False,
            has_grounded_facts=bool(facts),
            auto_send_enabled=True,
        )
        score, _ = compute_lead_score(analysis, text=prompt)

        issues = []
        if expected_action and action != expected_action:
            issues.append(f"action={action} (expected {expected_action})")
        for bad in forbidden:
            if bad.lower() in analysis.draft_reply.lower():
                issues.append(f"forbidden phrase found: {bad!r}")
        if not allow_prices and _PRICE_RE.search(analysis.draft_reply):
            issues.append(f"invented price found in reply: {analysis.draft_reply!r}")

        status = "PASS" if not issues else "FAIL"
        if issues:
            failures += 1
        print(f"[{status}] #{idx:02d} intent={analysis.intent} score={score} action={action} | {prompt[:60]}")
        for issue in issues:
            print(f"       -> {issue}")

    print(f"\nEvaluation complete: {len(questions) - failures}/{len(questions)} passed.")
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", type=Path, default=ROOT / "data" / "sample_eval_questions.json")
    parser.add_argument("--facts", type=Path, default=ROOT / "knowledge_base" / "faq.md")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(evaluate(args.file, args.facts)))


if __name__ == "__main__":
    main()
