"""
conversation_handlers.py — multi-turn reply logic.

Addresses the challenge's §12 open challenges directly:
  1. Auto-reply detection (same message verbatim 3+ times = auto-reply)
  2. Intent-handoff: "yes / let's do it / go ahead" -> act immediately,
     never another qualifying question (Pattern D in the brief is exactly
     the failure mode this guards against).
  3. Graceful exit: not-interested, STOP, or 3 unanswered nudges -> end
     the conversation politely instead of burning more turns.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from composer import active_offer


@dataclass
class ConversationState:
    conversation_id: str
    merchant_id: str
    customer_id: Optional[str]
    category: dict
    merchant: dict
    trigger: dict
    customer: Optional[dict]
    last_bot_body: str = ""
    turn_number: int = 0
    seen_merchant_messages: list = field(default_factory=list)   # verbatim history, for auto-reply detection
    unanswered_nudges: int = 0
    intent_handled: bool = False
    ended: bool = False


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------

AUTO_REPLY_MARKERS = [
    r"thank you for (contacting|reaching out)",
    r"automated (assistant|reply|response)",
    r"will get back to you",
    r"pahuncha deti hoon",       # "I'll pass this along to my team" (Hindi WA auto-reply)
    r"team tak pahunch",
]

INTENT_YES_MARKERS = [
    r"^\s*yes\b", r"\bgo ahead\b", r"\blet'?s do it\b", r"\bsounds good\b",
    r"\bok(?:ay)? (do it|please|go)\b", r"\bkar do\b", r"\bhaan\b", r"\bthik hai\b",
    r"^\s*1\b", r"^\s*2\b",  # slot-choice replies
]

NOT_INTERESTED_MARKERS = [
    r"\bnot interested\b", r"\bstop\b", r"\bno thanks\b", r"\bunsubscribe\b",
    r"\bdon'?t (message|contact) me\b", r"\bmat bhejo\b",
]


def _matches_any(patterns, text: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def is_auto_reply(state: ConversationState, message: str) -> bool:
    if _matches_any(AUTO_REPLY_MARKERS, message):
        return True
    # Same verbatim merchant message 3+ times in this conversation = auto-reply,
    # per the brief's explicit hint (§12.1).
    same_count = sum(1 for m in state.seen_merchant_messages if m.strip() == message.strip())
    return same_count >= 2  # this occurrence would be the 3rd


def is_explicit_intent(message: str) -> bool:
    return _matches_any(INTENT_YES_MARKERS, message)


def is_not_interested(message: str) -> bool:
    return _matches_any(NOT_INTERESTED_MARKERS, message)


# ---------------------------------------------------------------------------
# Response logic
# ---------------------------------------------------------------------------

def respond(state: ConversationState, merchant_message: str) -> dict[str, Any]:
    state.seen_merchant_messages.append(merchant_message)

    # 1) Hard decline -> graceful exit immediately, no further pitching.
    if is_not_interested(merchant_message):
        state.ended = True
        name = state.merchant.get("identity", {}).get("name", "")
        return {"action": "end",
                "rationale": f"Merchant signaled not-interested/STOP; exiting gracefully for {name}."}

    # 2) Auto-reply detection: try once to reach a human, then stop wasting turns.
    if is_auto_reply(state, merchant_message):
        if state.unanswered_nudges >= 1:
            state.ended = True
            return {"action": "end",
                    "rationale": "Detected auto-reply again after one attempt to reach the owner/manager directly — exiting politely rather than burning further turns."}
        state.unanswered_nudges += 1
        return {"action": "send",
                "body": "Samajh gayi, that's the auto-reply — can I get 2 minutes from the owner/manager directly? Quick and worth it.",
                "cta": "open_ended",
                "rationale": "Detected WhatsApp Business auto-reply (verbatim/canned pattern); trying once for a human before exiting."}

    # 3) Explicit intent -> route straight to action, skip qualification
    #    (this is the fix for Pattern D in the brief: never re-ask a
    #    qualifying question once the merchant has already said yes).
    if is_explicit_intent(merchant_message) and not state.intent_handled:
        state.intent_handled = True
        state.unanswered_nudges = 0
        offer = active_offer(state.merchant)
        if state.customer:
            body = "Great — locking that in now. I'll confirm once it's done."
        elif offer:
            body = f"Done — moving ahead with \"{offer['title']}\". I'll have it live and report back shortly."
        else:
            body = "Great — starting on that now. I'll report back with what I've set up."
        return {"action": "send", "body": body, "cta": "none",
                "rationale": "Merchant gave explicit go-ahead; skipping further qualification and moving directly to action per intent-handoff guidance."}

    # 4) Otherwise: a genuine reply. Reset the unanswered-nudge counter and
    #    advance the conversation with a short, low-friction next step.
    state.unanswered_nudges = 0
    lower = merchant_message.lower()
    if any(w in lower for w in ["send", "yes please", "sure", "abstract", "draft"]):
        body = "Sending now — also happy to draft the WhatsApp version if useful, just say the word."
        cta = "open_ended"
    elif "?" in merchant_message:
        # Curveball question — answer honestly from what we know, without inventing.
        body = "Good question — let me pull the exact number for your account and get back to you on this."
        cta = "none"
    else:
        body = "Got it — noted. Let me know if you'd like me to take the next step on this."
        cta = "open_ended"

    return {"action": "send", "body": body, "cta": cta,
            "rationale": "Advancing the conversation with a low-friction next step based on the merchant's reply."}
