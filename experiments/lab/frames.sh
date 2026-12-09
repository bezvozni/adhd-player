#!/usr/bin/env bash
# Кабинет: раскадровка ролика — сетка кадров в одном png (по умолчанию 12 кадров, 4×3).
#
#   experiments/lab/frames.sh web.mp4 web-kadry.png [колонки] [строки]
set -euo pipefail
in="$1"; out="$2"; cols="${3:-4}"; rows="${4:-3}"
count=$((cols*rows))
dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$in")
fps=$(python3 -c "print(max(0.01, $count / max(float('$dur'), 0.1)))")
ffmpeg -loglevel error -y -i "$in" -vf "fps=$fps,scale=480:-2,tile=${cols}x${rows}:padding=4:color=black" \
  -frames:v 1 "$out"
echo "[lab] раскадровка: $out ($(du -h "$out" | cut -f1))"
