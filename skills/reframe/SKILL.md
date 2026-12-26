---
name: reframe
description: "Name the right term (<=80w) or reframe rough ideas into expert terms. Use on /reframe, 'is that called X', 'what is it called', 'needs reframing', or brain dumps."
---

# reframe

Give the user the expert words for what they mean, so their next prompt is exact. Start from their files and their own words. Read-only: never edit project files during `/reframe`.

## One word (they ask what something is called, or use a wrong word)

At most 80 words, no list. Say if their word is right, close or wrong, what it really means, the right word, its name in this stack (setting, API or `file:line`), and if it fits here. Then go on with their task.

## Bad result (they dislike an output and ask how others do it)

Name the technique used and why it looks that way. Give 3 techniques by name, each with one plain line, its cost and its fit. Pick one and name the word to avoid. Show them side by side when they are visible.

## Full reframe (brain dump or vague feature)

Hard limit: 500 words total, no preamble or closing note. Keep every bullet and field to one tight phrase (<=12 words).

1. `## Readings`: 2 or 3 bullets, likeliest first. Each is a problem they could mean, the one term that names it, and the sign that tells it apart. An example they give is an example, not the spec.
2. `## Reframed terms (ranked)`: 4 to 6 words that experts already use, never coined, ranked by build impact. Write `1. **Term**: plain meaning`, then:
   - **Maps to:** their words + `file:line` when in a repo.
   - **Changes:** the behavior or edge case it forces.
   - **Analog & limit:** one real project or paper with its URL on this line, and where it breaks. Open the URL to confirm usage, or cut the term.
   - **Check:** one test that fails when it is broken (never 0-count green).
3. `## Borrowed`: 2 neighboring fields that solved the same shape, what carries over and what does not.
4. `## Missing`: at most 3 things a top pro would add, the rawest primary material to inspect (frames, traces, logs), and what outside proof settles it. Have the builder prototype choices an experiment can settle; leave taste calls to the user.
5. `## Rewritten prompt`: at most 70 words with goal, constraints and check. Leave out the how.

If they asked for a build, build from the rewritten prompt. Otherwise end there. Never ask which terms to use.

When they adopt or reject a term in a repo, log it: `python3 ~/.claude/scripts/decisions.py log .decisions/vocabulary.tsv term "use X, not Y" "<why>" "<link or file:line>" "<their words>"`. Read it back with `decisions.py why <word>`.
