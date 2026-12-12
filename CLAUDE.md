@AGENTS.md

## Claude Code specifics
- Role subagents (model fixed per role): `.claude/agents/`
  - `media-architect` (opus) - specs, decisions, merges, backlog upkeep
  - `media-auditor` (opus) - read-only audits on real/synthetic data, calibration
  - `media-gatekeeper` (opus) - security + privacy + release review of a PR
  - `media-implementer` (sonnet) - implements one backlog card with tests
  - `media-researcher` (sonnet) - "confront with existing projects" research for loops
  - `media-chores` (haiku) - mechanical tasks: sync shared files, catalogs, run tests
- Parallel work: one card per subagent, each in its own git worktree
  (`isolation: worktree`), cards in the same lane run sequentially (see the GitHub board https://github.com/users/romualdoag/projects/1).
- The orchestrating session routes cards by their `tier` field and never does tier-S
  work itself.
