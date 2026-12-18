# Handoff: <topic>

> Directory: <absolute path> · Written: <YYYY-MM-DD HH:MM> · Branch: <branch> @ <short HEAD> · Source session: <session id or unknown>

## 0. 接收方协议 / Protocol for the receiving agent

Read this section first. Then, before writing any file or proposing a plan:

1. Run §7 and compare the result with §1.
2. Any difference → report the drift first, then ask how to proceed.
3. Restate the goal, the top priority, the first step, and the dead ends to avoid.
4. Wait for the user's confirmation.

## 1. 快照 / Snapshot

- Branch:
- HEAD:
- Working tree: clean | <N> uncommitted files (list them)
- Latest commit:
- Upstream / PR:

## 2. 目标与验收 / Goal and acceptance

What "done" looks like, in observable terms.

## 3. 已完成 / Done

- <item> — <evidence: commit, test, command output>

## 4. 进行中 / In progress

- [ ] <item> — where it stands, what remains, what blocks it

## 5. 死路 / Dead ends

Approaches already tried that failed, and why. Do not retry without new information.

- <approach> — failed because <reason>

## 6. 下一步 / Next actions

1. <first action, concrete enough to start without asking>
2.

## 7. 校验命令 / Verification

Commands that prove the recorded state is still true.

```sh
git status --short
git log -1 --oneline
```

## 8. 关键文件 / Key files

- `path:line` — why it matters for the next step

## 9. 决策与约束 / Decisions and constraints

- Decision: <what> — <rationale; alternatives rejected and why>
- Constraint from the user: "<quoted verbatim>"

## 10. 未决问题 / Open questions

- <question> — <why it cannot be answered from the repo>

## 11. 相关工件 / Artifacts

Paths, commit hashes, issue/PR URLs. Reference them; do not copy their contents.

- <path or URL> — <what it holds>

## 12. 建议使用的 skills / Suggested skills

- `skill-id` — why, and at which step
