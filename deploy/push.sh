#!/bin/bash
# From mobile-ci: copy the source to the meals container and (re)deploy.   deploy/push.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
SSH="ssh -i /root/.ssh/id_ed25519_meals -o IdentitiesOnly=yes root@192.168.2.11"
( cd "$SRC" && tar --exclude=.venv --exclude=__pycache__ --exclude=data --exclude=tests --exclude=.pytest_cache -czf - app web deploy requirements.txt ) \
  | $SSH 'rm -rf /root/meals-src && mkdir -p /root/meals-src && tar -xzf - -C /root/meals-src && bash /root/meals-src/deploy/install.sh' 2>&1 | grep -v -i locale
