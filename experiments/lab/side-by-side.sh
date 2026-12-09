#!/usr/bin/env bash
# Кабинет: склеивает 2–4 ролика рядом (4 — сеткой 2×2) с подписями.
# Подпись — имя файла без расширения, или задайте "файл.mp4=Подпись".
#
#   experiments/lab/side-by-side.sh ryadom.mp4 web.mp4=Веб qt.mp4=Qt godot.mp4
set -euo pipefail
out="$1"; shift
n=$#; [ "$n" -ge 2 ] && [ "$n" -le 4 ] || { echo "нужно 2–4 ролика"; exit 1; }
font=$(fc-match -f '%{file}' DejaVuSans 2>/dev/null || true)
inputs=(); filters=""; i=0
for arg in "$@"; do
  file="${arg%%=*}"; label="${arg#*=}"; [ "$label" = "$arg" ] && label=$(basename "${file%.*}")
  label=${label//:/\\:}; label=${label//\'/}
  inputs+=(-i "$file")
  filters+="[$i:v]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,drawtext=${font:+fontfile=$font:}text='$label':x=12:y=12:fontsize=24:fontcolor=white:box=1:boxcolor=black@0.6[v$i];"
  i=$((i+1))
done
if [ "$n" -eq 4 ]; then
  stack="[v0][v1][v2][v3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0:shortest=1[out]"
else
  stack="$(for j in $(seq 0 $((n-1))); do printf '[v%s]' "$j"; done)hstack=inputs=$n:shortest=1[out]"
fi
ffmpeg -loglevel error -y "${inputs[@]}" -filter_complex "${filters}${stack}" -map "[out]" \
  -c:v libx264 -preset veryfast -pix_fmt yuv420p -movflags +faststart "$out"
echo "[lab] рядом: $out"
