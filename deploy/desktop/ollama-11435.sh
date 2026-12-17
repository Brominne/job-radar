#!/bin/bash
# Second Ollama for resume matching (jobtracker/match/runner.py): one slot, flash attention, q8_0 KV cache,
# so qwen3:14b fits the 12 GB GPU. The system Ollama on 11434 (review sweeps) is never touched.
#   wsl.exe -u root -- bash /mnt/c/Users/Administrator/job-tracker/deploy/desktop/ollama-11435.sh start|stop
set -u
case "${1:-}" in
start)
  if curl -s -m 3 http://127.0.0.1:11435/api/version >/dev/null; then echo "11435 already up"; exit 0; fi
  setsid su -s /bin/bash ollama -c 'OLLAMA_HOST=127.0.0.1:11435 OLLAMA_NUM_PARALLEL=1 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_MODELS=/usr/share/ollama/.ollama/models nohup /usr/local/bin/ollama serve >> /tmp/ollama-11435.log 2>&1 &' < /dev/null > /dev/null 2>&1 &
  for i in $(seq 1 30); do
    sleep 1
    if curl -s -m 3 http://127.0.0.1:11435/api/version >/dev/null; then echo "11435 up after ${i}s"; exit 0; fi
  done
  echo "11435 did not come up"; tail -n 20 /tmp/ollama-11435.log; exit 1 ;;
stop)
  pids=$(ss -ltnpH 'sport = :11435' 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)
  if [ -z "$pids" ]; then echo "11435 not running"; exit 0; fi
  kill $pids && echo "stopped 11435 (pid $pids)" ;;
*) echo "usage: $0 start|stop"; exit 2 ;;
esac
