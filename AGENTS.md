# ADHD Player

*Music That Works — classic-style desktop player on top of streaming services.*

<!-- carousel-core-rules v2026-12-09b источник: bezvozni/agentic-carousel protocols/CORE_RULES.md -->
## Правила карусели для всех агентов (v2026-12-09b)

Для всех агентов (Codex, Claude Code и других) во всех репозиториях.

**Начало работы.**
- Прочитать этот блок до любой правки. Если в репозитории его нет, прочитать `protocols/CORE_RULES.md` в `bezvozni/agentic-carousel`.
- Координатор, запуская другую сессию или поток, пишет первой строкой брифа: «Сначала прочитай AGENTS.md репозитория и следуй блоку carousel-core-rules».
- Правила обновляются в `main`, а сессия читает копию из своей ветки. Поэтому в начале задачи, после сжатия контекста и перед открытием PR сверить версию: `git fetch origin main`, затем `git show origin/main:AGENTS.md | grep -m1 carousel-core-rules`. Если в `main` версия новее — смержить `origin/main` в свою ветку, перечитать блок и работать по нему. CI отклоняет PR, чья строка версии старше блока в `main`.

**Сначала готовый инструмент.**
- Прежде чем писать свою страницу, просмотрщик, сервис или прослойку, проверить, нет ли готового инструмента, который это уже делает: например, Grafana для графиков и логов, Datasette для SQLite или штатный интерфейс самой системы. Начинать с уже установленного.
- Если готовый инструмент подходит, прямо сказать об этом до начала работы и рекомендовать его, даже когда владелец попросил сделать своё. Свой код писать, только когда готового нет или он явно не подходит, и назвать причину.
- Прежде чем обещать возможность инструмента, проверить, что она есть в установленной версии и конфигурации: пробным запуском, документацией этой версии или проверкой. По памяти не обещать.
- Правило не расширяет разрешения: скачивание и установка нового инструмента по-прежнему требуют согласия владельца.

**Чужая работа — через владельца.**
- Пока харнессы не дают одному чату позвать другой, агент не берётся сам за работу в зоне другого чата или проекта: правку, проверку, разбор чужого кода. Признак: вопрос касается кода, данных или решений, у которых есть свой владелец (другой проект, репозиторий или модуль со своим чатом).
- Вместо этого агент в том же ответе даёт владельцу готовый промпт для ответственного чата, одним блоком для копирования: кому (чат или проект), контекст в две-три строки со ссылками (issue, файлы, коммит), что сделать или проверить и что вернуть. Сам делает только свою часть, например описывает контракт своего модуля для этой проверки.
- Если ответственного нет или агент его не знает, спрашивает владельца, брать ли работу самому.
- Записать задачу в issue по-прежнему нужно сразу; правило меняет только то, кто её делает.

**GitHub Flow: облако через приложение Claude, ПК через нашего бота.**
- Все агенты работают по GitHub Flow: короткая ветка от `main` → PR → ревью → слияние в `main`.
- Облачный Claude действует на GitHub через GitHub App Claude: у него нет входа владельца, и давать ему токен небезопасно.
- Все агенты на ПК (Claude Code, Codex, Antigravity, Grok, Gemini CLI, DeepSeek, Cursor и другие) действуют на GitHub только через нашего бота `<workspace>/tools/github-bot/github_bot.py`: автор — ветки, PR, комментарии; проверяющий — одобрение и слияние. Так на GitHub видно, что сделал агент, а что владелец. Родные интеграции харнессов на ПК (коннектор Codex и т.п.) для записи на GitHub не используются.
- Личным входом владельца (`gh`) агент на ПК не действует. Исключение — шаг, которого бот не умеет (например, создать issue или изменить настройку репозитория), и только с явного разрешения владельца на этот шаг; агент пишет об этом в PR.
- Если бот не работает, сообщить владельцу и остановиться, а не переходить молча на обходной путь.
**Одна правка — одно issue, одна ветка и один PR.**
- Не коммитить прямо в `main`/`master`. Каждую самостоятельную правку начинать новой веткой от свежего `origin/main`.
- Исправления по ревью — в той же ветке. Несвязанная правка — новая ветка и новый PR.
- На каждую правку своё issue в её репозитории: найти подходящее или создать до начала работы. PR закрывает его (`Closes #<issue>`). PR сливается только после явного «да» владельца; автоматического merge нет.
- Исследование и ревью без правки файлов ветки не требуют.
- PR открывается как draft. В описании PR строка `Правила: carousel-core-rules v2026-12-09b` — по какой версии работал агент.
- Ревью делает отдельная свежая сессия, не автор. Ревьюер проверяет и то, что PR содержит одну правку.
- Если правило соблюсти нельзя (например, имя ветки задаёт платформа), написать в описании PR раздел `## Отклонения`: какое правило и почему. Молча не отступать. Проверка `Agent rules` в CI смотрит имя ветки, draft, `Closes #` и что строка версии не старше блока в `main`.

**Решения и тесты.**
- Значимое решение (дорого менять; следующий агент может нарушить, не зная причины) записывается ADR: `docs/adr/NNNN-<суть>.md` по шаблону `docs/adr/0000-template.md` и строка в `docs/adr/README.md`. Принятый ADR не переписывают: новое решение — новый ADR, старый получает `Superseded by`.
- В ADR раздел `## Verification`: пути в backticks к тестам или проверкам, которые падают при нарушении решения. Без проверки ADR остаётся `Proposed`.
- Изменение поведения идёт с тестом в том же PR. Тесты работают без сети и секретов, CI гоняет их на каждом PR. Проверка `ADR` в CI смотрит реестр и что файлы из `Verification` существуют.
- Если в репозитории уже есть свой журнал решений, вести его и не заводить второй; шаблон ADR — только там, где журнала нет.

**Ветки, worktree и папки.**
- Имя ветки: `<агент>/<issue>-<правка>`, например `claude/45-branch-layout`. Агент — `claude`, `codex`, у других агентов — их имя; `<issue>` — номер issue правки; `<правка>` — суть короткими английскими словами (a-z, цифры, дефис), например `fix-upwork-timeout`, а не общее `fix`. Номера чата больше нет: связь с чатом даёт метка `Session:`. Вторая ветка на то же issue получает суффикс `-2`. Если имя задаёт платформа, оставить его и написать в `## Отклонения`.
- Раскладка на ПК (`<workspace>`). Основная копия `<проект>/<репо>` всегда на `main`: в ней не работают, только обновляют. Worktree агента лежит рядом: `git worktree add ../<репо>.wt/<агент>-<issue>-<правка> -b <агент>/<issue>-<правка> origin/main`. Копии для запуска (сборщики, прод) — `<репо>.run/<имя>`: агенты в них не правят и не переключают ветку. Облачная сессия работает в своём клоне, раскладка её не касается.
- Личные инструкции, которым не место в публичном репозитории, лежат в `<проект>/private/<репо>.AGENTS.md`. Публичный `AGENTS.md` только говорит, что на ПК такой файл может быть. Облако его не видит: то, что нужно облаку, кладётся в инструкции проекта Claude или в приватную карусель.
- Начиная работу: `git fetch origin`, затем `git merge-base HEAD origin/main`. Пусто — историю на GitHub переписали: не pull и не merge. Свою незапушенную работу сохранить (`git bundle create <файл> <ветка>`), создать worktree заново от `origin/main` и перенести правки cherry-pick. Основную копию — `git reset --hard origin/main`, только если она чистая и из неё ничего не запущено (Планировщик задач Windows, автозапуск): копию, из которой работает прод, обновляет только её владелец.
- Жизненный цикл. Ветку и worktree создаёт агент, начиная правку. После слияния PR ветку на GitHub удаляет сам GitHub (в репозитории включено автоудаление). Локальные слитые worktree и ветки убирает одна команда `python <workspace>/agentic-carousel/github-workflow/worktrees.py clean-merged --apply` (без `--apply` только показывает план); обзор всего — `worktrees.py status --fetch`. Запускает её владелец или агент по его просьбе. Ветка без PR дольше 14 дней — агент спрашивает владельца, продолжать или закрыть.
- Когда владелец просит внести что-то для всех агентов, агент делает правку своей веткой и сам сливает её в `main`: просьба владельца и есть «да». Остальные правки сливаются только после явного «да» владельца.
- Когда владелец просит «подтяни общие обновления», агент мержит `origin/main` в свою текущую ветку и перечитывает этот блок. Сам по себе агент новых правил не узнаёт.
- Каждый коммит агента заканчивается метками `Harness: <программа и версия>`, `Model: <модель>`, `Effort: <уровень усилия>` и `Session: <полный UUID сессии>`. Значения берутся из настроек сессии в момент коммита; чего агент не знает, пишет `unknown`, не угадывает. Сменились модель или усилие — новый коммит.
- В описании PR таблица «Who did what» из шаблона: кто писал, проверял, ревьюил PR и сливал, с программой, моделью, усилием и сессией. Каждый участник заполняет свою строку. Метки — заявления: CI их не проверяет, ревьюер смотрит, что они есть.
- Чужие ветки и worktree не трогать: не пушить в них, не править там файлы, не переключать там ветку. Подтянуть чужую работу можно `git fetch` и merge/rebase в свою ветку.
<!-- /carousel-core-rules -->

## What lives where

This file is the one document an agent reads to work here, in any harness and without chat history. Keep it that
way: do not start a handoff, context or notes file for agents; change this one in the same PR as the change that
makes it out of date.

- **This file**: the rules, how a change reaches GitHub and the live player, the checks, and what each area of the code
  must keep.
- **The issues and the todo board** (section 3): what is open, who has taken what, what waits for the owner, and in
  which order. Nothing that changes from day to day goes into a file.
- [README.md](README.md): what the player is, the code layout, how to run it. [tests/README.md](tests/README.md):
  where a test goes. [dev/SPEC.md](dev/SPEC.md): how the player behaves (hard rules H1-H9 in section 0, open
  contradictions in section 17). [docs/adr/](docs/adr/README.md): decisions that tests enforce. An area's own README
  for that area (section 7).

"The owner" is the GitHub account `bezvozni`, who owns the repository and listens to the player.

## 1. Start a session

1. Check the carousel block version the way the block says.
2. Read the open work. On the owner's PC, where the personal `gh` login is off limits, send the same paths to
   `https://api.github.com/` without a token (the repository is public) or read them through the bot.

   ```
   gh api 'repos/bezvozni/adhd-player/pulls?state=open' --jq '.[] | [.number,.draft,.head.ref,.title] | @tsv'
   gh api 'repos/bezvozni/adhd-player/issues?state=open&per_page=100&page=1' \
     --jq '.[] | select(.pull_request|not) | [.number,([.labels[].name]|join(",")),.title] | @tsv'   # then page=2
   gh api 'repos/bezvozni/adhd-player/commits/main/check-runs?per_page=50' --jq '.check_runs[] | [.name,.conclusion] | @tsv'
   ```

3. Read the issue you take, all its comments, and the files its area names (section 7).

## 2. How the owner wants the work organised

- **One topic, one chat.** Each separate topic the owner raises gets its own chat, thread or session, so topics run in
  parallel and each keeps its own history. A session busy with one topic does not take on another because it is
  already open or already reaches the owner's PC; it hands the new topic on. (2026-12-29)
- **One change, one issue, one branch, one PR.** Never commit to `main`. A request that splits into independent
  changes gets one issue, branch and PR for each. A change that needs another unmerged one branches from it and says
  so in its PR. (2026-12-04, and the carousel block)
- **Capture first.** The owner sends ideas in any order and mixes topics in one message (the "developer with ADHD"
  mode, 2026-11-26). Read each message in full. Put every distinct request on its issue before you implement
  anything: a new wish gets a new issue with a short concrete title, a clarification becomes a comment on its issue,
  and a superseded wish is linked to what replaced it, with the reason. Answer simple questions directly.
- **Keep the active task.** A new idea goes to the issues and does not displace what you are doing. Switch only when
  the owner changes the priority or says stop, or on a real blocker, and first leave the last verified result and the
  next step in a comment on the issue you leave. A stop pauses implementation, delegated work included; capture goes
  on. When the owner asks "where were we?", give the current task, the next step and what needs their decision.
- **From a wish to a result.** Record on the issue one thing the listener could see or hear when it works, and keep
  apart a draft, a passing test, a merged change and a result the listener has heard. Ask one concrete question only
  when two plausible readings would give the listener different experiences; settle routine implementation choices
  yourself. Turn the wish into a test when it can be measured, for example "small covers look blurry on my big screen"
  became "a 48×32 image occupies at most 48×32 physical pixels at 1× and 2× density" in the page tests. For a question
  of taste, give the listener a short example to try.
- Code, docs, issues and PRs are in English; the owner writes in any language.

## 3. The todo board

The owner's todo list is the GitHub Project <https://github.com/users/bezvozni/projects/3>. It is private: only the
owner's login opens it. The player's cards are this repository's issues (Repository `bezvozni/adhd-player`, the
"Player" view); the board also holds cards of another of the owner's repositories, which agents here leave alone.
The statuses are Todo, In Progress and Done. The issues hold the details and the continuation checkpoints.

**Agents do not edit the board.** Its own automations move the cards from what happens on the issues and pull
requests:

| An agent | The board |
|---|---|
| opens an issue | adds it as Todo |
| opens a draft PR whose body says `Closes #<n>` | moves #n to In Progress |
| merges that PR, or closes the issue | moves the card to Done |

So any agent, a cloud session that cannot open the board included, moves its card by working in this order:

1. Before you take an issue, read the open draft PRs, the files each one changes
   (`gh api repos/bezvozni/adhd-player/pulls/<n>/files`) and the issues labelled `wip:*`. If another agent's PR or
   `wip:` issue covers the same files, do not take the task; tell the owner which PR or issue holds them.
2. Take it: put the label `wip:<agent>/<issue>` on it, with the agent and issue of your branch, for example
   `wip:claude/259` for `claude/259-one-agents-file`:
   `gh api -X POST repos/bezvozni/adhd-player/issues/259/labels -f 'labels[]=wip:claude/259'`. Work without a PR
   (research, a review) takes the label too and ends with its result in a comment.
3. Open the draft PR right away, before the work is done, with `Closes #<issue>` and the files you plan to change.
4. Interrupted, blocked or switching: comment the last verified result and the next step on the issue, remove your
   label, and write in the PR that the issue is free again. No automation moves a card back to Todo, so tell the owner
   when one should go back.
5. After the merge or rejection, remove the label:
   `gh api -X DELETE 'repos/bezvozni/adhd-player/issues/259/labels/wip:claude%2F259'`.

**Waiting for the owner.** Ask the question in a comment on the issue and add the label `waiting-for-owner`. Remove
it when the owner answers, and record the answer on the issue. The board's "Waiting for you" view lists these
issues. Do not take the part of an issue that waits.

**What to take next.** Issues labelled `urgent` first. Then issues that need no answer from the owner, bugs before
ideas; an index issue (such as #110) gives the order inside its group. The owner may reorder Todo on the board, and
an agent that can read the board follows that order. The owner's idea cards, #14-#32 with an M-number in the title,
stay open until the owner closes them (2026-12-06).

**Reading the board on the PC.** `python -B project_board.py list` reads it through the login the owner put into
`cache/project-board.json` (git-ignored; a new worktree copies it from the main checkout), and that read is the only
use of that login. `list` shows the plain issues under `inbox`. Every write command is refused for this public
repository; they manage only the M-numbered draft cards of a private fork's board. If an open issue is missing from
the board, tell the owner.

## 4. From an issue to a merge

### Who writes to GitHub

- **Cloud sessions** push branches, open draft PRs, set labels, comment, mark PRs ready and squash-merge through the
  Claude GitHub App. GitHub shows this work as the owner's login `bezvozni`, so GitHub review approvals are impossible
  (author and reviewer are one account); the review goes into the PR body.
- **PC agents** write only through the workspace bot, as the carousel block says. Run it with `--help` first; its last
  known forms are `push <owner/repo> --dir <checkout> --branch <b>`, `pr <owner/repo> --head <b> --base main --title
  "..." --body-file <md> --session withheld` and `issue <owner/repo> --file <md>` (first line is the title). It cannot
  delete a branch, close a PR or set an assignee.
- **The owner's own login** only for a step neither can do, with the owner's yes for that step, said in the PR.
- A cloud session cannot open the board (GraphQL is refused), download Actions artifacts (read the job logs instead)
  or push tags.

### Steps

1. The issue exists and you have taken it (section 3).
2. Branch `<agent>/<issue>-<what>` from a fresh `origin/main`, with at least two words after the number:
   `claude/247-current-year-seeds`. If the platform names the branch, keep its name and say so in `## Отклонения`.
3. Open a draft PR at once. Body, in this order: `Closes #<issue>`, `Правила: carousel-core-rules v<version>`,
   `## What the listener wanted`, `## What changed` (with the files), `## How to check it` (each command with the
   expected and the observed result, then a `Still for a listener:` line and a `Left for the owner:` line),
   `## Review`, `## Who did what`, `## Отклонения`. [The template](.github/PULL_REQUEST_TEMPLATE.md) has only the
   first three sections.
4. `## Who did what` is a table `Step | Who | Harness | Model | Effort | Session`, one row each for writing, review,
   every fix or merge of `main`, re-review and merge. Session is `withheld`.
5. Every commit ends with `Harness: ...`, `Model: ...`, `Effort: ...` and `Session: withheld`, and `## Отклонения`
   says why: the privacy rule keeps agent session ids off GitHub. Drop any `Claude-Session:` trailer and any
   agent-session link a harness adds to a body or comment; a plain "Generated with Claude Code" line is enough.
   Author and committer emails are noreply addresses.
6. A separate, fresh session reviews: a subagent with no context, or a review prompt you give the owner (PR link,
   what to check, what to return). The verdict goes into `## Review` as `First review: ...`, `Second review: ...` after
   fixes, and `Nits left as they are: ...`. After you merge `main` into a branch to resolve a conflict, a fresh
   reviewer compares the resolution with both parents and reruns every suite.
7. Squash-merge with an explicit message: the PR title plus ` (#<PR>)`, and a body of `Closes #<issue>` followed by
   the merging agent's own `Harness:`, `Model:`, `Effort:` and `Session: withheld` lines (the merge API takes
   `commit_message`). If you cannot set it, say so in `## Отклонения`.
8. Remove your `wip:` label. The board moves the card itself.

### What the CI checks reject

- `Carousel core rules` (`.github/scripts/check_agent_rules.py`): a branch that is not `<agent>/<issue>-<word>-<word>...`;
  a PR not opened as draft; no `Closes #n`, or one that names another issue than the branch; a version line older
  than the marker in this file. `## Отклонения` turns only the branch and draft failures into warnings. Try a branch
  name and body before opening the PR:

  ```
  echo '{"action":"opened","pull_request":{"head":{"ref":"claude/247-current-year-seeds"},"draft":true,
   "body":"Closes #247\nПравила: carousel-core-rules v2026-12-09b"}}' > /tmp/event.json
  python .github/scripts/check_agent_rules.py /tmp/event.json AGENTS.md    # "Carousel core rules: OK"
  ```

- `No personal data` (`.github/workflows/privacy.yml`) reads commits and added lines only, never PR bodies, issues or
  comments, and an edited body does not rerun it: check those yourself.

### Who may merge

- The carousel block: a PR merges only after the owner's explicit yes, with no auto-merge.
- On 2026-12-15 the owner gave a standing yes: a session merges its own PR once a fresh review has passed and every
  check is green, without asking each time. Ask first anyway before a merge that changes the exe shell or the worker
  in a big way.
- `main` has no branch protection, so GitHub enforces neither review nor green checks: the merging agent checks both.

### A merge to `main` reaches the owner's live player

- The live player is `ADHDPlayer.exe` with its data in the `player\` folder the exe unpacked beside itself (since
  2026-12-08). [updates.py](updates.py) checks `main` every 10 minutes (`EVERY`). `auto_web` is on by default and
  applies at once every commit that needs no worker restart (`needs_restart()`): `player.html`, `ui/`, `app/`, docs,
  `dev/`, tests, `.github`, this file. The open page swaps itself in place. `auto_core` (worker Python, restart
  between tracks) and `auto_exe` are off by default; the owner's own settings live on the PC.
- A push to `main` that changes anything under `desktop/windows/exe/` or `.github/workflows/windows-exe.yml`, a
  comment included, publishes a release `exe-<12 hex digits of the commit>` marked latest, and every running exe with
  `auto_exe` on swaps itself to it between tracks. Hand-made `exe-v*` releases use `--latest=false`, and the exe
  ignores them.
- So merge only reviewed, green PRs, and merge them in bursts so the player updates rarely. In a burst most Visual
  and Windows exe runs on `main` show "cancelled"; read the run of the last commit.

## 5. Checks

Run the check of the area before you edit, record a failure that is already there, and run it again after. CI uses
Python 3.11, the version the exe ships.

```
python3.11 -m venv ~/venv-adhd
grep -v '^sentence-transformers' requirements.txt > ~/req-ci.txt   # torch is gigabytes; no test imports it
~/venv-adhd/bin/pip install -r ~/req-ci.txt
~/venv-adhd/bin/python -B -m unittest discover -s tests -t . -p "test_*.py"
~/venv-adhd/bin/python -B -m unittest discover -s .github/scripts -p "test_*.py"
node tests/page/test_player.cjs              # must print "Browser contracts passed"
python .github/scripts/check_adr.py
python .github/scripts/check_privacy.py origin/main HEAD    # sees only committed lines
cd tests/visual && npm ci && npx playwright test             # how the window looks; about 3 min
```

- Run the Python suite inside a git checkout: several tests call `git ls-files`.
- On Linux the skips are Windows-only tests: the exe live tests, the tests that need the Windows `csc.exe`, and
  `tests/desktop/test_exe_unpack.py`, which needs `csc.exe` or `mcs` and `mono`. `windows-exe.yml` runs the C# tests.
- `@playwright/test` is pinned to 1.63.0 to match the Chromium the cloud container ships; skip `npx playwright install`
  when `PLAYWRIGHT_BROWSERS_PATH` already has it.
- Pipe test output only with `set -o pipefail`: a failing node test once passed an `&&` chain and broke `main`.
- To probe one page behaviour, copy `tests/page/test_player.cjs` and replace the first
  `await testQueueHttpFailurePreservesReadyPlayback();` with your probe, using `gestureHarness()`; the copy needs
  `player.html` and `ui/` two levels up. In that harness `setInterval` is a no-op and the fake Audio fires `playing`
  inside `play()`.
- A cloud container cannot build the exe, run the Windows C# tests or run the exe live tests: push a draft PR and
  read the job logs (`gh api repos/bezvozni/adhd-player/actions/runs/<run_id>/jobs`, then
  `.../actions/jobs/<job_id>/logs`).
- A run that hits the 30-minute job limit inside a step with a 4-minute timeout lost its runner; re-run it.

| Check on a PR | Workflow | Runs on |
|---|---|---|
| Python unittests, Player page contracts (node) | `tests.yml` | every PR, push to `main` |
| States, part 1-4 of 4, Report, Findings | `visual.yml` | every PR, push, every 3 h, manual |
| ADR verification links | `adr.yml` | every PR, push |
| No personal data | `privacy.yml` | PR opened, reopened, synchronize |
| Carousel core rules | `agent-rules.yml` | PR events, `edited` included |
| build | `windows-exe.yml` | PRs touching the player, push to `main`, `exe-v*` tags, manual |
| The exe on Windows, Findings | `exe-live.yml` | PRs and pushes touching `desktop/**`, `server.py`, `page_bus.py`, `volume_events.py`, `worker.py`, `tests/exe/**`; 4 times a day; manual |
| (records baselines) | `visual-baselines.yml` | the `visual:update` label, branches of this repository only |

## 6. Continuous tests and the task loop

- **Visual** ([tests/visual/README.md](tests/visual/README.md), ADR-0006): scheduled runs take new random walks per
  window. A failed scheduled or `main` run opens issues labelled `visual-finding` and `agent-ready`
  (`tests/visual/support/findings.mjs`). A known failing claim is marked `known: { '<claim>': <issue> }` in
  `states.spec.mjs`.
- **Exe live** ([tests/exe/README.md](tests/exe/README.md), ADR-0007): only on a CI Windows runner
  (`@live.ONLY_ON_CI`); on the owner's PC they would skip, pause or quieten the music. `tests/exe/findings.py` opens
  issues labelled `exe-finding` and `agent-ready`.
- **The task loop** is a scheduled agent run, set up by the owner outside this repository, that turns open
  `agent-ready` issues into draft PRs and never merges. Its labels are `agent-loop`, `agent-reviewed` and
  `agent-changes`; its instructions are `github-workflow/LOOP.md` in `bezvozni/agentic-carousel`. When a finding does
  not reproduce on current `main`, comment on the issue and remove `agent-ready`, or the loop takes it again every
  run.

## 7. Area rules

Read the listed files before you change an area. A rule with a date is the owner's decision.

- **Process and page.** dev/SPEC.md sections 1 and 12, `server.py`, `player.py`, `player.html`, `page_bus.py`. One
  worker serves 127.0.0.1:8791; `cache/worker.lock` keeps it single. Only the newest active page gets key commands.
  A module that `music.py` imports at load time must not `import music` (`music.py` runs as `__main__`).
- **UI.** [ui/README.md](ui/README.md), [dev/vite/README.md](dev/vite/README.md). Never edit the
  `<script id="live-host">` at the top of `player.html`: a change reloads every open page on deploy and interrupts the
  music. No scrolling anywhere, no CSS gradients or box-shadows (the page tests enforce it), no in-page volume slider
  (dev/SPEC.md H6, 11.1-11.5). Agree animations with the owner first. Web plus Vite for live editing (2026-12-13).
- **Volume.** [dev/volume-flow.md](dev/volume-flow.md) and the volume-flow block in `player.html`. Every automatic
  change is inaudible, and the player is never louder than the listener's level (2026-12-04). Windows returns to
  `WINDOWS_HOME` = 50%.
- **Keys.** `desktop/windows/hotkeys/keys.py`, the README table, dev/SPEC.md section 10. Raw Input, listen only: left
  Ctrl louder, right Ctrl skip. Notes about Alt+X/Alt+C, F6/F7 or AutoHotkey are obsolete (AutoHotkey dropped
  2026-12-08); the name "Alt+X" lives on in the skip gesture (`altxGesture`, `commitAltx`).
- **Exe, runtime and updates.** [desktop/windows/exe/README.md](desktop/windows/exe/README.md), `updates.py`, ADR-0002,
  -0003, -0005. Windows only, no Mac or Linux builds (2026-12-07). One exe that unpacks once beside itself
  (2026-12-05) and carries no ffmpeg, rclone or Python (2026-12-14/15). The shell is C# 5, built by Windows'
  `csc.exe`. CI fails an exe over 5 MB. Packages change through `desktop/windows/exe/runtime-requirements.txt` and
  `python desktop/windows/exe/build.py --lock`. Every non-page control lives in the tray menu (2026-12-08).
- **Drive audio and the archive.** `drive_audio.py`, [dev/recommendation-archive.md](dev/recommendation-archive.md),
  [dev/drive-connection.md](dev/drive-connection.md), ADR-0003. A Drive failure makes a track unavailable and never
  plays a substitute (H2). `drive_audio` refuses a file whose parent is not the configured folder. The audio archive
  keeps downloading while the page is open (2026-12-02). Audio comes only through a separate local route service that
  is not in this repository: never restart, reconfigure or import it. Never publish or reconfigure the player's
  Google OAuth app; that is the owner's call. [dev/drive-pilot.md](dev/drive-pilot.md) and
  [dev/recommendation-preparation.md](dev/recommendation-preparation.md) are dated history.
- **Data.** `data_scopes.py`, dev/SPEC.md section 14. Every new table needs a scope, or
  `tests/core/test_data_scopes.py` fails. Read a copy of a live database with `file:<path>?immutable=1`; never test
  against it.
- **Selection and recommendations.** `player.py` `selection_mode()`, `retention.py` `pick_by_source`, `play_queue.py`,
  [experiments/2026-12-recommendations/README.md](experiments/2026-12-recommendations/README.md), `selection/bench.py`.
  Live selection is `source_only` (2026-12-13); `MUSIC_SELECTION_MODE=full` brings back the other signals, and only
  the owner changes this. H1: a track shown in the queue will play. Judge variants on the offline bench before they
  touch `retention.py` (2026-12-06). Never use "this track has audio" as a feature: audio is kept mostly for tracks
  listened through, so it leaks the answer. Do not redo [dev/local-model-trials.md](dev/local-model-trials.md). ML
  models cannot be downloaded in the cloud; audio models run on the owner's PC.
- **Platforms.** `platform_scope.py` and the README "Sources" paragraph, kept in step by
  `tests/repo/test_docs_match_code.py`. YouTube Music, Spotify and SoundCloud are on by default (2026-12-08). A
  Spotify track plays only through an exact, verified twin recording (dev/SPEC.md 8.1).
- **Experiments.** [experiments/README.md](experiments/README.md). One experiment is one branch and PR; keep rejected
  variants, use synthetic data, keep media over 1 MB out of git. `experiments/lab/index.py` generates the index table.
- **Big changes.** No big-bang rewrite: spec first, then module by module (2026-12-08). The next ADR number is 0008
  (0004 was reserved by work that was never published).
- **Old numbers.** This repository was recreated clean on 2026-12-09. Issue and PR numbers in older text point to the
  deleted repository and collide with unrelated items here. M-numbers (M01, M54 ...) without an issue here are
  explained by the code comment, dev/SPEC.md and [docs/notes-2026.md](docs/notes-2026.md).

## 8. Nothing personal on GitHub

The owner set this rule on December 8, 2026, before making the repository public: nothing that should not be public
goes to GitHub.

- Commit author and committer use a noreply address: `30541791+bezvozni@users.noreply.github.com` for the owner, the
  harness's own noreply address for an agent. Never a personal email, also not in `Co-authored-by`.
- Commits, docs, code comments, issues and PRs carry no personal emails or phone numbers, no local user paths (write
  `C:/Users/<user>`), no names of the owner's streaming or other accounts, no links to private chats or agent
  sessions (ChatGPT, Claude, Claude Code session links, Codex chat ids; leave out the harness's `Claude-Session:`
  trailer), no details of the owner's other projects, and no listening history, cookies, tokens, databases or media.
- Describe a wish in your own words. Quote the owner only when the exact words matter for the change, and never a
  personal remark.
- The `Privacy` CI check (`.github/scripts/check_privacy.py`, test `tests/repo/test_check_privacy.py`) fails a PR on a
  non-noreply commit email, and on a personal email, a user-profile path or a private chat link in commit messages or
  added lines. What it cannot see is on the author and the reviewer.

## 9. The live player, and what is not here

- **Never touch the live player.** Do not restart, stop or reconfigure the owner's player or its archive, use its
  accounts or database for tests, or put changes into its files. Develop in an isolated copy with synthetic state,
  synthetic media and separate test ports and profiles (2026-12-02). A merge to `main` is the only way a change
  reaches the player (section 4). Never touch the `<repo>.run/` copies the carousel block describes.
- **The live player's data** (`auth/`, `browser/`, `cache/`, `state/`, `library/`, runtime folders) never goes into
  git (`.gitignore`, `dev/fork_check.py`), and neither do the owner's update settings, tokens or listening history.
- **The owner's PC workspace** may hold private instructions in `<project>/private/adhd-player.AGENTS.md` (the carousel
  block), `dev/INBOX.md` (private feedback the player writes) and the bot. A cloud agent cannot see them and does not
  need them.
- **`bezvozni/agentic-carousel`** is the source of the carousel block (`protocols/CORE_RULES.md`), the collaboration
  rule and the task loop. A cloud session may have no access to it; the block in this file is the binding copy.
- **The old repository's history** and the experiment media are in the owner's private archive. Ask the owner if
  you need something from it.
- **Chat history.** Do not assume access to any earlier chat or agent session. If a decision you need is not here, on
  an issue or in a PR, ask the owner on the issue and record the answer there.
