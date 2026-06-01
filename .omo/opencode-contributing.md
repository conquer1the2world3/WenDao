# OpenCode Contribution Reference

> Compiled from [CONTRIBUTING.md](https://github.com/anomalyco/opencode/blob/dev/CONTRIBUTING.md)
> and [PR template](https://github.com/anomalyco/opencode/blob/dev/.github/pull_request_template.md).
> Target branch: `dev`.

## Workflow

```
Issue → PR → Review → Merge
  ↑         ↓
  └─── Fixes #N ───┘
```

## Issue First Policy (REQUIRED)

**Every PR must reference an existing issue.** Open an issue first, then create a PR
that links it. PRs without a linked issue will be closed without review.

- Use `Fixes #123` or `Closes #123` in the PR body
- Small fixes need only a brief issue

## PR Template (REQUIRED, bot-enforced)

PR body MUST include these sections (2-hour window to fix or auto-closed):

```markdown
Closes #<issue-number>

### Type of change

- [x] Bug fix      (pick one)
- [ ] New feature
- [ ] Refactor / code improvement
- [ ] Documentation

### What does this PR do?

[Explain the issue, your fix, and why it works. Keep it short.]

### How did you verify your code works?

[What you tested, how to reproduce/confirm.]

### Screenshots / recordings

[UI changes only. N/A for logic changes.]

### Checklist

- [x] I have tested my changes locally
- [x] I have not included unrelated changes in this PR
```

> **No AI-generated walls of text.** Long AI descriptions will be ignored or closed.

## PR Title Format

Conventional commits:

```
feat:       new feature / functionality
fix:        bug fix
docs:       documentation / README
chore:      maintenance, deps
refactor:   code restructure, no behavior change
test:       adding/updating tests
```

Optional scope (package name):

```
feat(app):         app package
fix(desktop):      desktop package
chore(opencode):   opencode package
```

## Issue Requirements

Must use one of these templates:
- **Bug report** — description required
- **Feature request** — verification checkbox + description
- **Question** — question required

Blank issues are rejected. Auto-flagged issues get **2 hours** to fix or auto-close.

## Style Guide (preferences, not enforced)

- Keep logic in a single function; extract only for reuse/composition
- No unnecessary destructuring
- Avoid `else`
- Prefer `.catch(...)` over `try/catch`
- Prefer precise types over `any`
- Prefer `const` over `let` (immutable)
- Concise single-word identifiers
- Use Bun helpers (e.g. `Bun.file()`) when appropriate

## What Gets Merged

- Bug fixes
- Additional LSPs / formatters
- LLM performance improvements
- New provider support
- Environment-specific quirks
- Missing standard behavior
- Documentation improvements

**UI or core product features** require design review with core team first.

## Trust & Vouch System

- Vouched users = trusted contributors
- Denounced users = blocked (issues/PRs auto-closed)
- Unvouched users can still open issues and PRs normally
- Vouch management via comments: `vouch`, `denounce`, `unvouch`

## Development Setup

```bash
git clone https://github.com/anomalyco/opencode
cd opencode
bun install    # Requires Bun 1.3+
bun dev        # Dev server in packages/opencode
bun dev <dir>  # Run against specific directory
```

### Typecheck

```bash
cd packages/opencode
bun typecheck    # tsgo --noEmit
```

### SDK Generation

```bash
./script/generate.ts    # Regenerate SDK after API changes
```

## Key Packages

| Package | Path | Description |
|---------|------|-------------|
| opencode | `packages/opencode/` | Core logic & server |
| TUI | `packages/opencode/src/cli/cmd/tui/` | SolidJS + opentui |
| Web | `packages/app/` | Shared web UI (SolidJS) |
| Desktop | `packages/desktop/` | Electron wrapper |
| SDK | `packages/sdk/js/` | @opencode-ai/sdk |
