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
import time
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


def settings(cfg: dict = None, endpoint: str = "chat/completions") -> dict:
    """Effective provider settings (url, key, headers, model...) after applying defaults.
    `cfg` defaults to the "llm" section; the embeddings client passes its own section and
    endpoint="embeddings"."""
    cfg = cfg or config.llm()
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
        raise ValueError(f"base_url is required for provider '{provider}'")
    if endpoint != "chat/completions":
        url = url[: -len("chat/completions")] + endpoint

    key = cfg.get("api_key") or ""
    key_env = cfg.get("api_key_env") or preset.get("key_env")
    if not key and key_env:
        key = os.environ.get(key_env, "")
    if not key and provider == "copilot":
        key = _copilot_cli_token()
    if not key and not preset.get("key_optional"):
        raise RuntimeError(f"No API key for provider '{provider}' — set ${key_env} "
                           f"(or api_key_env in agent_config.json)")

    return {
        "provider": provider,
        "url": url,
        "key": key,
        "headers": preset.get("headers", {}),
        "model": cfg.get("model", ""),
        "temperature": cfg.get("temperature", 0.2),
        "max_tokens": cfg.get("max_tokens", 3000),
        "timeout": cfg.get("timeout", 90),
    }


def post_json(s: dict, body: dict) -> dict:
    """POST an OpenAI-style request with the provider settings `s` and return the parsed reply."""
    headers = {"Content-Type": "application/json", "User-Agent": "automated-test-agent/1.0", **s["headers"]}
    if s["key"]:
        headers["Authorization"] = f"Bearer {s['key']}"
    data = json.dumps(body).encode()
    retries = int(os.environ.get("ATA_LLM_RETRIES", "4"))
    for attempt in range(retries + 1):
        req = urllib.request.Request(s["url"], data, headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=s["timeout"]) as r:
                raw = r.read().decode(errors="replace")
            break
        except urllib.error.HTTPError as e:
            # Back off and retry on rate limits / transient server errors
            if e.code in (429, 502, 503) and attempt < retries:
                wait = e.headers.get("Retry-After", "")
                time.sleep(min(int(wait), 300) if wait.isdigit() else 15 * 2 ** attempt)
                continue
            raise RuntimeError(f"{s['provider']} HTTP {e.code}: {e.read().decode()[:300]}") from e
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError(f"{s['provider']} returned an unexpected reply from {s['url']} "
                           f"(a proxy or firewall may be intercepting it): {raw[:200]!r}") from None


# Running totals for the current process (read by agent.py / the evaluation harness)
USAGE = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "prompt_chars": 0}


def reset_usage():
    for k in USAGE:
        USAGE[k] = 0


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
    result = post_json(s, body)
    usage = result.get("usage") or {} if isinstance(result, dict) else {}
    USAGE["calls"] += 1
    USAGE["prompt_chars"] += len(prompt) + len(system or "")
    USAGE["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
    USAGE["completion_tokens"] += int(usage.get("completion_tokens") or 0)
    try:
        return (result["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"LLM {s['provider']} reply has no message: {str(result)[:200]}") from None


def describe() -> str:
    cfg = config.llm()
    return f"{cfg['provider']} / {cfg['model']}"


if __name__ == "__main__":
    print(f"Provider: {describe()}")
    print(chat("Reply with the single word: pong"))
