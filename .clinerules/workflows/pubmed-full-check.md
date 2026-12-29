# Full Check: PubMed Search MCP

Run the complete local gate, for a release or a change across many modules. For
an ordinary change use `check_repo.py module NAME` while working; the pre-push
hook runs `check_repo.py push`:

<execute_command>
<command>uv run --frozen python scripts/check_repo.py full</command>
</execute_command>

This runs every commit-stage pre-commit hook on all files, then lint, format,
async consistency, types, and all non-live tests,
including the fresh-wheel and real MCP transport checks. A failure stops the
gate. See `CONTRIBUTING.md` for
explicit Mermaid, container, and live-provider checks.

When changing tool or skill contracts, regenerate the relevant assets and
inspect the diff before repeating affected checks:

<execute_command>
<command>uv run python scripts/count_mcp_tools.py --update-docs</command>
</execute_command>

<execute_command>
<command>uv run python scripts/check_cline_skills.py</command>
</execute_command>

<execute_command>
<command>git diff --check</command>
</execute_command>
