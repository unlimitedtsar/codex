#!/usr/bin/env bash
set -euo pipefail

readonly server_exe="${SCF_LLAMA_SERVER_EXE:-$HOME/ai/llama.cpp/build/bin/llama-server}"
readonly launcher="${SCF_LLAMA_LAUNCHER:-$HOME/start_llama_ministral3_8b_Reasoning.sh}"
readonly env_file="${SCF_LLAMA_ENV_FILE:-$HOME/.config/codex-scf/local.env}"
readonly launch_log="${SCF_LLAMA_LAUNCH_LOG:-$HOME/llama_ministral_reasoning_launcher.log}"
readonly port="${SCF_LLAMA_PORT:-4321}"

mapfile -t pids < <(pgrep -f "^\./llama-server .*--port ${port}( |$)" || true)
if [ "${#pids[@]}" -gt 1 ]; then
    printf 'Expected at most one llama-server on port %s, found %s\n' \
        "$port" "${#pids[@]}" >&2
    exit 1
fi

old_pid="none"
if [ "${#pids[@]}" -eq 1 ]; then
    pid="${pids[0]}"
    old_pid="$pid"
    actual_exe="$(readlink -f "/proc/$pid/exe")"
    case "$actual_exe" in
        "$server_exe" | "$server_exe (deleted)") ;;
        *)
            printf 'Refusing to stop unexpected executable: %s\n' "$actual_exe" >&2
            exit 1
            ;;
    esac

    kill -TERM "$pid"
    for _ in $(seq 1 60); do
        if ! kill -0 "$pid" 2>/dev/null; then
            break
        fi
        sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
        printf 'llama-server PID %s did not stop after 30 seconds\n' "$pid" >&2
        exit 1
    fi
fi

setsid -f "$launcher" >>"$launch_log" 2>&1
. "$env_file"
for _ in $(seq 1 600); do
    if curl -fsS --max-time 5 \
        -H "Authorization: Bearer $CODEX_SCF_LOCAL_API_KEY" \
        "http://127.0.0.1:${port}/health" >/dev/null 2>&1
    then
        new_pid="$(pgrep -f "^\./llama-server .*--port ${port}( |$)" | head -n 1)"
        printf 'Started llama-server: old_pid=%s new_pid=%s\n' "$old_pid" "$new_pid"
        exit 0
    fi
    sleep 0.5
done

printf 'llama-server did not become healthy within 300 seconds\n' >&2
tail -n 80 "$launch_log" >&2 || true
exit 1
