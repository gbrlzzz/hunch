---
description: hunch feedback (hit|wrong|miss|quiet [min|off]|status)
allowed-tools: Bash(sh:*)
argument-hint: hit|wrong|miss|quiet|status [note]
disable-model-invocation: true
---
!`sh "${CLAUDE_PLUGIN_ROOT}/scripts/pyrun.sh" cli "${CLAUDE_PLUGIN_ROOT}/scripts/feedback.py" "${CLAUDE_PLUGIN_DATA}" $ARGUMENTS`

Reply with one short line in the user's language confirming the result above. Do nothing else.
