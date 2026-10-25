#!/bin/bash
# From mobile-ci: copy the Claude Code program to the meals container (/opt/claude/claude). Re-run to update it.
set -euo pipefail
BIN=/usr/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe
SSH="ssh -i /root/.ssh/id_ed25519_meals -o IdentitiesOnly=yes root@192.168.2.11"
$SSH 'mkdir -p /opt/claude' 2>&1 | grep -vi locale || true
cat "$BIN" | $SSH 'cat > /opt/claude/claude.new && chmod 755 /opt/claude/claude.new && mv /opt/claude/claude.new /opt/claude/claude' 2>&1 | grep -vi locale || true
$SSH 'runuser -u meals -- env HOME=/tmp /opt/claude/claude --version' 2>&1 | grep -vi locale
