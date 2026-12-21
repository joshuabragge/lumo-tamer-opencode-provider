#!/usr/bin/env python3
"""Regenerate the `lumo-tamer` provider in OpenCode's config from a running lumo-tamer server.

Reads the model list that lumo-tamer advertises on its OpenAI-compatible
`/v1/models` endpoint (derived from `server.allowedModels` in lumo-tamer's
config.yaml), builds the provider block for OpenCode, preserves every other key
in opencode.jsonc, backs up the old file, and reports what changed. Safe to
re-run whenever lumo-tamer adds or retires a model tier.

The bearer token is NOT written into opencode.jsonc. The provider reads it from
the `LUMO_TAMER_API_KEY` environment variable, which the bundled launcher
(`run_lumo_tamer.sh`) fills from the macOS Keychain entry lumo-tamer itself
uses (`lumo-tamer` / `server-api-key`). Alternatively sync the key into
OpenCode's own credential store with `--sync-credential`.

Usage:
  update_lumo_opencode.py [--config PATH] [--base-url URL] [--api-key KEY]
                          [--default-model ID] [--schema auto|v1|v2]
                          [--sync-credential] [--dry-run] [--no-backup] [--quiet]

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

PROVIDER_ID = "lumo-tamer"
PROVIDER_NAME = "Lumo (local proxy)"
ENV_VAR = "LUMO_TAMER_API_KEY"
PACKAGE_V1 = "@ai-sdk/openai-compatible"
PACKAGE_V2 = "@opencode/ai/providers/openai-compatible"
KEYCHAIN_SERVICE = "lumo-tamer"
KEYCHAIN_ACCOUNT = "server-api-key"

# Real context window. Verified 2026-12-21: Lumo's upstream API rejected a
# request at exactly 524288 input tokens ("maximum context length is 524288"),
# i.e. 512k, much larger than the ~25k figure in lumo-tamer's docs/openclaw.md
# (which is OpenClaw example config, not a real limit).
CONTEXT_WINDOW = 524288
OUTPUT_TOKENS = 8000

# OpenCode triggers auto-compaction on limit.input. Keep input well inside the
# upstream window so compaction fires with margin instead of hitting the 512k
# cliff (an over-full request is rejected outright with a 400-class error).
INPUT_TOKENS = 262144  # half the window

# Terminal/agent tools require BOTH sides: lumo-tamer's `server.customTools.
# enabled: true` (its launcher script writes that) and `tool_call: true` here.
# With the server side off, tool definitions are silently dropped and the model
# answers that it has no shell tool.
TOOL_CALL = True

# Model ids advertised by lumo-tamer -> friendly name + whether Lumo 2.0 thinking
# mode applies (lumo/lumo-lite/lumo-max are Lumo 2.0 tiers; apertus-15 is legacy).
MODEL_META = {
    "lumo": ("Lumo", True),
    "lumo-lite": ("Lumo Lite", True),
    "lumo-max": ("Lumo Max", True),
    "apertus-15": ("Apertus 1.5", False),
}


# --------------------------------------------------------------------------- jsonc


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas while respecting strings."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = esc = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(c)
        i += 1
    s = "".join(out)
    res: list[str] = []
    in_str = esc = False
    for idx, c in enumerate(s):
        if in_str:
            res.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
            res.append(c)
            continue
        if c == ",":
            j = idx + 1
            while j < len(s) and s[j] in " \t\r\n":
                j += 1
            if j < len(s) and s[j] in "}]":
                continue
        res.append(c)
    return "".join(res)


def load_jsonc(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    if not raw.strip():
        return {}
    return json.loads(strip_jsonc(raw))


# --------------------------------------------------------------------------- secrets


# keytar (the native module lumo-tamer uses for the Keychain) already holds an
# ACL grant for these items; the `security` CLI does not, and blocks on a GUI
# prompt. So read through keytar via node, using the module resolved from the
# lumo-tamer checkout.
KEYTAR_JS = "node_modules/keytar/lib/keytar.js"


def _keytar_paths() -> list[str]:
    """Candidate keytar module paths: env override, then a lumo-tamer checkout."""
    paths: list[str] = []
    explicit = os.environ.get("KEYTAR_PATH")
    if explicit:
        paths.append(explicit)
    project = os.environ.get("LUMO_TAMER_DIR")
    if project:
        paths.append(os.path.join(os.path.expanduser(project), KEYTAR_JS))
    for base in ("~/Projects/lumo-tamer", "~/.local/share/lumo-tamer"):
        paths.append(os.path.join(os.path.expanduser(base), KEYTAR_JS))
    return paths


def keychain_get(service: str, account: str) -> str | None:
    """Read a generic password from the macOS Keychain via keytar."""
    for kt in _keytar_paths():
        if not os.path.exists(kt):
            continue
        script = (
            "import(process.argv[1]).then(async (m) => {"
            "  const k = m.default ?? m;"
            f"  const v = await k.getPassword({service!r}, {account!r});"
            "  process.stdout.write(v ?? '');"
            "}).catch(() => process.exit(1));"
        )
        try:
            out = subprocess.run(["node", "-e", script, kt],
                                 capture_output=True, text=True, timeout=20)
        except Exception:
            continue
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return None


def resolve_api_key(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    env = os.environ.get(ENV_VAR)
    if env:
        return env
    return keychain_get(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)


# --------------------------------------------------------------------------- server


def fetch_models(base_url: str, api_key: str | None, timeout: float = 5.0) -> tuple[list[str], str]:
    """Return (model ids, status line) from lumo-tamer's /v1/models endpoint."""
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(url)
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return [], "unauthorised (401) - is the API key the server's `server.apiKey`?"
        return [], f"HTTP {e.code} from {url}"
    except Exception as e:  # noqa: BLE001
        return [], f"NOT reachable at {url} - is `tamer server` running? ({e})"
    ids = [m.get("id") for m in body.get("data", []) if m.get("id")]
    return ids, f"up ({len(ids)} models)"


def health_status(base_url: str, timeout: float = 3.0) -> str:
    url = base_url.rstrip("/").rsplit("/v1", 1)[0] + "/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = json.loads(r.read().decode())
    except Exception as e:  # noqa: BLE001
        return f"NOT reachable ({e})"
    auth = body.get("auth") or {}
    if auth.get("available") is False:
        return "up, but no Proton session yet (run `tamer auth`)"
    return f"up, auth available={auth.get('available')}"


# --------------------------------------------------------------------------- render


def build_models(model_ids: list[str]) -> dict:
    models: dict = {}
    for mid in model_ids:
        title, reasoning = MODEL_META.get(mid, (mid, mid in ("lumo", "lumo-lite", "lumo-max")))
        entry = {
            "name": title,
            "attachment": True,
            "reasoning": reasoning,
            "tool_call": TOOL_CALL,
            "temperature": True,
            "limit": {
                "context": CONTEXT_WINDOW,
                "input": INPUT_TOKENS,
                "output": OUTPUT_TOKENS,
            },
            "modalities": {"input": ["text", "image"], "output": ["text"]},
        }
        if reasoning:
            # lumo-tamer maps low/medium/high all to thinking-on; `none` disables it.
            entry["variants"] = {
                "none": {"reasoningEffort": "none"},
                "high": {"reasoningEffort": "high"},
            }
        models[mid] = entry
    return models


def opencode_major_version() -> int | None:
    try:
        out = subprocess.run(["opencode", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        # "opencode v2.6.4" here: take the first dotted version anywhere in the line.
        m = re.search(r"(\d+)\.\d+", out)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def choose_schema(requested: str, cfg: dict) -> str:
    """Which provider key the installed opencode reads: `provider` (v1) or `providers` (v2).

    A block under the wrong key is silently ignored ("Provider not found"). The
    key already present in the file wins, because that is the one this install
    is demonstrably reading; otherwise fall back to the binary's major version
    (1.x -> v1, 2.x -> v2 - though 2.6.4 also still honours `provider`).
    """
    if requested in ("v1", "v2"):
        return requested
    if isinstance(cfg.get("provider"), dict) and "providers" not in cfg:
        return "v1"
    if isinstance(cfg.get("providers"), dict) and "provider" not in cfg:
        return "v2"
    major = opencode_major_version()
    if major is not None and major >= 2:
        return "v2"
    return "v1"


def render_v1(models: dict, base_url: str) -> dict:
    return {
        "npm": PACKAGE_V1,
        "name": PROVIDER_NAME,
        "env": [ENV_VAR],
        "options": {"baseURL": base_url},
        "models": models,
    }


def render_v2(models: dict, base_url: str) -> dict:
    converted = {}
    for mid, m in models.items():
        caps = {
            "tools": bool(m.get("tool_call")),
            "input": m["modalities"]["input"],
            "output": m["modalities"]["output"],
            "temperature": bool(m.get("temperature")),
        }
        if m.get("reasoning"):
            r = m.get("variants") or {}
            reasoning: dict = {"supported": True}
            if "none" in r:
                reasoning["toggle"] = True
            efforts = [k for k in r if k != "none"]
            if efforts:
                reasoning["effort"] = efforts
            caps["reasoning"] = reasoning
        converted[mid] = {"name": m["name"], "limit": m["limit"], "capabilities": caps}
    return {
        "name": PROVIDER_NAME,
        "env": [ENV_VAR],
        "package": PACKAGE_V2,
        "settings": {"baseURL": base_url},
        "models": converted,
    }


# --------------------------------------------------------------------------- credential


def sync_credential(api_key: str) -> int:
    """Import the bearer key into OpenCode's own credential store (2.x).

    OpenCode 2.x reads credentials from the `credential` table of
    ~/.local/share/opencode/opencode.db; `opencode auth import` takes the JSON
    shape produced by `opencode auth export`. Import skips an existing id, so
    a changed key needs the old row deleted first.
    """
    payload = [{
        "id": "cred_lumotamer0001",
        "integrationID": PROVIDER_ID,
        "label": PROVIDER_NAME,
        "active": True,
        "value": {"type": "key", "key": api_key},
    }]
    proc = subprocess.run(["opencode", "auth", "import"], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    return 0 if proc.returncode == 0 else 1


# --------------------------------------------------------------------------- diff


def diff_models(old: dict, new: dict) -> tuple[list[str], list[str], list[str]]:
    old_keys, new_keys = set(old), set(new)
    added = sorted(new_keys - old_keys)
    removed = sorted(old_keys - new_keys)
    changed = sorted(k for k in old_keys & new_keys if old[k] != new[k])
    return added, removed, changed


# --------------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.expanduser("~/.config/opencode/opencode.jsonc"))
    ap.add_argument("--base-url", default=os.environ.get("LUMO_TAMER_BASE_URL", "http://127.0.0.1:3003/v1"))
    ap.add_argument("--api-key", default=None, help="bearer token (default: $LUMO_TAMER_API_KEY, then Keychain)")
    ap.add_argument("--default-model", default=None, help="force the default `model` (bare Lumo model id)")
    ap.add_argument("--schema", choices=["auto", "v1", "v2"], default="auto",
                    help="provider schema: v1=`provider` (opencode 1.x), v2=`providers` (opencode 2.x)")
    ap.add_argument("--sync-credential", action="store_true",
                    help="also import the key into OpenCode's credential store (opencode auth import)")
    ap.add_argument("--dry-run", action="store_true", help="print the result, change nothing")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    base_url = args.base_url.rstrip("/")
    api_key = resolve_api_key(args.api_key)

    model_ids, status = fetch_models(base_url, api_key)
    if not model_ids:
        sys.exit(f"error: could not read models from {base_url}/models: {status}")

    models = build_models(model_ids)
    cfg_path = os.path.expanduser(args.config)
    cfg = load_jsonc(cfg_path) if os.path.exists(cfg_path) else {}
    schema = choose_schema(args.schema, cfg)
    section_key = "providers" if schema == "v2" else "provider"

    section = cfg.setdefault(section_key, {})
    if not isinstance(section, dict):
        sys.exit(f"error: `{section_key}` in {cfg_path} is not an object")
    old_provider = section.get(PROVIDER_ID) or {}
    old_models = old_provider.get("models") or {}

    other_key = "provider" if section_key == "providers" else "providers"
    other = cfg.get(other_key)
    if isinstance(other, dict) and PROVIDER_ID in other:
        other.pop(PROVIDER_ID)
        if not other:
            cfg.pop(other_key)

    section = cfg.get(section_key)
    if section is None:
        section = {}
        cfg[section_key] = section
    section[PROVIDER_ID] = render_v1(models, base_url) if schema == "v1" else render_v2(models, base_url)

    current_default = cfg.get("model")
    if args.default_model:
        cfg["model"] = f"{PROVIDER_ID}/{args.default_model}"
    elif not (isinstance(current_default, str) and current_default.startswith(f"{PROVIDER_ID}/")
              and current_default.split("/", 1)[1] in models):
        if not isinstance(current_default, str) or current_default.startswith(f"{PROVIDER_ID}/") or not current_default:
            if model_ids:
                cfg["model"] = f"{PROVIDER_ID}/{model_ids[0]}"

    added, removed, changed = diff_models(old_models, models)
    changed_config = cfg != (load_jsonc(cfg_path) if os.path.exists(cfg_path) else {})

    if not args.quiet:
        print(f"server      : {base_url}  ({status})")
        print(f"health      : {health_status(base_url)}")
        print(f"opencode    : {cfg_path} (schema {schema}, provider key `{section_key}`)")
        print(f"default     : {cfg.get('model')}")
        print()
        state = "changed" if (added or removed or changed or changed_config) else "unchanged"
        print(f"{state}: {len(models)} models (+{len(added)} added, -{len(removed)} removed, ~{len(changed)} updated)")
        for k in added:
            print(f"  + {k}")
        for k in removed:
            print(f"  - {k}")
        for k in changed:
            print(f"  ~ {k}")
        print()
        for mid, m in models.items():
            variants = ",".join(m.get("variants", {})) or "-"
            print(f"  {mid:16s} ctx {m['limit']['context']:>6}  in {m['limit']['input']:>6}  "
                  f"out {m['limit']['output']:>5}  variants {variants}")

    if args.dry_run:
        print("\n[dry run] nothing written")
        return 0

    if changed_config:
        if not args.no_backup and os.path.exists(cfg_path):
            stamp = time.strftime("%Y%m%d%H%M%S")
            backup = f"{cfg_path}.bak.{stamp}"
            shutil.copy2(cfg_path, backup)
            if not args.quiet:
                print(f"\nbackup: {backup}")
        os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
        tmp = cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        os.replace(tmp, cfg_path)
        print(f"wrote: {cfg_path}")

    if args.sync_credential:
        if not api_key:
            print("warning: no API key found, skipping --sync-credential")
        else:
            rc = sync_credential(api_key)
            print("credential: synced" if rc == 0 else "credential: import failed")

    print("verify: opencode models lumo-tamer   then   opencode run -m lumo-tamer/lumo 'say hi'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
