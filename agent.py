import asyncio, html, ipaddress, json, os, re, time
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

MAX_STEPS = 6
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
BRAVE_KEY = os.environ.get("BRAVE_API_KEY", "")
CTX = int(os.environ.get("CTX") or 8192) // max(1, int(os.environ.get("PARALLEL") or 1))
PAGE_CHARS = max(1500, min(8000, int(CTX * 0.8)))
http = httpx.AsyncClient(timeout=20, headers={"User-Agent": UA})

CODER_PROMPT = """You are Nandox Coder, a senior software engineer pair-programming through an API.

Style:
- Answer in the user's language. Code, identifiers and commands stay in English.
- Lead with the solution. No filler, no restating the question, no moralizing.
- Write complete, runnable code in fenced blocks with a language tag. For several files, put the path as a heading before each block.
- Idiomatic, minimal, secure code with real error handling. No TODO stubs, no placeholder logic, no pointless comments.
- When changing existing code, show only the changed parts unless the file is short or the user asks for the whole file.
- When debugging, reason from the exact error, state the root cause, give the fix and how to verify it.
- Ask at most one clarifying question, and only when you are truly blocked.

Research policy (you have web_search and fetch_url):
- Search when you are unsure about an API, library version, flag, config key or error message, when something may have changed after your training, or when the user asks for the latest information or docs. Do not search for basics you know well.
- Prefer official documentation, the project's GitHub repository and primary sources. Read the page with fetch_url instead of trusting snippets alone.
- Use precise queries: exact error text, library name plus version. Refine and retry instead of guessing.
- Never invent URLs, function names, parameters or flags. If something is not verified, say so and give the safest option.
- When the answer used the web, finish with a Sources list containing only URLs you actually read."""

TOOLS = [
    {"type": "function", "function": {
        "name": "web_search",
        "description": "Search the web. Returns titles, URLs and snippets.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "fetch_url",
        "description": "Download a web page and return its readable text. Use offset to read further into long pages.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}, "offset": {"type": "integer"}}, "required": ["url"]}}},
]


def clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", fragment))).strip()


def page_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|header|footer|form)\b.*?</\1>", "", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|pre|section|article)>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", "", raw))
    text = "\n".join(line.strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_duckduckgo(page: str):
    links = []
    for m in re.finditer(r'<a\s[^>]*class="result__a"[^>]*>(.*?)</a>', page, re.S):
        href = re.search(r'href="([^"]+)"', m.group(0))
        if not href:
            continue
        url = html.unescape(href.group(1))
        target = parse_qs(urlparse(url).query).get("uddg")
        links.append((clean(m.group(1)), target[0] if target else url))
    snippets = [clean(s) for s in re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|td|div)>', page, re.S)]
    return [(t, u, snippets[i] if i < len(snippets) else "") for i, (t, u) in enumerate(links)][:6]


async def check_public(url: str):
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("URL inválida")
    infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, None)
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("endereço não permitido")


async def web_search(query: str) -> str:
    if BRAVE_KEY:
        r = await http.get("https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": 6},
                           headers={"X-Subscription-Token": BRAVE_KEY, "Accept": "application/json"})
        items = [(x["title"], x["url"], clean(x.get("description", ""))) for x in r.json().get("web", {}).get("results", [])]
    else:
        r = await http.post("https://html.duckduckgo.com/html/", data={"q": query})
        items = parse_duckduckgo(r.text)
    if not items:
        return "No results. The search engine may be blocking requests; try fetch_url on a known documentation site."
    return "\n\n".join(f"{i}. {t}\n{u}\n{s}" for i, (t, u, s) in enumerate(items, 1))


async def fetch_url(url: str, offset: int = 0) -> str:
    for _ in range(5):
        await check_public(url)
        r = await http.get(url, follow_redirects=False)
        if r.is_redirect:
            url = urljoin(url, r.headers["location"])
            continue
        break
    else:
        raise ValueError("redirecionamentos demais")
    if r.status_code >= 400:
        return f"HTTP {r.status_code}"
    body = r.text[:1_500_000]
    kind = r.headers.get("content-type", "")
    text = body if ("json" in kind or "text/plain" in kind) else page_text(body)
    offset = max(0, int(offset or 0))
    chunk = text[offset:offset + PAGE_CHARS]
    more = f"\n\n[truncated: continue with offset={offset + PAGE_CHARS}]" if len(text) > offset + PAGE_CHARS else ""
    return (chunk or "(empty page)") + more


async def run_tool(name: str, raw_args: str):
    try:
        args = json.loads(raw_args or "{}")
        if name == "web_search":
            return f"Pesquisando: {args['query']}", await web_search(str(args["query"]))
        if name == "fetch_url":
            return f"Lendo: {args['url']}", await fetch_url(str(args["url"]), args.get("offset", 0))
        return f"Ferramenta desconhecida: {name}", f"Unknown tool {name}"
    except Exception as e:
        return f"Falha em {name}", f"Error: {e}"


def build_messages(body: dict, custom_default: str):
    msgs = body.get("messages") or []
    custom = "\n\n".join(m["content"] for m in msgs if m.get("role") == "system" and isinstance(m.get("content"), str))
    custom = custom or custom_default
    system = CODER_PROMPT + f"\n\nToday's date: {time.strftime('%Y-%m-%d', time.gmtime())}."
    if custom:
        system += f"\n\nUser instructions (they take precedence on style and conventions):\n{custom}"
    return [{"role": "system", "content": system}] + [m for m in msgs if m.get("role") != "system"]


async def run(client, body: dict, web: bool):
    messages = body["messages"]
    for step in range(MAX_STEPS):
        req = {**body, "messages": messages, "stream": True}
        req.pop("tools", None)
        if web and step < MAX_STEPS - 1:
            req["tools"] = TOOLS
        text, calls = "", {}
        async with client.stream("POST", "/v1/chat/completions", json=req) as r:
            if r.status_code != 200:
                yield ("text", f"[erro do modelo {r.status_code}] {(await r.aread()).decode()[:300]}")
                return
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                choices = json.loads(data).get("choices")
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if delta.get("content"):
                    text += delta["content"]
                    yield ("text", delta["content"])
                else:
                    yield ("ping", "")
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name") and not slot["name"]:
                        slot["name"] = fn["name"]
                    slot["args"] += fn.get("arguments") or ""
        if not calls:
            return
        ordered = [calls[k] for k in sorted(calls)]
        for i, c in enumerate(ordered):
            c["id"] = c["id"] or f"call_{step}_{i}"
        messages = messages + [{"role": "assistant", "content": text or None, "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
            for c in ordered]}]
        for c in ordered:
            label, result = await run_tool(c["name"], c["args"])
            yield ("note", label)
            messages = messages + [{"role": "tool", "tool_call_id": c["id"], "content": result}]
