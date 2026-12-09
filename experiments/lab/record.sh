#!/usr/bin/env bash
# Кабинет: запускает команду на виртуальном экране и пишет его в mp4.
#
#   experiments/lab/record.sh out.mp4 [--seconds 60] [--size 1280x720] [--fps 30] -- команда ...
#
# Запись идёт, пока команда работает (или --seconds, что раньше). Если есть
# настоящий экран, задайте LAB_DISPLAY=:0, тогда Xvfb не запускается.
set -euo pipefail

out="$1"; shift
seconds=120; size=1280x720; fps=30
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
  case "$1" in
    --seconds) seconds="$2"; shift 2 ;;
    --size) size="$2"; shift 2 ;;
    --fps) fps="$2"; shift 2 ;;
    *) echo "непонятный параметр $1"; exit 1 ;;
  esac
done
[ "${1:-}" = "--" ] && shift
[ $# -gt 0 ] || { echo "нужна команда после --"; exit 1; }

pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

if [ -n "${LAB_DISPLAY:-}" ]; then
  export DISPLAY="$LAB_DISPLAY"
else
  n=99; while [ -e "/tmp/.X11-unix/X$n" ]; do n=$((n+1)); done
  export DISPLAY=":$n"
  Xvfb "$DISPLAY" -screen 0 "${size}x24" -nolisten tcp >/dev/null 2>&1 & pids+=($!)
  for _ in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
fi
# Программный рендер, если видеокарты нет.
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"

ffmpeg -loglevel error -y -f x11grab -video_size "$size" -framerate "$fps" -i "$DISPLAY" \
  -t "$seconds" -c:v libx264 -preset veryfast -pix_fmt yuv420p -movflags +faststart "$out" &
rec=$!; pids+=($rec)

set +e
timeout "$seconds" "$@"
status=$?
set -e
kill -INT "$rec" 2>/dev/null || true
wait "$rec" 2>/dev/null || true
echo "[lab] записано: $out ($(du -h "$out" | cut -f1)), команда завершилась с кодом $status"
