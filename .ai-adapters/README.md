# AI Adapter Configurations

> Tool-specific configurations that point your AI assistant to `AGENTS.md`.

## Cursor

Create `.cursor/rules/aief.mdc` with:
```
Always start every session by reading AGENTS.md at the project root.
```

## GitHub Copilot

Create `.github/copilot-instructions.md` with:
```
Always start every session by reading AGENTS.md at the project root.
```

## Claude Code

Claude Code reads `AGENTS.md` natively. No adapter needed.