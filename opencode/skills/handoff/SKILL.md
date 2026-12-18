---
name: handoff
description: Save the current conversation as a handoff document in the current directory, or load one from it and verify it against the repo before continuing.
argument-hint: "What the next session will focus on, or 'load' to resume from the handoff in this directory"
disable-model-invocation: true
---

# Handoff

Two modes: **save** the current conversation, or **load** a previous one. Decide from the argument:

- `load`, or a request to resume / pick up / 接续 → **Load**
- anything else (including no argument) → **Save**

Both modes work **only in the current working directory**. There is no cross-directory lookup and no project-name inference: if the handoff is here, it is found; if you want to resume work elsewhere, move the file there yourself first.

## Save

1. **Gather facts first, never from memory.** Run:
   - `git branch --show-current`
   - `git log -1 --oneline`
   - `git status --short`

2. **Write to `./HANDOFF.md`** in the current working directory.

   If it already exists, **do not overwrite it silently**. Read it first, then ask the user whether to overwrite, or to keep the old one by renaming it to `HANDOFF-<YYYY-MM-DD>-<topic>.md`. Proceed only after they answer.

3. **Follow [references/template.md](references/template.md).** Keep every section; write `(none)` in empty ones, so the reader knows a topic was considered rather than forgotten.

4. **Record what the code cannot tell them:** dead ends and why they failed, rejected alternatives, constraints the user set, approvals already granted, and the commands that verify the state. This is the part worth the tokens.

5. **Index, don't copy.** Never restate specs, plans, ADRs, issues, commits, or diffs — reference them by path, commit hash, or URL. Durable project conventions belong in `AGENTS.md`, not here.

6. **Include suggested skills.** Name the skills the next agent should invoke, and at which step.

7. **Redact** API keys, passwords, tokens, and PII. Project names or hostnames that the handoff genuinely needs: list them and let the user choose to keep or redact.

8. **Tailor** the document to the argument when one is given.

9. **Report** the absolute path, one command to resume, and the fact that the file is untracked and will appear in `git status` (suggest `.gitignore` if they do not want to commit it). Then stop. Do not paste the document back.

## Load

1. Read `./HANDOFF.md` in the current working directory.

   If it does not exist, list any `./HANDOFF*.md` files and ask which one to load. If several could match, list them and ask — never guess.

2. Read it, then **run §7's verification commands before saying anything else.**

3. Compare branch, HEAD, and working tree against §1. **Report drift first and plainly** — a stale summary is worse than none.

4. Restate in your own words: goal, top priority, first step, and the dead ends to avoid. Ask for confirmation **before writing any file**.

5. **Leave the file alone.** Never delete, move, or rewrite the handoff on your own. When the work is finished, tell the user its path and let them decide whether to edit, move, archive, or delete it — they may still want to correct it by hand.

## Rules

- If the conversation is already long, warn that a save may be cut short by compaction — the detail it exists to preserve is exactly what compaction drops first.
- Do not invent state. Write `unknown` rather than guessing.
- Load mode is read-only until the user confirms.
- The handoff lives in the working directory and belongs to the user. Do not invent other locations, do not search the filesystem for it, and do not tidy it up.
