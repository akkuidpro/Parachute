"""Questions are answered, not done: no screenshot, no mouse, no keyboard.

"hey sky is 400 francs a good price for a Fox suspension fork?" -> only the text of the question
goes to the model (the same one as for tasks). The answer appears in a card on the screen.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("parachute.agent")

TIMEOUT_S = 60.0

INSTRUCTIONS = """You are Parachute, a friendly assistant on the user's Windows PC. The user asked a
question by voice (it comes from speech recognition, so a word may be misheard: use common sense).
Answer it directly. Do NOT control the PC; you see no screen.

How to answer:
- Answer in the language of the question. Plain words, no jargon.
- Short: a one-line answer first, then at most 5 short bullet points with the facts that matter
  (for prices: what is usual for new and used, what changes the price, what to check).
- Be honest. Prices, stock, news and anything that changes over time may have changed since your
  knowledge ends: say so in one short line, name roughly how recent your knowledge is, and give
  ranges instead of exact numbers. Never invent shops, links or exact current prices.
- No Markdown headings or tables; simple "- " bullets are fine.{search}"""

SEARCH_ON = """
- You may use web search for this answer if it helps with current facts or prices. Say briefly where
  the facts come from (site names), and still say that prices change."""
SEARCH_OFF = """
- You cannot look anything up on the web right now: answer from what you know."""


def answer(provider, question: str, *, web_search: bool = False, timeout: float = TIMEOUT_S) -> str:
    """The answer text, or a plain message if it failed. Never raises."""
    out: dict = {}
    instructions = INSTRUCTIONS.format(search=SEARCH_ON if web_search else SEARCH_OFF)

    def run() -> None:
        try:
            out["text"] = provider.complete(instructions=instructions,
                                            input=[{"role": "user", "content": f"Question: {question}"}]).text
        except Exception as e:
            out["error"] = e

    started = time.monotonic()
    t = threading.Thread(target=run, name="answer", daemon=True)
    t.start()
    t.join(timeout)
    log.info("Question answered in %.1fs", time.monotonic() - started)
    text = (out.get("text") or "").strip()
    if text:
        return text
    if "error" in out:
        log.info("Answer failed: %s", out["error"].__class__.__name__)
        return f"Sorry, I could not get an answer ({getattr(out['error'], 'message', None) or out['error']})."
    return "Sorry, the answer took too long. Please ask again."
