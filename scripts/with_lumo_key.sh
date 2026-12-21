#!/bin/bash
# Run any OpenCode command with LUMO_TAMER_API_KEY exported from the Keychain,
# so `opencode` can reach the `lumo-tamer` provider without the key in a file.
#
#   with_lumo_key.sh opencode run -m lumo-tamer/lumo "say hi"
set -euo pipefail

LUMO_TAMER_DIR="${LUMO_TAMER_DIR:-$HOME/Projects/lumo-tamer}"
KEYTAR="$LUMO_TAMER_DIR/node_modules/keytar/lib/keytar.js"

KEY=$(node -e "
import(process.argv[1]).then(async (m) => {
  const k = m.default ?? m;
  const v = await k.getPassword('lumo-tamer', 'server-api-key');
  process.stdout.write(v ?? '');
});" "$KEYTAR")

if [ -z "$KEY" ]; then
  echo "no 'lumo-tamer/server-api-key' in the Keychain" >&2
  exit 1
fi

export LUMO_TAMER_API_KEY="$KEY"
exec "$@"
