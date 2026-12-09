#!/usr/bin/env bash
# Кабинет: ставит инструменты для проб в ~/.lab-tools (вне репозитория).
# Повторный запуск ничего не перекачивает. Загрузки только с официальных
# адресов, с проверкой контрольных сумм, где их публикуют.
#
#   experiments/lab/setup.sh godot flutter      поставить
#   experiments/lab/setup.sh all                всё сразу
#   experiments/lab/setup.sh --versions         напечатать версии для карточки
#   source ~/.lab-tools/env.sh                  добавить инструменты в PATH
#
# Версии по умолчанию: последняя стабильная. Закрепить: GODOT_VERSION=4.7.2,
# FLUTTER_VERSION=3.50.2, PYSIDE_VERSION=6.12.1 перед командой.
set -euo pipefail

GODOT_KNOWN=4.7.2   # последняя проверенная 2026-12-06; скрипт ищет новее сам
LAB="${LAB_TOOLS:-$HOME/.lab-tools}"
mkdir -p "$LAB/bin"
ENV="$LAB/env.sh"
[ -f "$ENV" ] || echo "export PATH=\"$LAB/bin:\$PATH\"" > "$ENV"

say() { printf '\033[1m[lab]\033[0m %s\n' "$*"; }
add_path() { grep -qxF "export PATH=\"$1:\$PATH\"" "$ENV" || echo "export PATH=\"$1:\$PATH\"" >> "$ENV"; }

need_apt() {
  local missing=()
  for p in "$@"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
  [ ${#missing[@]} -eq 0 ] && return 0
  say "apt: ${missing[*]}"
  local sudo=""; [ "$(id -u)" -ne 0 ] && sudo="sudo"
  $sudo apt-get update -qq && $sudo apt-get install -y -qq "${missing[@]}" >/dev/null
}

# Экран без монитора, запись, программный OpenGL/Vulkan.
setup_recorder() {
  need_apt xvfb ffmpeg xdotool x11-utils mesa-utils libgl1-mesa-dri mesa-vulkan-drivers fonts-dejavu
}

setup_node() {
  command -v node >/dev/null && { say "node $(node -v) уже есть"; return; }
  need_apt nodejs npm
}

setup_godot() {
  local v="${GODOT_VERSION:-}"
  if [ -z "$v" ]; then
    v=$(curl -fsSL -o /dev/null -w '%{url_effective}' https://github.com/godotengine/godot/releases/latest 2>/dev/null | sed -nE 's#.*/tag/([^/]+)-stable$#\1#p' || true)
  fi
  if [ -z "$v" ]; then
    # Страница latest бывает закрыта прокси: идём от проверенной версии вверх,
    # пока у следующей есть SHA512-SUMS.
    v="$GODOT_KNOWN"
    exists() { curl -fsSL -o /dev/null -r 0-0 "https://github.com/godotengine/godot/releases/download/$1-stable/SHA512-SUMS.txt" 2>/dev/null; }
    while :; do
      IFS=. read -r ma mi pa <<<"$v"; pa=${pa:-0}
      if exists "$ma.$mi.$((pa+1))"; then v="$ma.$mi.$((pa+1))"
      elif exists "$ma.$((mi+1))"; then v="$ma.$((mi+1))"
      elif exists "$((ma+1)).0"; then v="$((ma+1)).0"
      else break; fi
    done
  fi
  local dir="$LAB/godot-$v"
  if [ ! -x "$dir/godot" ]; then
    local f="Godot_v${v}-stable_linux.x86_64.zip"
    local base="https://github.com/godotengine/godot/releases/download/${v}-stable"
    say "godot $v"
    mkdir -p "$dir" && cd "$dir"
    curl -fsSLO "$base/$f"
    curl -fsSL "$base/SHA512-SUMS.txt" | grep " $f\$" | sha512sum -c -
    python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extractall('.')" "$f" && rm "$f"
    mv Godot_v*-stable_linux.x86_64 godot && chmod +x godot
    cd - >/dev/null
  fi
  ln -sf "$dir/godot" "$LAB/bin/godot"
  say "godot: $("$LAB/bin/godot" --headless --version 2>/dev/null | tail -1)"
}

setup_flutter() {
  need_apt clang cmake ninja-build pkg-config libgtk-3-dev xz-utils
  local json; json=$(curl -fsSL https://storage.googleapis.com/flutter_infra_release/releases/releases_linux.json)
  local info; info=$(python3 -c '
import json, os, sys
d = json.loads(sys.stdin.read())
want = os.environ.get("FLUTTER_VERSION")
rel = [r for r in d["releases"] if r["channel"] == "stable"]
r = next(r for r in rel if r["version"] == want) if want else next(r for r in rel if r["hash"] == d["current_release"]["stable"])
print(r["version"], r["archive"], r["sha256"])' <<<"$json")
  read -r v archive sha <<<"$info"
  local dir="$LAB/flutter-$v"
  if [ ! -x "$dir/flutter/bin/flutter" ]; then
    say "flutter $v"
    mkdir -p "$dir" && cd "$dir"
    curl -fsSL -o flutter.tar.xz "https://storage.googleapis.com/flutter_infra_release/releases/$archive"
    echo "$sha  flutter.tar.xz" | sha256sum -c -
    tar -xf flutter.tar.xz && rm flutter.tar.xz
    git config --global --add safe.directory "$dir/flutter" || true
    cd - >/dev/null
  fi
  add_path "$dir/flutter/bin"
  "$dir/flutter/bin/flutter" config --no-analytics >/dev/null 2>&1 || true
  "$dir/flutter/bin/flutter" config --enable-linux-desktop >/dev/null 2>&1 || true
  say "flutter: $("$dir/flutter/bin/flutter" --version 2>/dev/null | head -1)"
}

# Qt Quick / QML через PySide6 в отдельном venv.
setup_qt() {
  need_apt libegl1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-xinerama0 libxcb-randr0 libxcb-render-util0 libxcb-image0
  local venv="$LAB/qt-venv"
  [ -x "$venv/bin/python" ] || python3 -m venv "$venv"
  "$venv/bin/pip" install -q "PySide6${PYSIDE_VERSION:+==$PYSIDE_VERSION}"
  rm -f "$LAB/bin/qt-python"
  printf '#!/bin/sh\nexec "%s/bin/python" "$@"\n' "$venv" > "$LAB/bin/qt-python" && chmod +x "$LAB/bin/qt-python"
  say "qt: PySide6 $("$venv/bin/python" -c 'import PySide6; print(PySide6.__version__)')  (запуск: qt-python app.py)"
}

# Rust для Bevy и подобных. Сами крейты качает cargo из проекта варианта.
setup_rust() {
  need_apt libasound2-dev libudev-dev libwayland-dev libxkbcommon-dev
  if ! command -v cargo >/dev/null && [ ! -x "$HOME/.cargo/bin/cargo" ]; then
    say "rustup"
    curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal >/dev/null
  fi
  add_path "$HOME/.cargo/bin"
  say "rust: $("$HOME/.cargo/bin/cargo" --version 2>/dev/null || cargo --version)"
}

versions() {
  # shellcheck disable=SC1090
  source "$ENV"
  echo "- ОС: $(. /etc/os-release; echo "$PRETTY_NAME")"
  command -v node    >/dev/null && echo "- node: $(node -v)"
  command -v godot   >/dev/null && echo "- godot: $(godot --headless --version 2>/dev/null | tail -1)"
  command -v flutter >/dev/null && echo "- flutter: $(flutter --version 2>/dev/null | head -1)"
  command -v qt-python >/dev/null && echo "- PySide6: $(qt-python -c 'import PySide6; print(PySide6.__version__)')"
  command -v cargo   >/dev/null && echo "- rust: $(cargo --version)"
  command -v ffmpeg  >/dev/null && echo "- ffmpeg: $(ffmpeg -version | head -1 | cut -d' ' -f3)"
  command -v glxinfo >/dev/null && echo "- OpenGL: $(xvfb-run -a glxinfo -B 2>/dev/null | grep -m1 'renderer string' | cut -d: -f2- | xargs)"
  return 0
}

[ $# -eq 0 ] && { sed -n '2,13p' "$0"; exit 1; }
for tool in "$@"; do
  case "$tool" in
    --versions) versions ;;
    all) setup_recorder; setup_node; setup_godot; setup_flutter; setup_qt; setup_rust ;;
    recorder) setup_recorder ;;
    node|web|vite) setup_recorder; setup_node ;;
    godot) setup_recorder; setup_godot ;;
    flutter) setup_recorder; setup_flutter ;;
    qt|qml|pyside) setup_recorder; setup_qt ;;
    rust|bevy) setup_recorder; setup_rust ;;
    *) echo "неизвестный инструмент: $tool (есть: recorder node godot flutter qt rust all)"; exit 1 ;;
  esac
done
[ "${1:-}" = "--versions" ] || say "готово. В новом шелле: source $ENV"
