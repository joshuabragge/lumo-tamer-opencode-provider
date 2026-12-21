---
name: Lumo models in OpenCode
description: Wire OpenCode's `lumo-tamer` provider to the local lumo-tamer proxy (Proton Lumo as an OpenAI-compatible API) and keep the model list in sync. Use whenever the user mentions OpenCode with Lumo, the lumo-tamer provider, 127.0.0.1:3003 from OpenCode, a Lumo model missing from OpenCode, regenerating the lumo-tamer provider block, the lumo-tamer server API key or Keychain, or an error from OpenCode against lumo-tamer (401, "Provider not found: lumo-tamer", "Invalid API key", "model not found").
---

# OpenCode ↔ lumo-tamer (`lumo-tamer`)

## What exists

- [lumo-tamer](https://github.com/ZeroTricks/lumo-tamer) is a local proxy that talks to Proton Lumo with the same protocol as the web client and exposes an OpenAI-compatible API on `http://127.0.0.1:3003/v1`.
- OpenCode talks to it as an OpenAI-compatible provider with id `lumo-tamer`.
- Config: `~/.config/opencode/opencode.jsonc`, provider under the top-level `provider` key (this install is OpenCode 2.6.4, which still reads `provider`; the newer `providers` key works too but pick one).
- The provider block is generated from the live `/v1/models` endpoint, never typed by hand.
- Checkout: `~/Projects/lumo-tamer` (built, `tamer` on PATH via `npm link`).

## Secrets (macOS Keychain)

Two generic passwords under service `lumo-tamer`:

| account | what | who writes it |
|---|---|---|
| `vault-key` | 32-byte AES-256-GCM key for `sessions/vault.enc` | lumo-tamer itself, on first `tamer auth` (keytar) |
| `server-api-key` | bearer token for `/v1` | you, once (see below); equals `server.apiKey` in config.yaml |

`server-api-key` was generated and stored with keytar:

```bash
cd ~/Projects/lumo-tamer && node -e '
import("keytar").then(async (m) => {
  const k = m.default ?? m;
  let v = await k.getPassword("lumo-tamer","server-api-key");
  if (!v) { v = "lumo-" + (await import("crypto")).randomBytes(24).toString("base64url");
            await k.setPassword("lumo-tamer","server-api-key", v); }
  console.log("server-api-key len", v.length);
})'
```

`config.yaml` (gitignored, mode 600) holds the same `server.apiKey`; it is the only place the value is duplicated, because lumo-tamer reads it from config, not from a keychain entry.

Gotcha: the `security` CLI has **no ACL grant** for these items and `security find-generic-password -w` blocks on a GUI prompt. Always read them through keytar (the bundled scripts do), or grant access in Keychain Access once.

## Refresh the model list — the normal job

1. Make sure the server is up: `curl -s http://127.0.0.1:3003/health` → `{"status":"ok",...}`. Start it with `scripts/run_lumo_tamer.sh` (fills the key from the Keychain; a second start with no flag detects the running instance and no-ops instead of dying on EADDRINUSE — pass `--restart` to replace a stale one).
2. Run the generator:

   ```bash
   python3 ~/.claude/skills/lumo-tamer-opencode-provider/scripts/update_lumo_opencode.py
   ```

   It reads `/v1/models` (auth via `$LUMO_TAMER_API_KEY`, else the Keychain through keytar), rewrites only the `lumo-tamer` provider block, keeps every other key, backs up `opencode.jsonc` first, and prints added/removed/updated models plus the table. Flags: `--dry-run`, `--config PATH`, `--base-url URL`, `--api-key KEY`, `--default-model ID`, `--schema v1|v2`, `--sync-credential`, `--no-backup`, `--quiet`. Idempotent — a second run prints `unchanged`.
3. Confirm OpenCode parses it: `opencode models | grep lumo-tamer`. "Provider not found: lumo-tamer" means the block is under the wrong key (see Gotchas).
4. Live smoke test (spends a little quota): `opencode run -m lumo-tamer/lumo "say hi"`, and to prove thinking levels `opencode run -m "lumo-tamer/lumo-max#high" "say hi"`.

## Where the model list comes from

- `GET /v1/models` on the lumo-tamer server, authenticated with the bearer key. The server returns exactly `server.allowedModels` from `config.yaml` (defaults: `lumo`, `lumo-lite`, `lumo-max`, `apertus-15`).
- `lumo` = Proton auto-routes; `lumo-lite` / `lumo-max` = Lumo 2.0 tiers; `apertus-15` = legacy tier with no thinking mode.
- Thinking: lumo-tamer maps `reasoning_effort` `low`/`medium`/`high` all to thinking-on and `none` to off, so the provider exposes two variants: `none` and `high`.

## Mapping rules

| lumo-tamer value | OpenCode model field |
|---|---|
| model id | model key (`lumo`, `lumo-lite`, `lumo-max`, `apertus-15`) |
| friendly name | `name` |
| (no per-model context in the API) | `limit`: context 524288, input 262144, output 8000. The 512k window is verified from the upstream rejection message ("maximum context length is 524288"); input is deliberately set to half so OpenCode's auto-compaction fires with margin instead of riding the upstream cliff |
| Lumo 2.0 tier | `reasoning: true` + `variants: {none, high}` |
| `apertus-15` | `reasoning: false`, no variants |
| image input supported | `attachment: true`, `modalities.input: ["text","image"]` |
| tool calling | `tool_call: true` — but only works when the server runs with `server.customTools.enabled: true` (the bundled `run_lumo_tamer.sh` sets it; without it lumo-tamer drops the client's tool definitions and the model answers it has no tools) |

## Gotchas learned the hard way

- **Schema confusion on OpenCode 2.6.4.** `opencode debug config` reports the block under `providers` even when the file says `provider` — the file's `provider` key is what it actually reads. The generator therefore keeps the key the file already uses. A block placed only under `providers` shows no models.
- **`opencode --standalone`** avoids fighting the running background service for the managed port when you're scripting or testing.
- **Variant syntax** is `-m provider/model#variant` (`-m lumo-tamer/lumo-max#high`), not a `--variant` flag.
- **Auth.** The key is the lumo-tamer `server.apiKey`. Two working routes: (a) `LUMO_TAMER_API_KEY` in the environment of whatever launches OpenCode (the provider's `"env": ["LUMO_TAMER_API_KEY"]` is what makes that work; `launchctl setenv` covers GUI launches until reboot; `scripts/with_lumo_key.sh` fills it from the Keychain for one command); or (b) either `opencode auth login lumo-tamer --method key` interactively, or the bundled `--sync-credential` (imports `{"type":"key","key":...}` into the `credential` table via `opencode auth import`, id `cred_lumotamer0001`). A stored credential is what makes plain `opencode -m lumo-tamer/...` work with no env var.
- **Do not put `"apiKey": "{env:LUMO_TAMER_API_KEY}"` in `options`** — when the variable is unset it resolves to `""` and overrides a saved credential.
- **Server must be authenticated too.** `/health` says `auth.available: false` until `tamer auth` has run; OpenCode will get a 401 from Lumo until then. That is a lumo-tamer login, not an OpenCode problem.
- **Terminal commands need three things at once**: `tool_call: true` in the provider block (the generator sets it), `server.customTools.enabled: true` in lumo-tamer's config (the launcher script writes it), and an OpenCode `permissions` rule for `shell` (unset, the default is `ask`; e.g. `{ "action": "shell", "resource": "git status *", "effect": "allow" }` allows safe git inspection). Verified end-to-end against real Lumo: `opencode run -m lumo-tamer/lumo "run echo hi"` executes through OpenCode's shell tool.
- **Context limits: use the real 512k window, not the docs.** lumo-tamer's `docs/openclaw.md` advertises contextWindow 25000 — that is OpenClaw example config, not Lumo's limit. OpenCode only compacts on `limit.input`, so an over-generous input limit means sessions ride all the way to the upstream rejection: `This model's maximum context length is 524288 tokens... prompt contains at least 524289` — which is how the real window was measured. Setting input to half the window (262144) makes compaction fire early with margin.
- **`apertus-15` never gets variants** — it is the legacy tier and ignores `reasoning_effort`.
- **`--sync-credential` re-import skips an existing id**, so if the key changes delete the old row first:
  `sqlite3 ~/.local/share/opencode/opencode.db "delete from credential where integration_id='lumo-tamer'"`.

## Appendix: v2 schema (OpenCode 2.x `providers`)

If a future OpenCode only reads `providers`, `--schema v2` writes:

```
providers.lumo-tamer = {
  name, env: ["LUMO_TAMER_API_KEY"],
  package: "@opencode/ai/providers/openai-compatible",
  settings: { baseURL },
  models.<id> = { name, limit,
                  capabilities: { tools, input, output, temperature,
                                  reasoning: { supported, toggle?, effort?[] } } }
}
```

`toggle: true` is the v1 `none` variant; `effort` lists the remaining variant ids. Verified against OpenCode 2.6.4's `debug config`, but the real install here uses the `provider` form.
