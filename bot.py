"""
bot.py — magicpin AI Challenge submission.

Implements:
  §7.1 of challenge-brief.md   -> compose(category, merchant, trigger, customer) -> dict
  §2   of challenge-testing-brief.md -> the 5 HTTP endpoints (context/tick/reply/healthz/metadata)

Run with:
  uvicorn bot:app --host 0.0.0.0 --port 8080

Composition logic lives in composer.py (deterministic, LLM-free — see the
module docstring there for why). This file is the harness plumbing: state,
routing, auto-reply detection, and intent-handoff routing.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import FastAPI
from pydantic import BaseModel

from composer import compose
from conversation_handlers import ConversationState, respond as respond_impl

app = FastAPI(title="magicpin Vera-beater bot")
START = time.time()

# ---------------------------------------------------------------------------
# In-memory state (fine for a single test run; wipe on /v1/teardown)
# ---------------------------------------------------------------------------
contexts: dict[tuple[str, str], dict] = {}          # (scope, context_id) -> {version, payload}
conversations: dict[str, ConversationState] = {}    # conversation_id -> state
sent_bodies: dict[str, set] = {}                    # conversation_id -> set of bodies already sent (anti-repeat)


def get_ctx(scope: str, context_id: Optional[str]) -> Optional[dict]:
    if not context_id:
        return None
    entry = contexts.get((scope, context_id))
    return entry["payload"] if entry else None


# ---------------------------------------------------------------------------
# §2.4 healthz, §2.5 metadata
# ---------------------------------------------------------------------------

@app.get("/v1/healthz")
async def healthz():
    counts = {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
    for (scope, _cid) in contexts:
        counts[scope] = counts.get(scope, 0) + 1
    return {"status": "ok", "uptime_seconds": int(time.time() - START), "contexts_loaded": counts}


@app.get("/v1/metadata")
async def metadata():
    return {
        "team_name": "MSP",
        "team_members": ["Prerana Hembrom"],
        "model": "deterministic-composer-v1 (no external LLM call required)",
        "approach": (
            "Rule-based signal-selection engine (composer.py): for each trigger kind, "
            "pick the ONE anchor fact from the given contexts (never invented), render it "
            "in category voice with a single compulsion lever and a single CTA, then run "
            "taboo-word and anti-repetition post-checks. Multi-turn handling in "
            "conversation_handlers.py: auto-reply detection (3x verbatim), intent-handoff "
            "(explicit yes/go-ahead routes straight to action, not another qualifying "
            "question), and graceful exit after 3 unanswered nudges or an explicit decline."
        ),
        "contact_email": "231220045@nitdelhi.ac.in",
        "version": "1.0.0",
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# §2.1 POST /v1/context
# ---------------------------------------------------------------------------

class CtxBody(BaseModel):
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: str


@app.post("/v1/context")
async def push_context(body: CtxBody):
    key = (body.scope, body.context_id)
    cur = contexts.get(key)
    if cur and cur["version"] >= body.version:
        return {"accepted": False, "reason": "stale_version", "current_version": cur["version"]}
    contexts[key] = {"version": body.version, "payload": body.payload}
    return {
        "accepted": True,
        "ack_id": f"ack_{body.context_id}_v{body.version}",
        "stored_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# §2.2 POST /v1/tick — bot inspects state, may initiate
# ---------------------------------------------------------------------------

class TickBody(BaseModel):
    now: str
    available_triggers: list[str] = []


def _record_and_dedupe(conversation_id: str, body_text: str) -> str:
    """Anti-repetition guard at the transport layer (composer.py already
    guards within a single merchant's history; this also covers cross-tick
    duplicates within the same conversation_id)."""
    seen = sent_bodies.setdefault(conversation_id, set())
    if body_text in seen:
        body_text = body_text.rstrip(".") + " (checking back in on this)."
    seen.add(body_text)
    return body_text


@app.post("/v1/tick")
async def tick(body: TickBody):
    actions = []
    for trg_id in body.available_triggers:
        trigger = get_ctx("trigger", trg_id)
        if not trigger:
            continue
        merchant_id = trigger.get("merchant_id")
        merchant = get_ctx("merchant", merchant_id)
        if not merchant:
            continue
        category = get_ctx("category", merchant.get("category_slug"))
        if not category:
            continue
        customer_id = trigger.get("customer_id")
        customer = get_ctx("customer", customer_id) if customer_id else None

        result = compose(category, merchant, trigger, customer)
        conversation_id = f"conv_{merchant_id}_{trg_id}"
        result["body"] = _record_and_dedupe(conversation_id, result["body"])

        conversations[conversation_id] = ConversationState(
            conversation_id=conversation_id,
            merchant_id=merchant_id,
            customer_id=customer_id,
            category=category,
            merchant=merchant,
            trigger=trigger,
            customer=customer,
            last_bot_body=result["body"],
            turn_number=1,
        )

        actions.append({
            "conversation_id": conversation_id,
            "merchant_id": merchant_id,
            "customer_id": customer_id,
            "send_as": result["send_as"],
            "trigger_id": trg_id,
            "template_name": f"vera_{trigger.get('kind','generic')}_v1",
            "template_params": [merchant.get("identity", {}).get("name", ""), trigger.get("kind", "")],
            "body": result["body"],
            "cta": result["cta"],
            "suppression_key": result["suppression_key"],
            "rationale": result["rationale"],
        })
    return {"actions": actions}


# ---------------------------------------------------------------------------
# §2.3 POST /v1/reply — synchronous multi-turn response
# ---------------------------------------------------------------------------

class ReplyBody(BaseModel):
    conversation_id: str
    merchant_id: Optional[str] = None
    customer_id: Optional[str] = None
    from_role: str
    message: str
    received_at: str
    turn_number: int


@app.post("/v1/reply")
async def reply(body: ReplyBody):
    state = conversations.get(body.conversation_id)
    if state is None:
        # Judge started a reply on a conversation_id we never initiated
        # (shouldn't normally happen). Build a minimal state from whatever
        # context we do have rather than failing.
        merchant = get_ctx("merchant", body.merchant_id) or {}
        category = get_ctx("category", merchant.get("category_slug")) or {}
        customer = get_ctx("customer", body.customer_id) if body.customer_id else None
        state = ConversationState(
            conversation_id=body.conversation_id,
            merchant_id=body.merchant_id or "",
            customer_id=body.customer_id,
            category=category, merchant=merchant, trigger={}, customer=customer,
            last_bot_body="", turn_number=0,
        )
        conversations[body.conversation_id] = state

    outcome = respond_impl(state, body.message)

    if outcome["action"] == "send":
        outcome["body"] = _record_and_dedupe(body.conversation_id, outcome["body"])
        state.last_bot_body = outcome["body"]
    state.turn_number = body.turn_number + 1
    return outcome


# ---------------------------------------------------------------------------
# Optional teardown (privacy §11)
# ---------------------------------------------------------------------------

@app.post("/v1/teardown")
async def teardown():
    contexts.clear()
    conversations.clear()
    sent_bodies.clear()
    return {"wiped": True}
