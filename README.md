# lumo-tamer-opencode-provider

An agent skill that wires [OpenCode](https://opencode.ai) to a local
[lumo-tamer](https://github.com/ZeroTricks/lumo-tamer) proxy (Proton Lumo as an
OpenAI-compatible API on `http://127.0.0.1:3003/v1`) as a provider called
`lumo-tamer`, and keeps it in sync as lumo-tamer adds or retires model tiers.

The bundled generator reads the live `/v1/models` endpoint and regenerates the
provider block, so the model IDs, limits and thinking variants never have to be
typed by hand. Secrets stay in the macOS Keychain.

## What's in here

```
lumo-tamer-opencode-provider/
├── SKILL.md                              # when/how to use it, mapping rules, gotchas
└── scripts/
    ├── update_lumo_opencode.py           # stdlib-only generator, safe to re-run
    ├── run_lumo_tamer.sh                 # start the server, key from the Keychain
    └── with_lumo_key.sh                  # run any command with LUMO_TAMER_API_KEY set
```

## Install

Copy (or symlink) the folder into a skills directory that your agent reads:

- `~/.claude/skills/lumo-tamer-opencode-provider/` — picked up by Claude Code, Maple and OpenCode
- `~/.config/opencode/skills/lumo-tamer-opencode-provider/` — OpenCode only

## Prerequisites

- [lumo-tamer](https://github.com/ZeroTricks/lumo-tamer) checked out and built at
  `~/Projects/lumo-tamer` (`npm install && npm run build`, then `npm link` for the
  `tamer` command), and `tamer auth` completed at least once so
  `sessions/vault.enc` exists.
- A `server.apiKey` in lumo-tamer's `config.yaml` (the bearer token OpenCode
  sends). The same value lives in the macOS Keychain under service
  `lumo-tamer`, account `server-api-key`, so the helper scripts can supply it
  without a file.
- [OpenCode](https://opencode.ai) on your `PATH`.
- Python 3 (standard library only) for the generator.

## Use

Start the server (it reads the key from the Keychain):

```bash
scripts/run_lumo_tamer.sh            # start (no-ops politely if already running)
scripts/run_lumo_tamer.sh --restart  # kill a stale instance first, then start
```

A second start with no flag detects the running server via the listen port and
exits without touching it — it never double-starts, which would otherwise fail
with EADDRINUSE *after* already rewriting config.yaml.

Then ask your agent to "update the Lumo models in OpenCode", or run the generator:

```bash
python3 scripts/update_lumo_opencode.py --dry-run
python3 scripts/update_lumo_opencode.py
opencode models | grep lumo-tamer
```

It rewrites only the `lumo-tamer` provider (and the default `model` if the old
one disappeared) in `~/.config/opencode/opencode.jsonc`, leaves every other key
alone, saves a timestamped backup first, and prints what changed plus the
resulting model table. Running it twice reports `unchanged`.

Run OpenCode against the provider with the key in the environment:

```bash
scripts/with_lumo_key.sh opencode run -m lumo-tamer/lumo "say hi"
scripts/with_lumo_key.sh opencode run -m "lumo-tamer/lumo-max#high" "say hi"
```

Or store the key once in OpenCode's own credential store so no env var is needed:

```bash
python3 scripts/update_lumo_opencode.py --sync-credential
opencode run -m lumo-tamer/lumo "say hi"
```

Options: `--config PATH`, `--base-url URL`, `--api-key KEY`, `--default-model ID`,
`--schema auto|v1|v2`, `--sync-credential`, `--dry-run`, `--no-backup`, `--quiet`.

## What ends up in opencode.jsonc

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "lumo-tamer": {
      "name": "Lumo (local proxy)",
      "npm": "@ai-sdk/openai-compatible",
      "env": ["LUMO_TAMER_API_KEY"],
      "options": { "baseURL": "http://127.0.0.1:3003/v1" },
      "models": {
        "lumo": {
          "name": "Lumo",
          "attachment": true,
          "reasoning": true,
          "tool_call": true,
          "temperature": true,
          "limit": { "context": 524288, "input": 262144, "output": 8000 },
          "modalities": { "input": ["text", "image"], "output": ["text"] },
          "variants": {
            "none": { "reasoningEffort": "none" },
            "high": { "reasoningEffort": "high" }
          }
        }
        // …lumo-lite, lumo-max, apertus-15 (no variants)
      }
    }
  }
}
```

Pick a thinking level in a run with `-m lumo-tamer/lumo-max#high`.

## Notes

- Terminal/agent tools need `server.customTools.enabled: true` in lumo-tamer's
  config (the launcher script sets it) plus a shell rule in OpenCode's
  `permissions` (unset actions default to `ask`). Both are covered by the
  scripts here; without the server flag, tool definitions are dropped silently.
- lumo-tamer does not report a per-model context window. The 524288 context /
  262144 input / 8000 output split was measured from Lumo's own upstream limit
  error ("maximum context length is 524288 tokens"); `limit.input` is set to
  half the window so OpenCode's auto-compaction fires well before the cliff
  (its own docs' 25000 figure is OpenClaw example config, not a real limit).
- OpenCode 2.6.4 reads the `provider` key (the pre-2.x name) even though its
  `debug config` prints `providers`. The generator detects which key the file
  already uses and writes there; `--schema v2` forces the `providers` form.
- This repo contains no credentials. The `server-api-key` and vault key live in
  the macOS Keychain; `config.yaml` (gitignored, mode 600) holds the same
  `server.apiKey` because lumo-tamer reads it from there.
- `SKILL.md` records the non-obvious details found while building this: the
  Keychain ACL gotcha with the `security` CLI, the env-vs-stored-credential
  rules, and the variant syntax.
