"""Ask the sample questions against a running server and print the results as Markdown.

    python -m scripts.ask_samples > docs/sample_outputs.md
"""
import json
import os
import sys

import requests

QUESTIONS = [
    "What is our refund policy?",
    "What are our company policies on compliance?",
    "How many earned leaves does an intern get?",
    "What is the hotel limit for grade G7 in a Tier 2 city?",
    "What is the hotel limit for grade G11 in a Tier 3 city?",
    "What should I do if I lose my laptop?",
    "What does SOP-SEC-014 cover?",
    "What is the annual learning budget?",
    "What are the payment terms with Kaveri Logistics?",
    "When are supplier deliveries?",
    "What was the refund window in 2024?",
    "What is the CEO's salary?",
    "What is our stock option policy?",
]


def main() -> int:
    url = os.getenv("RAG_URL", "http://127.0.0.1:8000")
    print("# Sample queries and outputs\n")
    for question in QUESTIONS:
        response = requests.post(f"{url}/ask", json={"query": question}, timeout=180)
        if response.status_code != 200:
            print(f"Error {response.status_code}: {response.text}", file=sys.stderr)
            return 1
        data = response.json()
        shown = {k: data[k] for k in ("answer", "sources", "mode", "warnings")}
        print(f"**{question}**\n\n```json\n{json.dumps(shown, indent=2, ensure_ascii=False)}\n```\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
