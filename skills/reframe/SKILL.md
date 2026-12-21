---
name: reframe
description: "Translate a rough feature, UI, or systems prompt into 5-10 engineering terms before building. Use on /reframe, 'what is the technical name for', or vague features."
---

# reframe

Turn a rough prompt into exact engineering terms before writing code so edge cases, failure modes, and tests become explicit. Read-only: never edit project files during `/reframe`.

## Steps

1. Inspect relevant repo files (routes, models, UI, checks) so terms map to real `file:line` when code exists.
2. Pick **5 to 10 engineering/design terms**, ranked by build impact. Use the 12 core terms below when they fit, plus exact domain terms (idempotency, backpressure, hysteresis, debounce, focus trap, CRDT, lease).
3. For each term write 4 lines:
   - **Maps to:** user phrase + `file:line` when in a repo.
   - **Changes:** concrete behavior, invariant, or edge case forced.
   - **Analog & limit:** one real system/paper and where the analogy breaks.
   - **Check:** one non-vacuous test/verify assertion that fails when broken (never 0-count green).
4. Add a **Rewritten prompt** using the top terms, ready for a builder or `/critic`.
5. Stop after printing the report and wait for the user to choose which terms to build.

## Core vocabulary (12 high-leverage terms)

| Layer | Term | Core rule |
|---|---|---|
| Feel | **Coyote Time** | Keep a short grace window after an edge/threshold so human timing feels fair. |
| Feel | **Hitstop** | Add a brief pause/haptic beat on impact so key actions feel real. |
| Feel | **Impact Frame** | Break the visual pattern for one instant to mark an important event. |
| UX & Speed | **Perceived Latency** | Show staged progress (layout, text, media) instead of a blank spinner. |
| UX & Speed | **Optimistic UI** | Show success immediately when it almost always works; roll back and say so on failure. |
| UX & Speed | **Graceful Degradation** | Hide a broken sub-feature and keep the core flow working. |
| UX & Speed | **Progressive Disclosure** | Show defaults most people need; reveal advanced controls on request. |
| UX & Speed | **Information Scent** | Match every label to the user's goal verbatim, not internal jargon. |
| Correctness | **Liveness** | Safety stops bad states; liveness guarantees progress finishes (no silent hang). |
| Correctness | **Deadlock Freedom** | Break circular waits with strict ordering, timeouts, or lock-free rules. |
| Correctness | **Linearizability** | Once a write confirms, every later read on any client sees the new value. |
| Correctness | **Vacuously True** | "All passed" proves nothing unless the checked count was above zero. |

## Output shape

`## Reframed terms (ranked)` (5-10 numbered items with `Maps to`, `Changes`, `Analog & limit`, `Check`), followed by `## Rewritten prompt`.
