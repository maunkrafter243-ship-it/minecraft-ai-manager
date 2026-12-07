#!/usr/bin/env bash
set -euo pipefail

if [[ $(id -u) != 0 ]]; then
    echo "Запустите установку с правами root." >&2
    exit 1
fi
cd -- "$(dirname -- "$0")"
target=/opt/ai-rcon-bot
apt-get update
apt-get install -y --no-install-recommends python3 python3-venv git curl ca-certificates build-essential cmake tzdata
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else "Требуется Python 3.13 или новее")'
if ! id aeronafftik >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/aeronafftik --shell /usr/sbin/nologin aeronafftik
fi
install -d -m 0755 "$target" "$target/models"
install -m 0644 config.py security.py minecraft_status.py rcon_client.py tickets.py llm_client.py mc_watcher.py bot.py requirements.txt "$target/"
if [[ ! -e $target/.env ]]; then
    install -m 0640 -o root -g aeronafftik .env.example "$target/.env"
fi
python3 -m venv "$target/venv"
"$target/venv/bin/python" -m pip install -r "$target/requirements.txt"
"$target/venv/bin/python" -m py_compile "$target"/*.py
if [[ ! -x $target/bin/llama-server ]]; then
    build=$(mktemp -d)
    trap 'rm -rf -- "$build"' EXIT
    git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "$build/src"
    cmake -S "$build/src" -B "$build/out" -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_CURL=OFF
    cmake --build "$build/out" --target llama-server --parallel 1
    install -d -m 0755 "$target/bin"
    install -m 0755 "$build/out/bin/llama-server" "$target/bin/"
    git -C "$build/src" rev-parse HEAD > "$target/bin/llama.cpp.commit"
fi
model="$target/models/Qwen3.5-2B-Q4_K_M.gguf"
if [[ ! -s $model ]]; then
    curl -fL --retry 3 -o "$model.part" \
        https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/main/Qwen3.5-2B-Q4_K_M.gguf
    chmod 0644 "$model.part"
    mv -- "$model.part" "$model"
fi
install -m 0644 aeronafftik-bot.service llama-aeronafftik.service /etc/systemd/system/
systemctl daemon-reload
printf '%s\n' 'Заполните /opt/ai-rcon-bot/.env и запустите сервисы по README.md.'
