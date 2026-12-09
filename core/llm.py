#!/usr/bin/env python3
"""
llm.py — The single place where the agent talks to a large language model.

Switch provider by editing the "llm" section of agent_config.json:

  "llm": { "provider": "copilot",       "model": "gpt-4o" }
  "llm": { "provider": "github_models", "model": "openai/gpt-4o" }          # GITHUB_TOKEN
  "llm": { "provider": "openai",        "model": "gpt-4o-mini" }            # OPENAI_API_KEY
  "llm": { "provider": "gemini",        "model": "gemini-2.0-flash" }       # GEMINI_API_KEY
  "llm": { "provider": "ollama",        "model": "llama3.1" }               # local, no key
  "llm": { "provider": "openai_compatible", "base_url": "https://host/v1",
           "model": "...", "api_key_env": "MY_KEY" }

Optional keys: api_key (literal, not recommended), api_key_env (env var name),
base_url, temperature, max_tokens, timeout.
Every provider uses the OpenAI-style /chat/completions request format.
"""
import json
import os
import urllib.error
import urllib.request

from core import config

PROVIDERS = {
    "copilot": {
        "url": "https://api.githubcopilot.com/chat/completions",
        "key_env": "COPILOT_TOKEN",
        "headers": {"Editor-Version": "vscode/1.85.0", "Copilot-Integration-Id": "vscode-chat"},
    },
    "github_models": {
        "url": "https://models.github.ai/inference/chat/completions",
        "key_env": "GITHUB_TOKEN",
    },
    "openai": {"url": "https://api.openai.com/v1/chat/completions", "key_env": "OPENAI_API_KEY"},
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GEMINI_API_KEY",
    },
    "ollama": {"url": "http://localhost:11434/v1/chat/completions", "key_env": None, "key_optional": True},
    "openai_compatible": {"url": None, "key_env": "LLM_API_KEY", "key_optional": True},
}


def _copilot_cli_token() -> str:
    path = os.path.expanduser("~/.copilot/config.json")
    if not os.path.exists(path):
        return ""
    with open(path) as f:
        cfg = json.loads("".join(l for l in f if not l.strip().startswith("//")))
    tokens = [t for t in cfg.get("copilotTokens", {}).values() if isinstance(t, str)]
    # Newer Copilot CLI versions keep the OAuth token under authTokens["<host>:<login>"]["token"]
    auth = cfg.get("authTokens", {})
    login = (cfg.get("lastLoggedInUser") or {}).get("login", "")
    ordered = sorted(auth.items(), key=lambda kv: not kv[0].endswith(f":{login}"))
    tokens += [v.get("token") for _, v in ordered if isinstance(v, dict) and v.get("token")]
    return tokens[0] if tokens else ""


def settings() -> dict:
    """Effective provider settings (url, key, headers, model...) after applying defaults."""
    cfg = config.llm()
    provider = cfg["provider"]
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown llm.provider '{provider}'. Choose one of: {', '.join(PROVIDERS)}")
    preset = PROVIDERS[provider]

    url = preset["url"]
    if cfg.get("base_url"):
        url = cfg["base_url"].rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
    if not url:
        raise ValueError(f"llm.base_url is required for provider '{provider}'")

    key = cfg.get("api_key") or ""
    key_env = cfg.get("api_key_env") or preset.get("key_env")
    if not key and key_env:
        key = os.environ.get(key_env, "")
    if not key and provider == "copilot":
        key = _copilot_cli_token()
    if not key and not preset.get("key_optional"):
        raise RuntimeError(f"No API key for llm provider '{provider}' — set ${key_env} "
                           f"(or llm.api_key_env in agent_config.json)")

    return {
        "provider": provider,
        "url": url,
        "key": key,
        "headers": preset.get("headers", {}),
        "model": cfg["model"],
        "temperature": cfg.get("temperature", 0.2),
        "max_tokens": cfg.get("max_tokens", 3000),
        "timeout": cfg.get("timeout", 90),
    }


def chat(prompt: str, system: str = None, max_tokens: int = None) -> str:
    """Send one prompt and return the assistant's reply text."""
    s = settings()
    messages = [{"role": "system", "content": system}] if system else []
    messages.append({"role": "user", "content": prompt})
    body = {
        "model": s["model"],
        "messages": messages,
        "temperature": s["temperature"],
        "max_tokens": max_tokens or s["max_tokens"],
    }
    headers = {"Content-Type": "application/json", "User-Agent": "automated-test-agent/1.0", **s["headers"]}
    if s["key"]:
        headers["Authorization"] = f"Bearer {s['key']}"

    req = urllib.request.Request(s["url"], json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=s["timeout"]) as r:
            raw = r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"LLM {s['provider']} HTTP {e.code}: {e.read().decode()[:300]}") from e
    try:
        return (json.loads(raw)["choices"][0]["message"]["content"] or "").strip()
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError(f"LLM {s['provider']} returned an unexpected reply from {s['url']} "
                           f"(a proxy or firewall may be intercepting it): {raw[:200]!r}") from None


def describe() -> str:
    cfg = config.llm()
    return f"{cfg['provider']} / {cfg['model']}"


if __name__ == "__main__":
    print(f"Provider: {describe()}")
    print(chat("Reply with the single word: pong"))
