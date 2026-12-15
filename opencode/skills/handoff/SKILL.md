---
name: handoff
description: Save the current conversation as a handoff document, or load one in a fresh session and verify it against the repo before continuing.
argument-hint: "What the next session will focus on, or 'load' to resume from the latest handoff"
disable-model-invocation: true
---

# Handoff

Two modes: **save** the current conversation, or **load** a previous one. Decide from the argument:

- `load`, or a request to resume / pick up / 接续 → **Load**
- anything else (including no argument) → **Save**

## Save

1. **Gather facts first, never from memory.** Run:
   - `git branch --show-current`
   - `git log -1 --oneline`
   - `git status --short`
   - `basename "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"`

2. **Write to** `~/.local/share/opencode/handoffs/<project>/<YYYY-MM-DD>-<topic>.md` (run `mkdir -p` first). `topic` is a short kebab-case slug; reuse the existing slug when continuing the same thread instead of creating a near-duplicate.

3. **Follow [references/template.md](references/template.md).** Keep every section; write `(none)` in empty ones, so the reader knows a topic was considered rather than forgotten.

4. **Record what the code cannot tell them:** dead ends and why they failed, rejected alternatives, constraints the user set, approvals already granted, and the commands that verify the state. This is the part worth the tokens.

5. **Index, don't copy.** Never restate specs, plans, ADRs, issues, commits, or diffs — reference them by path, commit hash, or URL.

6. **Separate durable from transient.** Project conventions and architecture belong in `AGENTS.md`; the handoff holds only this thread's state plus pointers. If you find durable knowledge only in the conversation, move it to `AGENTS.md` and say so.

7. **Include suggested skills.** Name the skills the next agent should invoke, and at which step.

8. **Redact** API keys, passwords, tokens, and PII. Project names or hostnames that the handoff genuinely needs: list them and let the user choose to keep or redact.

9. **Tailor** the document to the argument when one is given.

10. **Report** the absolute path and one command to resume, then stop. Do not paste the document back.

## Load

1. Resolve the project the same way as Save, then find the newest file under `~/.local/share/opencode/handoffs/<project>/`. If several recent handoffs could match an ambiguous topic, list them and ask which one.
2. Read it, then **run §7's verification commands before saying anything else.**
3. Compare branch, HEAD, and working tree against §1. **Report drift first and plainly** — a stale summary is worse than none.
4. Restate in your own words: goal, top priority, first step, and the dead ends to avoid. Ask for confirmation **before writing any file**.
5. When the work is finished, ask whether to delete the handoff.

## Rules

- If the conversation is already long, warn that a save may be cut short by compaction — the detail it exists to preserve is exactly what compaction drops first.
- Do not invent state. Write `unknown` rather than guessing.
- Load mode is read-only until the user confirms.
