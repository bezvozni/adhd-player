#!/usr/bin/env python3
"""Склад: пересобирает таблицу «Индекс» в experiments/README.md из шапок карточек.

Шапка карточки — блок между строками '---' в начале README.md эксперимента,
строки вида 'ключ: значение' (title, question, variants, status, verdict).
Запуск: python3 experiments/lab/index.py  (--check: только проверить, что индекс свежий)
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX = ROOT / "README.md"
START = "<!-- index:start (генерируется lab/index.py, руками не править) -->"
END = "<!-- index:end -->"


def front_matter(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    data = {}
    for line in (m.group(1).splitlines() if m else []):
        key, sep, value = line.partition(":")
        if sep:
            data[key.strip()] = value.strip().strip('"')
    return data


def cell(value):
    return (value or "—").replace("|", "\\|")


def table():
    rows = ["| Эксперимент | Вопрос | Варианты | Статус | Вывод |", "|---|---|---|---|---|"]
    for card in sorted(ROOT.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-*/README.md"), reverse=True):
        d = front_matter(card)
        name = card.parent.name
        rows.append(
            f"| [{name}]({name}/) | {cell(d.get('question'))} | {cell(d.get('variants'))} "
            f"| {cell(d.get('status'))} | {cell(d.get('verdict'))} |"
        )
    return "\n".join(rows)


def main():
    text = INDEX.read_text(encoding="utf-8")
    head, _, rest = text.partition(START)
    _, _, tail = rest.partition(END)
    new = f"{head}{START}\n{table()}\n{END}{tail}"
    if "--check" in sys.argv:
        if new != text:
            print("индекс устарел: запустите python3 experiments/lab/index.py")
            return 1
        return 0
    if new != text:
        INDEX.write_text(new, encoding="utf-8")
    print(f"[lab] индекс: {INDEX}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
