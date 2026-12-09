#!/usr/bin/env bash
# Склад: заводит новый эксперимент или вариант внутри него.
#
#   experiments/lab/new.sh 2027-01-visualizers            карточка эксперимента
#   experiments/lab/new.sh 2026-12-hot-reload godot       папка варианта + строка в карточке
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
exp="$1"; variant="${2:-}"
[[ "$exp" =~ ^[0-9]{4}-[0-9]{2}-[a-z0-9-]+$ ]] || { echo "имя эксперимента: ГГГГ-ММ-тема латиницей"; exit 1; }
dir="$root/$exp"
if [ ! -f "$dir/README.md" ]; then
  mkdir -p "$dir"
  sed "s#ГГГГ-ММ-тема#$exp#g" "$root/TEMPLATE.md" > "$dir/README.md"
  echo "[lab] новая карточка: $dir/README.md"
fi
if [ -n "$variant" ]; then
  [[ "$variant" =~ ^[a-z0-9-]+$ ]] || { echo "имя варианта латиницей через дефис"; exit 1; }
  mkdir -p "$dir/$variant"
  [ -f "$dir/$variant/run.sh" ] || cat > "$dir/$variant/run.sh" <<'EOF'
#!/usr/bin/env bash
# Запуск варианта одной командой: поставить инструмент, собрать, показать.
set -euo pipefail
cd "$(dirname "$0")"
EOF
  chmod +x "$dir/$variant/run.sh"
  echo "[lab] вариант: $dir/$variant/ (допишите run.sh и строку в таблице карточки)"
fi
python3 "$root/lab/index.py"
