---
name: reframe
description: "Translate a rough feature, UI, or systems description into 5-10 concrete engineering terms (such as optimistic UI, linearizability, coyote time, vacuously true) and rewrite the prompt before building. Use on /reframe, 'what is the technical name for', or before building a vague or judgment-heavy feature."
---

# reframe

Turn a rough description into exact engineering vocabulary before anyone writes code. One named concept replaces a paragraph of vague wishes and pulls the right edge cases, failure modes, and tests into view.

This skill is read-only. Never edit project files during `/reframe`.

## Steps

1. Read the user's description and inspect the relevant files in the repo (routes, models, UI components, checks) so every term maps to real code when code exists.
2. Pick **5 to 10 concrete engineering or design terms**, ranked from highest to lowest impact on what gets built. Start from the 12 core terms below when they fit, and add exact domain terms from the relevant field (such as idempotency, backpressure, hysteresis, debounce, focus trap, CRDT, lease) when they fit better.
3. For each term, write four short lines:
   - **Maps to:** the phrase in the user's request, plus `file:line` when inspecting a repo.
   - **Changes:** the concrete behavior, invariant, or edge case this term forces.
   - **Analog & limit:** one real system or paper that uses it, and where that analogy breaks here.
   - **Check:** one non-vacuous test or verify assertion that fails when the property breaks (never a 0-count green pass).
4. Write a **Rewritten prompt** section: a short, copy-pasteable prompt using the top terms, ready to hand to a builder or `/critic`.
5. Stop after printing the report. Wait for the user to choose which terms to build.

## Core vocabulary (12 high-leverage terms)

| Layer | Term | Core rule |
|---|---|---|
| Feel | **Coyote Time** | Keep a short grace window after an edge or threshold so human timing feels fair. |
| Feel | **Hitstop** | Add a brief pause or haptic beat on impact so a key action feels real. |
| Feel | **Impact Frame** | Break the visual pattern for one instant to mark an event that matters. |
| UX & Speed | **Perceived Latency** | Show staged progress (layout, text, media) instead of a blank spinner. |
| UX & Speed | **Optimistic UI** | Show success immediately when it almost always works; roll back and say so on failure. |
| UX & Speed | **Graceful Degradation** | Hide a broken sub-feature and keep the core flow working. |
| UX & Speed | **Progressive Disclosure** | Show the few defaults most people need; reveal advanced controls only on request. |
| UX & Speed | **Information Scent** | Match every label to the user's goal word for word, not internal jargon. |
| Correctness | **Liveness** | Safety stops bad states; liveness guarantees progress finishes (no silent hang). |
| Correctness | **Deadlock Freedom** | Break any circular wait with a strict order, timeout, or lock-free rule. |
| Correctness | **Linearizability** | Once a write confirms, every later read on any client sees the new value. |
| Correctness | **Vacuously True** | "All passed" proves nothing until you verify the checked count was above zero. |

## Output shape

```markdown
## Reframed terms (ranked)

1. **<Term>**
   - **Maps to:** <phrase or file:line>
   - **Changes:** <what this forces in the design>
   - **Analog & limit:** <real system or paper; where the analogy breaks>
   - **Check:** <concrete failing-when-broken test or verify assertion>

... (5 to 10 terms total)

## Rewritten prompt

<Short build prompt using the top terms, ready for a builder or /critic.>
```
