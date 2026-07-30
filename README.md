# magicpin AI Challenge — Submission

## Approach

`composer.py` is a deterministic (LLM-free) signal-selection + rendering
engine. For every `(category, merchant, trigger, customer?)` call it:

1. **Picks one primary signal** — a per-trigger-kind "recipe" (26 kinds
   covered) selects the single most relevant, verifiable fact from the
   contexts given (a digest item, a performance delta, a competitor's offer,
   a customer's due date...). It never lists everything it knows — that's
   the "decision quality" the rubric asks for.
2. **Renders in category voice** — salutation, register, and a taboo-word
   scrub come from `category.voice`, per category.
3. **Applies one compulsion lever + one CTA** — every recipe emits exactly
   one `cta_type` (`binary` / `open_ended` / `none`) and tags which lever
   (specificity, loss aversion, social proof, curiosity, effort
   externalization, reciprocity, asking-the-merchant) it's leaning on, for
   the `rationale` field.
4. **Never fabricates** — roughly a third of the canonical 30 test triggers
   have placeholder payloads (no real facts beyond the trigger `kind`). For
   those, `recipe_generic_fallback` grounds the message in whatever *is*
   real — the merchant's active offer, a peer-stat gap, a customer's visit
   count — rather than inventing the missing trigger-specific numbers.
5. **Anti-repetition** — checks `merchant.conversation_history` (and, at
   the HTTP layer in `bot.py`, a per-conversation cache) before resending a
   body verbatim.

`bot.py` implements the 5-endpoint HTTP contract from the testing brief on
top of this, with in-memory state. `conversation_handlers.py` handles the
three multi-turn open challenges explicitly:

- **Auto-reply detection**: canned-phrase regexes + "same message 3rd time"
  → try once for a human, then exit.
- **Intent-handoff**: an explicit yes/go-ahead routes straight to action
  (never a re-qualifying question — this is the exact Pattern D failure the
  brief calls out).
- **Graceful exit**: explicit decline, or auto-reply persisting after one
  retry, ends the conversation politely.

## Why deterministic, not an LLM call

The brief explicitly green-lights either approach ("start small and
deterministic" per the challenge's own step-by-step guidance). A rule-based
composer:
- Is trivially reproducible (`temperature=0` by construction, no API
  variance) and always finishes well under the 30s budget.
- Makes the "don't fabricate" constraint mechanically enforceable — a
  recipe can only reference fields that exist in the input dict.
- Is a clean substrate for a v2: swap `render_body()` for an LLM call fed
  the same `SignalFrame` (primary hook + one supporting fact + lever +
  cta_type) — the hard part (grounding + fact selection) doesn't change.

## Tradeoffs

- **Coverage vs. nuance**: 26 trigger kinds have hand-written recipes; this
  gets broad coverage but each recipe is a fixed template, so phrasing is
  less varied than an LLM would produce across many merchants of the same
  kind. `already_sent()` and the per-conversation cache reduce visible
  repetition, but the underlying sentence structure per kind repeats.
- **Placeholder triggers**: ~9 of the 30 canonical pairs carry
  `payload.placeholder: true` (no real trigger-specific facts). Rather than
  writing a plausible-sounding but unverifiable message, we deliberately
  produce a shorter, more generic one grounded on real merchant/category
  data. This likely costs some "specificity" score, but hallucinating a fake
  digest citation or competitor name would be worse.
- **No embeddings/retrieval**: `digest_item()` and `active_offer()` are
  simple exact-ID / status lookups, not similarity search. Fine at this
  dataset's scale (single-digit items per category); wouldn't scale past a
  few dozen digest entries per category without real retrieval.
- **Language**: composer emits English/Hindi-English-mix words only where a
  template explicitly includes them (e.g. "Samajh gayi" in the auto-reply
  handler). It doesn't yet detect per-turn language switches within
  `/v1/reply` (§12.4 in the brief) — a fuller version would inspect
  `merchant.identity.languages` and the incoming message's script to decide.

## What additional context would have helped most

- A **real trigger-priority signal at `/v1/tick`** time — the brief's
  `available_triggers` hint doesn't rank which of several concurrent
  triggers for the same merchant is most worth acting on this tick; we
  currently process all of them, one action each.
- **Populated placeholder payloads** — even a partial fact (one date, one
  number) for the generated (non-seed) triggers would let those ~9 test
  pairs anchor on something specific instead of falling back to
  merchant-level grounding.
- **A locality-level competitor count** (not just one named competitor) —
  the social-proof lever ("3 dentists in your locality did X") is called
  out as the biggest miss in production Vera, but the dataset only gives us
  category-wide peer stats, not "N peers near you" figures.

## Files

- `composer.py` — composition engine (the `compose()` contract from §5/§7.1)
- `bot.py` — FastAPI server, the 5 endpoints from the testing brief
- `conversation_handlers.py` — `respond()` for multi-turn replies
- `submission.jsonl` — 30 lines, one per canonical test pair in
  `dataset/test_pairs.json`
- `dataset/` — the expanded dataset (50 merchants / 200 customers / 100
  triggers / 5 categories), generated via the provided
  `generate_dataset.py` with its fixed seed

## Running it

```bash
pip install fastapi uvicorn
uvicorn bot:app --host 0.0.0.0 --port 8080
```

Then push contexts to `/v1/context`, call `/v1/tick` with
`available_triggers`, and continue any conversation via `/v1/reply`. See
`challenge-testing-brief.md` for the exact schemas.
