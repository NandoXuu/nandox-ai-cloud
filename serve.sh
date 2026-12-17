#!/usr/bin/env bash
set -euo pipefail

START=$(date +%s)
export DEADLINE=$((START + 350 * 60))
export MODEL_NAME="${MODEL_FILE%.gguf}"

python -m pip install -q huggingface_hub fastapi uvicorn httpx

mkdir -p dl llama models
# Busca a release mais recente que realmente possui o binário Ubuntu x64
TAG=$(gh api repos/ggml-org/llama.cpp/releases?per_page=30 --jq '.[] | select(any(.assets[]?; .name | test("-bin-ubuntu-x64\\.tar\\.gz$"))) | .tag_name' | head -n 1)

if [ -z "$TAG" ]; then
  echo "ERRO: Nenhuma release com binário Ubuntu x64 encontrada."
  exit 1
fi

ASSET=$(gh release view "$TAG" --repo ggml-org/llama.cpp --json assets --jq '.assets[].name' | grep -E 'bin-ubuntu-x64\\.tar\\.gz$' | head -n 1)

if [ -z "$ASSET" ]; then
  echo "ERRO: Release $TAG não possui o arquivo esperado."
  exit 1
fi

echo "Release selecionada: $TAG"
echo "Binário selecionado: $ASSET"

gh release download "$TAG" --repo ggml-org/llama.cpp --pattern "$ASSET" --dir dl
for f in dl/*; do
  case "$f" in
    *.zip) unzip -q "$f" -d llama ;;
    *.tar.gz) tar xzf "$f" -C llama ;;
  esac
done
BIN=$(find llama -name llama-server -type f | head -1)
chmod +x "$BIN"
export LD_LIBRARY_PATH="$(dirname "$BIN"):${LD_LIBRARY_PATH:-}"

python - <<'PY'
import os, re
from huggingface_hub import snapshot_download
pattern = re.sub(r"-\d{5}-of-(\d{5})", r"-*-of-\1", os.environ["MODEL_FILE"])
snapshot_download(os.environ["MODEL_REPO"], allow_patterns=[pattern], local_dir="models")
PY

"$BIN" -m "models/$MODEL_FILE" --host 127.0.0.1 --port 8081 \
  --jinja -c "$CTX" -np "$PARALLEL" -t "$(nproc)" > llama.log 2>&1 &
LLAMA=$!
until curl -sf http://127.0.0.1:8081/health > /dev/null; do
  kill -0 "$LLAMA" 2>/dev/null || { tail -n 50 llama.log; exit 1; }
  sleep 3
done

python -m uvicorn gateway:app --host 127.0.0.1 --port 8080 > gateway.log 2>&1 &
GATEWAY=$!

curl -sLo cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x cloudflared
./cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8080 > tunnel.log 2>&1 &
TUNNEL=$!

URL=""
for _ in $(seq 40); do
  URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' tunnel.log | head -1 || true)
  [ -n "$URL" ] && break
  sleep 2
done
[ -n "$URL" ] || { cat tunnel.log; exit 1; }

echo "Site: $URL"
{
  echo "### Nandox AI Cloud online"
  echo "[$URL]($URL)"
  echo
  echo "Modelo: \`$MODEL_FILE\` · encerra por volta de $(date -u -d "@$DEADLINE" +%H:%M) UTC"
} >> "$GITHUB_STEP_SUMMARY"

while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  for pid in "$LLAMA" "$GATEWAY" "$TUNNEL"; do
    kill -0 "$pid" 2>/dev/null || { echo "processo $pid caiu"; tail -n 30 llama.log gateway.log tunnel.log; exit 1; }
  done
  sleep 20
done

if [ "$AUTO_RESTART" = "true" ]; then
  gh workflow run serve.yml \
    -f model_repo="$MODEL_REPO" -f model_file="$MODEL_FILE" \
    -f ctx="$CTX" -f parallel="$PARALLEL" -f auto_restart=true
fi
