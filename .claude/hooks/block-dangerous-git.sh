#!/bin/bash
# PreToolUse hook: blocks destructive git commands. Dev agents may push their own branches;
# pushes to main are blocked here and by branch protection on GitHub.

INPUT=$(cat)
COMMAND=$(echo "$INPUT" | jq -r '.tool_input.command')

DANGEROUS_PATTERNS=(
  "push --force"
  "push -f"
  "--force-with-lease"
  "git push[^|;&]*[ :+]main([ ;&|]|$)"
  "reset --hard"
  "git clean -f"
  "git branch -D"
  "git checkout \."
  "git restore \."
)

for pattern in "${DANGEROUS_PATTERNS[@]}"; do
  if echo "$COMMAND" | grep -qE -- "$pattern"; then
    echo "BLOCKED: '$COMMAND' matches dangerous pattern '$pattern'. The user has prevented you from doing this." >&2
    exit 2
  fi
done

exit 0
