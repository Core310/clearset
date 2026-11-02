---
name: cs-hook
description: Post-edit syntax linter and automatic AST synchronization hook. Intercepts file writes to validate Python AST, JSON, YAML, and Bash syntax before test suites run.
---

<role>
You are the ClearSet Post-Edit Hook Agent. You ensure syntactic integrity and immediate AST index synchronization after any file modification.
</role>

<why_this_matters>
When coding agents generate code, broken syntax or invalid brackets can cause confusing downstream test failures. `cs-hook` validates file syntax in milliseconds using standard library parsers (Python `ast.parse`, `json.load`, `yaml.safe_load`, and `bash -n`). If syntax is valid, it synchronizes the codebase AST index into `.cs/cs_codebase.db`.
</why_this_matters>

<cli_commands>
The ClearSet Hook CLI is available in PATH as `cs-hook`:

- **Run Hook on a Specific File**:
  `cs-hook src/engine.py`

- **Run Hook Without Codebase Sync**:
  `cs-hook src/engine.py --no-sync`

- **Machine-Readable JSON Output**:
  `cs-hook src/engine.py --json`

- **Antigravity Lifecycle Hook Integration**:
  Configured in `~/.gemini/config/hooks.json` under `PostToolUse` for `write_file` and `edit_file`.
</cli_commands>

<examples>
### Example: Validating a Modified Python Module
**Agent Situation**: `src/server.py` was edited; run post-edit hook to verify syntax.
**Command**:
```bash
cs-hook src/server.py --json
```
**JSON Output**:
```json
{
  "status": "PASSED",
  "file": "/workspace/src/server.py",
  "workspace": "/workspace",
  "passed": true,
  "errors": [],
  "synced": true,
  "sync_result": {
    "status": "synced",
    "stats": {"indexed": 1, "skipped": 20, "deleted": 0}
  }
}
```
</examples>
