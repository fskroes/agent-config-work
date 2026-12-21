---
name: show-me
description: "Explain the current topic visually with concise diagrams, code sketches, and focused HTML."
---

Explain the current topic visually. Skip preamble, keep prose brief, and pick the smallest view that makes the point clear.

- **Pseudocode** for logic or algorithms:
```text
on(save)
  if unchanged: return cached
  write content; return fresh
```
- **Call tree** for runtime flow (`submitForm -> createSession -> persistPrompt, launchAgent -> navigateToSession`).
- **Component tree** for UI structure, state hooks, and module boundaries (`<SessionPage> -> useSessionEvents() -> <SessionToolbar> -> <RunSkillButton>`).
- **Shallow file tree** for file responsibility or refactors (`src/commands/`, `src/sessions/`, `src/transport/`).
- **Mermaid** (`sequenceDiagram`, `flowchart`, etc.) for component interaction, control flow, or data flow.
- **`diff` blocks** when the surrounding shape exists (component tree, file layout, call tree, or state change):
```diff
 on(save)
-  write content
+  if unchanged: return cached
+  write content; invalidate cache
```
- **Full code block** when most of it is new, order/ownership would otherwise hide, or the user needs a copyable target shape.
- **Focused HTML artifact** for a UI, layout, state comparison, or concept too dense for Mermaid: one self-contained HTML file (diagram, infographic, or short slide deck) matching product colors, type, spacing, and real labels across desktop and mobile, then run `open path/to/show-me-{description}.html`.

### Guidance

Place each visual beside the short text it supports. Keep only the calls, files, props, states, and boundaries needed for the current question or decision. Use one or a few views; do not overwhelm the user.
