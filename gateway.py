import base64, hashlib, hmac, json, os, secrets, time
from collections import defaultdict, deque

import httpx
import agent
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

ADMIN = os.environ["ADMIN_TOKEN"]
UPSTREAM = os.environ.get("UPSTREAM", "http://127.0.0.1:8081")
DEADLINE = float(os.environ.get("DEADLINE", "0"))
MODEL = os.environ.get("MODEL_NAME", "qwen")
SIGN = hmac.new(ADMIN.encode(), b"ndx-keys", hashlib.sha256).digest()

SAMPLING = {
    "temperature": float, "top_p": float, "top_k": int, "min_p": float, "typical_p": float,
    "repeat_penalty": float, "repeat_last_n": int, "presence_penalty": float,
    "frequency_penalty": float, "max_tokens": int, "seed": int, "mirostat": int,
    "mirostat_tau": float, "mirostat_eta": float,
}
defaults = {"system_prompt": "", "params": {}, "web": True}
hits = defaultdict(deque)
started = time.time()

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
client = httpx.AsyncClient(base_url=UPSTREAM, timeout=None)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def sign(body: str) -> str:
    return hmac.new(SIGN, body.encode(), hashlib.sha256).hexdigest()[:32]


def make_key(name, perm, rpm, days):
    info = {"i": secrets.token_hex(4), "n": name[:40], "p": perm, "r": rpm,
            "e": int(time.time() + days * 86400) if days else 0}
    body = b64(json.dumps(info, separators=(",", ":")).encode())
    return f"ndx_{body}.{sign(body)}"


def read_key(key):
    try:
        body, sig = key.removeprefix("ndx_").rsplit(".", 1)
        if not hmac.compare_digest(sig, sign(body)):
            return None
        info = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None
    if info["e"] and info["e"] < time.time():
        return None
    return info


def need_admin(request: Request):
    token = request.headers.get("x-admin-token", "")
    if not hmac.compare_digest(token, ADMIN):
        raise HTTPException(401, "token de administrador inválido")


def need_key(request: Request):
    auth = request.headers.get("authorization", "")
    key = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
    info = read_key(key)
    if not info:
        raise HTTPException(401, "chave de API inválida ou expirada")
    window = hits[info["i"]]
    now = time.time()
    while window and window[0] < now - 60:
        window.popleft()
    if len(window) >= info["r"]:
        raise HTTPException(429, "limite de requisições por minuto atingido",
                            headers={"Retry-After": str(int(60 - (now - window[0])) + 1)})
    window.append(now)
    return info


@app.get("/api/status")
async def status():
    try:
        ok = (await client.get("/health", timeout=3)).status_code == 200
    except httpx.HTTPError:
        ok = False
    left = max(0, int(DEADLINE - time.time())) if DEADLINE else None
    return {"online": ok, "model": MODEL, "seconds_left": left, "uptime": int(time.time() - started)}


@app.get("/admin/check")
async def check(request: Request):
    need_admin(request)
    return {"ok": True}


@app.get("/admin/defaults")
async def get_defaults(request: Request):
    need_admin(request)
    return {**defaults, "coder_prompt": agent.CODER_PROMPT}


@app.put("/admin/defaults")
async def put_defaults(request: Request):
    need_admin(request)
    data = await request.json()
    params = {}
    for name, cast in SAMPLING.items():
        value = (data.get("params") or {}).get(name)
        if value not in (None, ""):
            try:
                params[name] = cast(value)
            except (TypeError, ValueError):
                raise HTTPException(400, f"valor inválido em {name}")
    stop = (data.get("params") or {}).get("stop")
    if isinstance(stop, list) and stop:
        params["stop"] = [str(s) for s in stop][:4]
    defaults["system_prompt"] = str(data.get("system_prompt") or "")
    defaults["params"] = params
    defaults["web"] = bool(data.get("web", True))
    return defaults


@app.post("/admin/keys")
async def new_key(request: Request):
    need_admin(request)
    data = await request.json()
    perm = data.get("permissions") if data.get("permissions") in ("chat", "read") else "chat"
    rpm = max(1, min(int(data.get("limit", 60)), 10000))
    days = {"never": 0, "1d": 1, "7d": 7, "30d": 30}.get(data.get("expiry", "never"), 0)
    key = make_key(str(data.get("name") or "Minha chave"), perm, rpm, days)
    return {"key": key, "info": read_key(key)}


def apply_defaults(body: dict, chat: bool):
    for name, value in defaults["params"].items():
        body.setdefault(name, value)
    prompt = defaults["system_prompt"]
    if chat and prompt and not any(m.get("role") == "system" for m in body.get("messages", [])):
        body["messages"] = [{"role": "system", "content": prompt}] + body.get("messages", [])
    return body


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def coder(body: dict):
    web = bool(body.pop("web_search", defaults["web"]))
    stream = bool(body.get("stream"))
    for name, value in defaults["params"].items():
        body.setdefault(name, value)
    body.setdefault("temperature", 0.2)
    body["messages"] = agent.build_messages(body, defaults["system_prompt"])
    body["model"] = MODEL
    cid, created = "chatcmpl-" + secrets.token_hex(8), int(time.time())

    def chunk(delta, finish=None):
        return {"id": cid, "object": "chat.completion.chunk", "created": created, "model": "coder",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    if stream:
        async def events():
            yield sse(chunk({"role": "assistant", "content": ""}))
            async for kind, value in agent.run(client, body, web):
                if kind == "text":
                    yield sse(chunk({"content": value}))
                elif kind == "note":
                    yield sse(chunk({"content": f"\n\n> {value}\n\n"}))
                else:
                    yield ": ping\n\n"
            yield sse(chunk({}, "stop"))
            yield "data: [DONE]\n\n"
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    text, log = "", []
    async for kind, value in agent.run(client, body, web):
        if kind == "text":
            text += value
        elif kind == "note":
            log.append(value)
    return JSONResponse({"id": cid, "object": "chat.completion", "created": created, "model": "coder",
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                      "finish_reason": "stop"}], "tool_log": log})


@app.api_route("/v1/{path:path}", methods=["GET", "POST"])
async def proxy(path: str, request: Request):
    info = need_key(request)
    if info["p"] == "read" and not (request.method == "GET" and path == "models"):
        raise HTTPException(403, "esta chave só tem permissão de leitura")
    if request.method == "GET" and path == "models":
        return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "nandox"},
                                           {"id": "coder", "object": "model", "owned_by": "nandox"}]}
    content = None
    stream = False
    if request.method == "POST":
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise HTTPException(400, "JSON inválido")
        if path == "chat/completions" and body.get("model") == "coder":
            return await coder(body)
        if path in ("chat/completions", "completions"):
            body = apply_defaults(body, path == "chat/completions")
        stream = bool(body.get("stream"))
        content = json.dumps(body)
    req = client.build_request(request.method, f"/v1/{path}", content=content,
                               headers={"content-type": "application/json"})
    try:
        upstream = await client.send(req, stream=True)
    except httpx.HTTPError:
        raise HTTPException(503, "modelo indisponível")
    if stream:
        return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                                 media_type="text/event-stream", background=None,
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    data = await upstream.aread()
    await upstream.aclose()
    return Response(data, status_code=upstream.status_code, media_type="application/json")


app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "web"), html=True))
