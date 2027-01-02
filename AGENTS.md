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
makes it out of date. A new standing decision from the owner goes in here with its date, in the PR it belongs to or a
small PR of its own; until that merges, record it on its issue.

- **The issues and the todo board** (section 3): what is open, who has taken what, what waits for the owner, and in
  which order. Nothing that changes from day to day goes into a file.
- [README.md](README.md): what the player is, the code layout, how to run it. [tests/README.md](tests/README.md):
  where a test goes. [dev/SPEC.md](dev/SPEC.md): how the player behaves (hard rules H1-H9 in section 0, open
  contradictions in section 17; some PR references in it are stale, #272). [docs/adr/](docs/adr/README.md): decisions
  that tests enforce. An area's own README for that area (section 7).

"The owner" is the GitHub account `bezvozni`, who owns the repository and listens to the player.

**In someone else's fork.** CONTRIBUTING.md sends contributors' agents here. In a fork, "the owner" is the fork's
owner, and sections 3, 4 ("Who writes to GitHub", "Who may merge", "A merge to `main`") and 9 apply to
`bezvozni/adhd-player` only. Make one change per branch, open the PR into `bezvozni/adhd-player` only when the
contributor asks, return its link, and keep the contributor's accounts, history and media local.

## 1. Start a session

1. Check the carousel block version the way the block says.
2. Read the open work. On the owner's PC, where the personal `gh` login is off limits, send the same paths to
   `https://api.github.com/` without a token (the repository is public) or read them through the bot.

   ```
   gh api 'repos/bezvozni/adhd-player/pulls?state=open' --jq '.[] | [.number,.draft,.head.ref,.title] | @tsv'
   gh api --paginate 'repos/bezvozni/adhd-player/issues?state=open&per_page=100' \
     --jq '.[] | select(.pull_request|not) | [.number,([.labels[].name]|join(",")),.title] | @tsv'
   gh api 'repos/bezvozni/adhd-player/commits/main/check-runs?per_page=50' --jq '.check_runs[] | [.name,.conclusion] | @tsv'
   ```

3. On the PC, also run `python -B project_board.py list` (section 3), and read
   `<project>/private/adhd-player.AGENTS.md` if it exists.
4. Read the issue you take, all its comments, and the files its area names (section 7).

## 2. How the owner wants the work organised

- **One topic, one chat** (2026-12-29). A topic is one thing the owner wants: one issue, or the few issues they raised
  as one. Each topic gets its own chat, thread or session, so topics run in parallel and each keeps its own history.
  A session busy with one topic does not take on another because it is already open or already reaches the owner's
  PC. It captures the new topic (below) and hands it on: where the harness has a coordinator, ask it for a new
  thread; otherwise give the owner a brief to paste into a new chat, as the carousel block says, starting with
  «Сначала прочитай AGENTS.md репозитория и следуй блоку carousel-core-rules», then the issue link and what to
  return. These rules are for the player: a topic about anything else never becomes an issue, comment or commit here
  (section 8); tell the owner where it belongs.
- **One change, one issue, one branch, one PR** (2026-12-04, and the carousel block). A request that splits into
  independent changes gets one of each per change. A change that needs another unmerged one branches from it and says
  so in its PR. GitHub reads `Closes #n` only on a PR into `main`, so retarget a stacked PR to `main` before it
  merges. When the lower PR squash-merges, merge `origin/main` into the next branch before squashing that one; in
  add/add conflicts keep the branch side (`git merge -X ours origin/main`), and a fresh reviewer checks the result.
- **Capture first** (the "developer with ADHD" mode, 2026-11-26). The owner sends ideas in any order and mixes topics
  in one message. Read each message in full and put every distinct request on its issue before you implement anything.
  Search the issues first, closed ones included:
  `gh api -X GET search/issues -f q='repo:bezvozni/adhd-player is:issue <words>'`. A repeat or a clarification
  becomes a comment on the existing issue (ask the owner before reopening a closed one, unless a fixed bug came back),
  and a new wish gets a new issue with a short concrete title and no M-number. A superseded or cancelled wish keeps
  the reason on its issue, with a link to what replaced it. Then say in a line or two what you captured, with links,
  and what is still active. Answer simple questions directly.
- **Every wish becomes an issue at once, whoever hears it** (2027-01-01, #562). The owner wants everything they write
  on the board, also what nobody works on yet. Whoever reads the owner's message captures it in the same turn, before
  answering or passing it on: a coordinator, a thread busy with another topic, a reviewer. Passing a message to
  another chat or thread is not capture. Ideas, remarks for later, questions that imply a wish ("do the tests catch
  this?") and decisions given in passing count; a wish you argue against or cannot do yet is captured too, with the
  open question and `waiting-for-owner`. When unsure, capture: a duplicate costs less than a lost wish. Every
  complaint is captured with its local time, and the logs of that minute are checked before anyone answers why
  (2026-12-31). The reply that captures a wish links its issue.
- **Keep the active task.** You own capture, order and continuity: keep the issue numbers and links yourself and never
  ask the owner to track them. Work on one change at a time; a new idea goes to the issues and does not displace it.
  Switch only when the owner changes the priority or says stop, or on a real blocker, and first leave the last
  verified result and the next step in a comment on the issue you leave. A stop pauses implementation, delegated work
  included; capture goes on. Before you close a task, read the owner's new messages and check each against the issues.
  When the owner asks "where were we?", answer from GitHub, not memory: the open draft PRs and `wip:` labels with the
  last checkpoint comment on each issue, the `waiting-for-owner` issues, and the next issue by "What to take next".
- **From a wish to a result.** Record on the issue one thing the listener could see or hear when it works, and keep
  apart a draft, a passing test, a merged change, a change the live player has picked up (section 4) and a result the
  listener has heard. Ask one concrete question only when two plausible readings would give the listener different
  experiences; settle routine implementation choices yourself. Turn the wish into a test when it can be measured, for
  example "small covers look blurry on my big screen" became "a 48×32 image occupies at most 48×32 physical pixels at
  1× and 2× density" in the page tests. For a question of taste, give the listener a short example to try.
- Code, docs, issues and PRs are in English; the owner writes in any language.

## 3. The todo board

The owner's todo list is a private GitHub Project that only the owner's login opens; on the PC the git-ignored
`cache/project-board.json` names it. The player's cards are this repository's issues, in a view filtered to this
repository; leave alone any card that is not an issue of `bezvozni/adhd-player`. The statuses are Todo, In Progress
and Done. The issues hold the details and the continuation checkpoints. Write issue titles and bodies so the owner
understands them on the board.

**Agents do not edit the board.** Its own workflows, set up with the owner's login on 2026-12-29, move the cards from what
happens on the issues and pull requests:

| On GitHub | On the board |
|---|---|
| an issue is opened (or reopened) | it is added as Todo (reopened: back to Todo) |
| a PR whose body says `Closes #<n>` is opened into `main` | #n moves to In Progress |
| that PR merges, or the issue is closed | the card moves to Done |
| the owner drags a card to Done | its issue is closed |

The auto-add workflow takes the one auto-add slot of the owner's plan. A PR that links an issue that is already
closed moves its card back to In Progress; tell the owner when that happens. The owner may also edit an issue,
comment or drag its card: read the issue again, with its state, labels and comments, before you resume and before you
merge, and carry their changes into your next step.

So any agent, a cloud session that cannot open the board included, moves its card by working in this order:

1. Before you take an issue, read the open draft PRs, the files each one changes
   (`gh api repos/bezvozni/adhd-player/pulls/<n>/files`) and the issues labelled `wip:*`. If another agent's PR or
   `wip:` issue covers the same files, do not take the task; tell the owner which PR or issue holds them. A `wip:`
   label with no open PR or pushed branch for more than 14 days is stale: ask the owner on the issue whether to drop it.
2. Take it: put the label `wip:<agent>/<issue>` on it, with the agent and issue of your branch, for example
   `wip:claude/259` for `claude/259-one-agents-file` (GitHub creates a missing label):
   `gh api -X POST repos/bezvozni/adhd-player/issues/259/labels -f 'labels[]=wip:claude/259'`. A PC agent sets it
   through the bot if the bot can; if not, the draft PR alone marks the issue as taken, and the PR says so in
   `## Отклонения`. Do not change an issue's assignees. Research with no branch takes the label too, ends with its
   result in a comment on the issue, and then removes the label. A reviewer takes no label.
3. Open the draft PR right away, before the work is done, with `Closes #<issue>` and the files you plan to change.
   Update the file list when the plan changes.
4. Interrupted, blocked or switching: comment the last verified result and the next step on the issue, remove your
   label, and write in the PR that the issue is free again. No workflow moves a card back to Todo, so tell the owner
   when one should go back.
5. After the merge or rejection, remove the label:
   `gh api -X DELETE 'repos/bezvozni/adhd-player/issues/259/labels/wip:claude%2F259'`.

**Waiting for the owner.** Ask the question in a comment on the issue and add the label `waiting-for-owner`; the
owner finds these issues by that label. Remove it when the owner answers, and record the answer on the issue. Do not
take the part of an issue that waits. A question still open when its PR merges goes on a `waiting-for-owner` issue
(add it to #270 or open one) and is linked from the PR's `Left for the owner:` line, because the merge closes the PR's
issue.

**When GitHub is out of reach.** If an issue, comment or label cannot be written (GitHub down, access refused, the bot
failing), tell the owner at once and list the wishes not captured yet. They stay pending in the chat until their
issues exist; keep no local task list. When GitHub is back, read the issues again and capture them.

**What to take next.** Issues labelled `urgent` first; an agent adds `urgent` when an issue breaks on a date or keeps
the music from playing, and says why on the issue. Then the board's Todo order, if you can read it. Otherwise issues
that need no answer from the owner, defects before ideas, with an index issue (such as #110) giving the order inside
its group. The cards #14-#32 came from the old repository (#15-#32 carry an M-number in the title) and stay open until
the owner closes them: the owner asked this for the recommendation cards on 2026-12-06, and the others are not closed
or rewritten without the owner either.

**Reading the board on the PC.** Run `python -B project_board.py list` at the start of a session and again before you
take an issue. It reads the board through the `gh` login that the binding `cache/project-board.json` names
(`gh_config_dir`), and that read is the only use of that login. If the binding names no `gh_config_dir`, do not run
it: `gh` would use the owner's personal login. The file is git-ignored, so a new worktree has none: copy it from the
main checkout. `list` refuses a project without a text field named `Agent` or with another title than the binding's,
although nothing here writes the field. It shows the plain issues under `inbox`; an issue whose body holds the marker
`<!-- music-that-works:` is listed under `cards`, or not at all when the marker is only quoted, so check such an issue
on GitHub before you report it missing from the board. If an open issue of this repository is missing from the board,
tell the owner: auto-add should have caught it. With `repository: bezvozni/adhd-player` in the binding every write
command is refused, because the repository is public; they write M-numbered cards only for a private repository or a
`drafts: true` binding, as on a fork's own board.

## 4. From an issue to a merge

### Who writes to GitHub

- **Cloud sessions** push branches, open draft PRs, set labels, comment, mark PRs ready and squash-merge through the
  Claude GitHub App. GitHub shows this work as the owner's login `bezvozni`, so GitHub review approvals are impossible
  (author and reviewer are one account); the review goes into the PR body. A cloud session cannot open the board
  (GraphQL is refused), download Actions artifacts (read the job logs instead) or push tags.
- **PC agents** write only through the workspace bot, as the carousel block says. Run it with `--help` first; its last
  known forms are `push <owner/repo> --dir <checkout> --branch <b>`, `pr <owner/repo> --head <b> --base main --title
  "..." --body-file <md> --session withheld` and `issue <owner/repo> --file <md>` (first line is the title). If
  `--help` shows no `issue` command, opening an issue is a step the bot cannot do (carousel block). The bot cannot
  delete a branch, close a PR or set an assignee. The last time it merged, it needed the PR marked ready by the owner,
  green checks, and an approval from the bot's reviewer app sent by a session other than the author's.
- The owner's agents push branches to `bezvozni/adhd-player` itself, not to a fork. CONTRIBUTING.md is for outside
  contributors: its branch `my-change` and a body without `Closes #n` and the version line fail
  `Carousel core rules`, and `visual:update` does not run for fork branches.

### Steps

1. The issue exists and you have taken it (section 3).
2. Branch `<agent>/<issue>-<what>` from a fresh `origin/main`, with at least two words after the number:
   `claude/247-current-year-seeds`. If the platform names the branch, keep its name and say so in `## Отклонения`.
3. Open a draft PR with your first commit, or say in `## Отклонения` why it came later. Body, in this order:
   `Closes #<issue>`, `Правила: carousel-core-rules v<version>`, `## What the listener wanted`, `## What changed`
   (with the files), `## How to check it` (each command with the expected and the observed result, then a
   `Still for a listener:` line and a `Left for the owner:` line), `## Review`, `## Who did what`, `## Отклонения`.
   [The template](.github/PULL_REQUEST_TEMPLATE.md) has only the first three sections.
4. `## Who did what` is a table `Step | Who | Harness | Model | Effort | Session`, one row each for writing, review,
   every fix or merge of `main`, re-review and merge.
5. Every commit ends with `Harness: ...`, `Model: ...` (`unknown` when you do not know it), `Effort: ...` and
   `Session: withheld`, and `## Отклонения` says why the session is withheld (section 8). Author and committer
   emails are noreply addresses.
6. A separate, fresh session reviews: a subagent with no context, or a review prompt you give the owner (PR link,
   what to check, what to return). The verdict goes into `## Review` as `First review: ...`, `Second review: ...` after
   fixes, and `Nits left as they are: ...`. After you merge `main` into a branch to resolve a conflict, a fresh
   reviewer compares the resolution with both parents and reruns every suite.
7. Mark the PR ready, then squash-merge with an explicit message: the PR title plus ` (#<PR>)`, and a body of
   `Closes #<issue>` followed by the merging agent's own `Harness:`, `Model:`, `Effort:` and `Session: withheld`
   lines (the merge API takes `commit_message`). No check reads this message, so keep any `Claude-Session:` trailer
   or session link out of it yourself. If you cannot set it, say so in `## Отклонения`.
8. Remove your `wip:` label, and comment the result on the issue or link the PR's `## How to check it`, so the issue
   alone tells a later agent what was done.

### What the CI checks reject

- `Carousel core rules` (`.github/scripts/check_agent_rules.py`): a branch that is not `<agent>/<issue>-<word>-<word>...`;
  a PR opened as ready instead of draft (checked only on the `opened` event); no `Closes #n`, or one that names
  another issue than the branch; no `Правила: carousel-core-rules v<version>` line, or one older than the marker in
  this file. `## Отклонения` turns only the branch and draft failures into warnings. Try a branch name and body before
  opening the PR:

  ```
  printf '%s\n' '{"action": "opened", "pull_request": {"head": {"ref": "claude/247-current-year-seeds"}, "draft": true, "body": "Closes #247\nПравила: carousel-core-rules v2026-12-09b"}}' > /tmp/event.json
  python .github/scripts/check_agent_rules.py /tmp/event.json AGENTS.md    # "Carousel core rules: OK"
  ```

- `No personal data` (`.github/workflows/privacy.yml`) reads the PR's commits and added lines only, never PR bodies,
  issues, comments or the squash message, and an edited body does not rerun it: check those yourself.

### Who may merge

- The carousel block: a PR merges only after the owner's explicit yes, with no auto-merge.
- On 2026-12-15 the owner allowed cloud sessions to merge their own PRs once a fresh review has passed and every check
  is green, without asking each time (recorded in #234 `## Отклонения`). A PC agent merges only on the owner's yes for
  that PR. Ask first anyway before a merge that changes the exe shell or the worker in a big way.
- `main` requires the checks `Playback guard`, `Python unittests`, `Player page contracts (node)` and Visual `Report`
  to pass (the owner's choice of 2026-12-31, #434); GitHub enforces no review, so the merging agent checks the review
  and the other checks.

### A merge to `main` reaches the owner's live player

- As of 2026-12-29 the live player is `ADHDPlayer.exe`, with its data in the `player\` folder the exe unpacked beside
  itself. [updates.py](updates.py) checks `main` every 10 minutes (`EVERY`); in a git checkout it fast-forwards, and
  in the exe's folder it needs a read-only token (`github-token.txt`; without one nothing updates, #176).
- It looks at everything between the player's commit and `main` at once. When none of it needs a worker restart
  (`classify()`: `player.html`, `ui/`, `app/`, `*.md`, `docs/`, `dev/`, tests, `.github`, `experiments/`, the exe's
  sources under `desktop/windows/exe/`), `auto_web`, on by default, applies it and the open page swaps itself in place.
  Once any pending commit needs a restart (any other file, an unknown kind included), nothing applies by itself, later
  page commits included, unless `auto_core` is on; it then applies everything at the player's start or after a quiet
  minute, never at a track change (#368). With the tray's «Агрессивные обновления» on (`aggressive`, #444, rule U25),
  main is checked every minute and every update applies at once, a worker restart mid-track included; a restart that
  failed keeps its back-off. From the first write of an update that needs a restart, the old worker serves the page, its
  blocks, the `app/` files (the video frame included) and their versions as they were before it
  (`updates.page_snapshot`, #455), so neither the open page nor a reload or a new window gets the new interface before
  the new worker serves it; a page-only update written meanwhile waits for that restart too. Updates install
  themselves (the owner, 2027-01-01, #486): `auto_web` and `auto_core` are on by default, the window draws no update
  pill, and the tray's «Обновления» holds only the versions, what is under way and the «Агрессивные обновления» box, no
  buttons; the other settings stay in `state/update-settings.json` for whoever edits it. The owner turned all three
  automatic settings on (2026-12-31), and the owner's own settings live on the PC.
- A push to `main` that changes anything under `desktop/windows/exe/` or `.github/workflows/windows-exe.yml`, a comment
  included, publishes a release `exe-<12 hex digits of the commit>` marked latest. Without «Агрессивные обновления» a
  running exe downloads and checks it quietly and swaps it in when the listener quits, or at the next start before
  anything opens, so the music is never cut for it (#485, `SelfUpdate.Stage`/`SwapStaged`). With the tray's «Агрессивные
  обновления» on, the exe asks Releases every minute and swaps to a new release at once, mid-track too (#444); a swap
  that failed waits 10 minutes before it is tried again by itself. The exe no longer reads `auto_exe` (#486). Hand-made
  `exe-v*` releases use `--latest=false`, and the exe ignores them.
- So merge only reviewed, green PRs, and merge them in bursts so the player updates rarely. In a burst most Visual
  and Windows exe runs on `main` show "cancelled"; read the run of the last commit.

## 5. Checks

Before you edit, run the tests of what you change (tests/README.md maps modules to `tests/<area>/`, for example
`~/venv-adhd/bin/python -B -m unittest discover -s tests/sources -t .`) and record a failure that is already there.
Before the PR, run everything below. CI uses Python 3.11, the version the exe ships.

```
python3.11 -m venv ~/venv-adhd
grep -v '^sentence-transformers' requirements.txt > ~/req-ci.txt   # torch is gigabytes; no test imports it
~/venv-adhd/bin/pip install -r ~/req-ci.txt
~/venv-adhd/bin/python -B -m unittest discover -s tests -t . -p "test_*.py"
~/venv-adhd/bin/python -B -m unittest discover -s .github/scripts -p "test_*.py"
node tests/page/test_player.cjs              # Node 22, as CI; must print "Browser contracts passed"
python .github/scripts/check_adr.py
python .github/scripts/check_privacy.py origin/main HEAD    # sees only committed lines
cd tests/visual && npm ci && npx playwright test             # how the window looks; about 3 min
```

- Run the Python suite inside a git checkout: several tests call `git ls-files` (in a plain export, run
  `git init && git add -A && git commit` first).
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
| Python unittests, Player page contracts (node), Worker answers while busy (Windows) | `tests.yml` | every PR, push to `main` |
| Playback guard (#434: start, skips and stalls in real Chromium against a worker as slow as the live one) | `playback.yml` | every PR, push to `main`, manual |
| States, part 1-4 of 4, Frames (#491), Report, Findings | `visual.yml` | every PR, push to `main`, every 3 h, manual |
| ADR verification links | `adr.yml` | every PR, push to `main` |
| No personal data | `privacy.yml` | PR opened, reopened, synchronize |
| Carousel core rules | `agent-rules.yml` | PR events, `edited` included |
| build | `windows-exe.yml` | PRs touching `desktop/**`, root `*.py`, `player.html`, `app/**`, `sources/**`, `platforms/**`, `rules/**`, the workflow itself or `tests/desktop/test_exe_*.py` (not `ui/`); every push to `main`; `exe-v*` tags; manual |
| The exe on Windows, Findings | `exe-live.yml` | PRs and pushes to `main` touching `desktop/**`, `server.py`, `page_bus.py`, `volume_events.py`, `worker.py`, `updates.py`, `volume/**`, `player.html`, `tests/exe/**`, `.github/workflows/exe-live.yml`; 4 times a day; manual |
| wpf-volume-scale (the native volume scale prototype, #352) | `native-ui-prototype.yml` | PRs touching `experiments/2026-12-native-desktop-ui/**` or the workflow itself; manual |
| (records baselines) | `visual-baselines.yml` | the `visual:update` label, branches of this repository only |

## 6. Continuous tests and the task loop

- **Visual** ([tests/visual/README.md](tests/visual/README.md), ADR-0006): scheduled runs take new random walks per
  window. A failed scheduled or `main` run opens issues labelled `visual-finding` and `agent-ready`
  (`tests/visual/support/findings.mjs`). A known failing claim is marked `known: { '<claim>': <issue> }` in
  `states.spec.mjs`. `layout.spec.mjs` measures how the window uses its room at many window sizes (empty area,
  texts over texts, cut texts, #378); its known failures are `KNOWN` marks with their issues in that file.
- **Exe live** ([tests/exe/README.md](tests/exe/README.md), ADR-0007): only on a CI Windows runner
  (`@live.ONLY_ON_CI`); on the owner's PC they would skip, pause or quieten the music. `tests/exe/findings.py` opens
  issues labelled `exe-finding` and `agent-ready`.
- **The live self-test** ([tests/soak/README.md](tests/soak/README.md), #565): on the owner's PC, against the real
  player (the owner, 2027-01-02). While the owner listens, `python -B -m tests.soak.watch` reads the live player's logs
  and the Windows peak meter of its sound, never touching the player, and files findings through the workspace bot;
  the `soak-findings` workflow labels the bot's marked issues `soak-finding` and `agent-ready`. While the owner does
  not listen, a robot drives a copy of the player, never the live one (robot skips would teach the picks and reach
  the services), once the copy exists (#617).
- **The task loop** is a scheduled agent run, set up by the owner outside this repository, that turns open
  `agent-ready` issues into draft PRs and never merges. Its labels are `agent-loop`, `agent-reviewed` and
  `agent-changes`; its reviews are COMMENT reviews, with the verdict in those labels and `Who did what`. Its
  instructions are `github-workflow/LOOP.md` in `bezvozni/agentic-carousel`; if you cannot read it, ask the owner.
  Whether it keeps running is the owner's call. When a finding does not reproduce on current `main`, comment on the
  issue and remove `agent-ready`, or the loop takes it again every run.

## 7. Area rules

Read the listed files before you change an area. A rule with a date is the owner's decision.

- **Playback never breaks** (2026-12-31, the owner's foundation rule, #434). Whoever changes the code, and however
  often, the music starts at once, a skip sounds at once and a playing track never stalls; the next thing that must
  never break is the recommendations. Every change that can touch playback keeps the playback guard green
  (`tests/visual/playback/guard.mjs`, check `Playback guard`), with the page contracts, the Python suite and Visual.
  Never weaken a limit of the guard, skip it or mark it known to get a change in: fix the change instead, and ask
  the owner if the limit itself seems wrong. dev/SPEC.md H10.
- **Process and page.** dev/SPEC.md sections 1 and 12, `server.py`, `player.py`, `player.html`, `page_bus.py`. One
  worker serves 127.0.0.1:8791; `cache/worker.lock` keeps it single. The port, the lock, the player folder and the
  database path live in `player_paths.py` (#337), which imports nothing from the player; the exe, `keys.py`,
  `updates.py` and `desktop/__init__.py` keep copies of the address, because installed exes start or load them by
  path, and `tests/repo/test_player_paths.py` fails when a copy differs, when a file of the player's Python writes
  the port again, computes the folder from its own `__file__` or builds a `music.sqlite` path, or when a file started
  by path loads `player_paths`. Only the newest active page gets key commands, except that the exe's page also takes
  a skip straight from the keys while its music sounds (#540, `KeyCommands.cs`; the worker's copy is then dropped).
  The volume owner thread starts before the HTTP server, and the page talks to it on `GET /api/volume/state` and
  `POST /api/volume/page` (dev/SPEC.md section 9). A module that `music.py` imports at load time must not
  `import music` at its own load time (`music.py` runs as `__main__`; `tests/repo/test_music_load_imports.py`).
  `tests/repo/test_worker_contracts.py` pins every route with the function that answers it, the requests, answer keys,
  body keys and actions the exe relies on, the page's commands with who sends them, the volume key's commands that the
  volume owner takes, and the answer keys `keys.py` reads (#334, #348): moving a handler changes its `ROUTES` entry on
  purpose, and a route that the exe, `keys.py`, the page or CI names, a key or action of the exe or the keys, or a
  command cannot disappear unnoticed. An installed exe keeps its copy of the shell, so an entry for what it calls stays
  after the exe here stops calling it.
- **UI.** [ui/README.md](ui/README.md), [dev/vite/README.md](dev/vite/README.md). The window is an indicator: the
  listener controls the player with the two keys and config files, not by clicking in the window (2026-12-29, #266).
  The click targets that exist today (Play/Resume, timeline zoom, card details) stay until an issue removes them;
  nothing the tray menu does is also a click in the window (2026-12-31, #563: the Drive row and the ffmpeg row are
  text that says to act in the tray; `testNoWindowClickForWhatTheTrayDoes`). Layout and design stay in code, not in config, and agents make the design
  choices themselves, except animations, which need the owner's agreement first. Never edit the
  `<script id="live-host">` at the top of `player.html`: a change reloads every open page on deploy and interrupts the music.
  No scrolling anywhere, no CSS gradients, box-shadows or filters (the page tests enforce it; a filter is redrawn on every
  frame, #491), no in-page volume slider
  (dev/SPEC.md H6, 11.1-11.5). The current-track card drops its lines as the track plays, by design (2026-12-08;
  `tests/visual/support/truth.mjs`: `KEPT_UNTIL` on the timeline, where a status stays readable for as long as the card
  shows, #268; in the playlist whole rows go from the bottom,
  measured, and the title with the artist takes two lines at most, #112; while the status has text, the card keeps its
  row, #113). Web plus Vite for live editing (2026-12-13).
  No picture or video is ever drawn larger than its source, on a dense display either (the owner's standing rule,
  2026-12-31, #408): take a sharper source, and when there is none, show it at its own size. `tests/visual/support/sharp.mjs`
  judges it in every visual state. Videos show no black bars (2026-12-31, #376).
- **Volume.** [dev/volume-flow.md](dev/volume-flow.md), `volume/flow.py`, `volume/owner.py` and the volume block in
  `player.html` (ADR-0009). Every automatic change is inaudible, and the player is never louder than the listener's
  level (2026-12-04); the one audible effect is the skip's wind, which only lowers the track left (2027-01-01, #503,
  dev/SPEC.md 2.1). The player never moves the Windows volume by itself (2026-12-31, #442, ADR-0013): the Windows
  volume is the listener's maximum, the gain stays at or under 0 dB (it drains unheard, faster the louder the music is
  heard and slower the quieter, 2027-01-01, #583), and the only Windows sets are a tap's raise that
  needs Windows and, for keys older than #443, a held key's step. The worker's owner thread (`volume/owner.py`) is the
  only writer of the Windows volume: the keys only send it commands and never set Windows themselves (#443); the page
  applies the gain it publishes and reports what sounds, and `tests/volume/test_one_writer.py` fails on a second writer
  or a copy of the rules in the page. Put a new volume rule into `volume/flow.py`, with its test in `tests/volume/`, not
  into the page or `keys.py`.
- **Keys.** `desktop/windows/hotkeys/keys.py`, the README table, dev/SPEC.md section 10. Raw Input, listen only: left
  Ctrl is volume and only adds (a tap is louder; a press of 500 ms or longer does nothing, and the listener lowers with
  the Windows volume, 2026-12-31, #443), right Ctrl skips as it goes down (2027-01-01, #575: a press is answered at
  once; a quick second tap restores the previous track, and another key going down while it is held sends `altxundo`,
  which takes the skip back), and held 600 ms it sends `skimstart`, then `skimstop` as the press ends (#545), each to
  the exe's key window first like a tap (#551): the worker passes them only to a page whose poll says `skim=`, and any
  other page gets `pausetoggle` in place of `skimstart`. The page skims on from the press's own skip, and a hidden
  window takes that skip back before it pauses. The volume key only sends `volup` to
  the worker and never presses the Windows volume keys or sets the Windows volume, so Windows shows no flyout (#278);
  its corner label says what the worker answered (agents choose the wording, 2026-12-30). The worker still answers
  `voldown` and `volcancel` from keys older than #443. Another key, a mouse button or the wheel while the volume key is
  down, or a key or a mouse button already held as it goes down, cancels the tap. Over administrator windows the helper
  hands over keys only, so Raw Input hears no mouse there (dev/SPEC.md section 10). A key whose release never came is
  forgotten (#261), a handed one also when it stops repeating. Notes about Alt+X/Alt+C, F6/F7 or AutoHotkey are obsolete
  (AutoHotkey dropped 2026-12-08); the name "Alt+X" lives on in the skip-and-undo gesture (`altxGesture`, `commitAltx`,
  dev/SPEC.md 2.3).
- **Exe, runtime and updates.** [desktop/windows/exe/README.md](desktop/windows/exe/README.md), `updates.py`, ADR-0002,
  -0003, -0005. Windows only, no Mac or Linux builds (2026-12-07). One exe that unpacks once beside itself
  (2026-12-05) and carries no ffmpeg, rclone or Python (2026-12-14/15). The update token is read-only and stays on the
  PC (2026-12-07). The shell is C# 5, built by Windows' `csc.exe`. CI fails an exe over 5 MB. Packages change through
  `desktop/windows/exe/runtime-requirements.txt` and `python desktop/windows/exe/build.py --lock`. Every non-page
  control lives in the tray menu (2026-12-08). The exe draws the volume strip itself (`VolumeStrip.cs`, 2026-12-31,
  #425: no volume drawn by the web, and the window shows where the web part ends): the shell tells the page before
  its scripts run, and only then does the page hide its own strip, so an older exe and a browser keep the page's.
  One module owns every update (2026-12-31, #330, ADR-0011, Proposed): its rules are pure functions in
  `updater/rules.py`, each with a pinned test in `tests/updater/`, invariant walks and a mutation gate. Put a new
  update rule there; until the switch (step 19 of #330) `updates.py` decides, so a change to a moment goes into both,
  and the player imports `updater` only for `music.py`'s first lines, which finish or undo a half-done swap as a
  worker starts (`updater/boot.py`, #435), and in the restart helper started with a stage
  (`updates.py restart <pid> --stage <dir>`, `updater/helper.py`, #581: it writes the stage after the old worker exits,
  checks the new worker's health and rolls back; nothing starts it before the switch). A page may report with each poll
  `caps`, `paused` (the listener's own pause, never a stall), `ahead_s`, `left_s` and `pos_s`, and with an event or its
  goodbye (#596): `page_bus.pauses()` feeds rule U3 (`updates.pause_moment`), a page that reports counts as able to
  say it is silent (U1), and the poll's answer carries `start_paused` (U19), false until the module swaps in a pause.
  So a page sends `caps` only where its `playing=1` is reliable (not a guest or preview page), and every poll carries
  `paused`; a page that says it sounds after its pause began counts as playing. The player's page does so (#599,
  `reportFields()`), and its goodbye carries the last report. A page left in the listener's pause notes it in
  `localStorage` and, when it opens again within two minutes, asks with `start=1`, which the worker answers at once;
  the track starts meanwhile and only `start_paused: true` pauses it, so every other start is as before.
- **Moments.** `moments/` (#542). The owner wants to skim as fast as they like and recognize each track in a glance
  (2027-01-01): every recording keeps its start and its signature moments (the passages that surely identify it: a
  chorus, a hook, a riff), and the finder of those moments is a module of its own that keeps being improved.
  `moments.find()` is its one entry: ranked moments, each with the sources that placed it (head, repeats, beats,
  YouTube's "most replayed" curve when the caller has one). A change to what it finds bumps `moments.VERSION` and is
  measured with `python -B -m moments.eval` before and after; its tests are `tests/audio/test_moments.py`.
  Snippets (#543): `snippets.py` keeps each archived recording's moments, 3 s each, as one small Opus file in its own
  store `cache/snippets.sqlite` (`player_paths.SNIPPETS`, about 6 GB for the archive). `audio_features.py backfill
  --snippets` cuts them from the bytes it downloads anyway; `--snippets-only` (no models) cuts the rest, reading the
  disk cache's copy before Drive. A new `moments.VERSION` changes `SNIPPET_RECIPE`, so a pass re-cuts them. Each
  option of `/api/next` carries its `moments` from that store (`player._moments`, read-only, never waiting on a lock),
  and the skip wind lands on them (#556).
- **Drive audio and the archive.** `drive_audio.py`, [dev/recommendation-archive.md](dev/recommendation-archive.md),
  [dev/drive-connection.md](dev/drive-connection.md), ADR-0003. A Drive failure makes a track unavailable and never
  plays a substitute (H2). `drive_audio` refuses a file whose parent is not the configured folder. The audio archive
  keeps downloading while the page is open; only metadata collection (`collect_loop`) yields to listening
  (2026-12-02). The archive gets audio only through `audio_download.py` (#624): directly over the PC's own
  connection with yt-dlp and no account cookies, paced so YouTube does not block the address (a few at a time, a gap
  between starts, a long pause for every direct download after a bot check). The owner chose this on 2027-01-02,
  after the separate local route service gave no lease for 25 days (#427); that service is used only when
  `download_paths` in `state/recommendations/settings.json` names `route`, and its silence falls through to the
  direct path. Never restart or reconfigure that service or import its code. Never publish or reconfigure the player's Google
  OAuth app; that is the owner's call (#270). [dev/drive-pilot.md](dev/drive-pilot.md) and
  [dev/recommendation-preparation.md](dev/recommendation-preparation.md) are dated history.
- **Data.** `data_scopes.py`, dev/SPEC.md section 14. Every new table needs a scope, or
  `tests/core/test_data_scopes.py` fails. Read a copy of a live database with `file:<path>?immutable=1`; never test
  against it.
- **Sources.** `sources/`, `worker.py`, dev/SPEC.md section 7; tests in `tests/sources/`. Retired modules stay in
  `sources/` without a schedule until the owner decides (#171).
- **Selection and recommendations.** `player.py` `selection_mode()`, `retention.py` `pick_by_source`, `play_queue.py`,
  [experiments/2026-12-recommendations/README.md](experiments/2026-12-recommendations/README.md), `selection/bench.py`.
  Playback must never break, and right after it recommendations must never break, whoever edits the code later
  (2026-12-31): a change here comes with a test that fails when the picks regress. The recommendations guard
  (`tests/queue/test_recs_guard.py`, #439, in the required Python suite) runs the real selection for a synthetic
  listener with a known taste and fails when the picks follow it less than the pinned floor; never lower a floor to
  get a change in, and ask the owner if a floor itself seems wrong (as with the playback guard). New recordings reach the picks only
  through the archive (`recommendation_archive.py`); when none arrived for a day while recordings wait, the window's
  Drive row and `worker.log` say so (`stall()`, #430), because a silent three-week stall once made the picks stale.
  The listener skips tracks with vocals (2026-12-31, #447): `pick_by_source` puts a track whose vocals are known from
  stored evidence (`rules/vocal.known`) after all the others and marks it `vocal_last`, which keeps it out of the
  queue's high/low alternation (`play_queue.stake_key`); an artist the listener holds well keeps their sung tracks.
  Nothing is dropped, so a song still plays when nothing else is ready, and it is no score penalty, which the low
  turn of the alternation would admit. The worker stores the evidence in the background (`worker.label_vocals`:
  recent plays, then the downloaded copies, then the whole playable archive a chunk at a time, #474). A
  pick never asks the network, and a broken vocal record never stops it.
  The timeline's bars show the chance that the listener keeps a track (2026-12-31, #469): `retention.pick` adds
  `keep_chance`, fitted from the bet on their latest plays (`keep_fit`; its level follows the latest few dozen plays,
  and a track with little evidence shows 50%, #537), and a broken fit leaves the pick without it.
  The timeline is a bar chart of fixed height whose top is the highest chance shown in this listening session
  (the owner, 2027-01-01, #501; it refines #483's tallest visible bar).
  Tracks the listener kept come back (2027-01-01, #490): a third of the options, rounded up, are kept tracks not
  started in the last 3 days (`player._favourite_rows`), because a track heard through is otherwise never offered again.
  The spares keep that share too (#553), so a skim past the options probes new sound instead of replaying.
  The picks also follow the listener's whole record of kept and skipped sound (#570, `retention.taste`), because a
  skimming session is nearly all skips; a volume raise counts as kept (the owner, 2027-01-01).
  The options leave out new recordings as far in sound from that record as the farthest half of the measured archive
  (#616, `player._near_only`), because the owner found most of the archive junk; nothing is deleted without the owner.
  The player's main job is that the listener hears tracks through (the owner, 2027-01-01, #566): the finish rate
  (`retention.finish_rate`, first on the algorithm panel; the bench's `finish_rate`) is its measure, and a PR that
  changes the picks states it before and after in `## How to check it`.
  Claude sessions own this code again (2026-12-09); the "Boundaries" in #14 ended when #40-#45 merged. Live selection
  is `source_only` (2026-12-13); `MUSIC_SELECTION_MODE=full` brings back the other signals, and only the owner
  changes this. H1: a track shown in the queue will play. Measure real audio first, and judge variants on the offline
  bench before they touch `retention.py` (2026-12-06). Never use "this track has audio" as a feature: audio is kept
  mostly for tracks listened through, so it leaks the answer. Do not redo
  [dev/local-model-trials.md](dev/local-model-trials.md). ML models cannot be downloaded in the cloud; audio models
  run on the owner's PC. The algorithm panel's wished-for backend fields are #271.
- **Platforms.** `platform_scope.py` and the README "Sources" paragraph, kept in step by
  `tests/repo/test_docs_match_code.py`. YouTube Music, Spotify and SoundCloud are on by default (2026-12-08). A
  Spotify track plays only through an exact, verified twin recording (dev/SPEC.md 8.1).
- **Experiments.** [experiments/README.md](experiments/README.md). One experiment is one branch and PR; keep rejected
  variants, use synthetic data, keep media over 1 MB out of git. `experiments/lab/index.py` generates the index table.
- **Big changes.** No big-bang rewrite: spec first, then module by module (2026-12-08). A new ADR takes the next
  number after the highest in docs/adr/; 0004 is kept free, probably for the unpublished #66 work (see #66). Every
  production Python file has a module in the module map, `tests/repo/module_map.py` (the plan in #14, 2026-12-31):
  `tests/repo/test_module_boundaries.py` fails on a new file without one, on an import between modules that the map
  does not allow, and when a listed crossing disappears (#335). [ADR-0010](docs/adr/0010-module-map.md) says what each
  of the 14 modules alone owns and the rules for moving code: files started by path stay put, a moved module leaves a
  `sys.modules` stub at its old place, and the window-worker contract works both ways.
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
  accounts or database for tests, or put changes into its files. Reading its logs and the Windows peak meter of its sound, as the live
  self-test's watcher does (the owner, 2027-01-02, #565), touches nothing and is allowed. Develop in an isolated copy with synthetic state,
  synthetic media and separate test ports and profiles (2026-12-02). A merge to `main` is the only way a change
  reaches the player (section 4). Never touch the `<repo>.run/` copies the carousel block describes, or the Task
  Scheduler task `ADHD Player` that `desktop/windows/install-startup.ps1` registers (disabled, as last known).
- **The live player's data** (`auth/`, `browser/`, `cache/`, `state/`, `library/`, `dev/INBOX.md`, runtime folders)
  never goes into git (`.gitignore`, `dev/fork_check.py`). On the PC, never discard another session's uncommitted or
  untracked work, and never delete the git-ignored runtime of a checkout (no `git clean -x`).
- **`dev/INBOX.md`** is written by the running player into its own folder: `retention.py` `health` appends a dated
  note when skips stop improving the picks, and older lines from the retired `on_feedback` (#524) hold a time, an
  artist and title, tags and the listener's words. It is listening history: never quote it, its track names or its times on GitHub; restate a wish from it in your own words
  on its issue. A cloud agent cannot see it.
- **The owner's PC workspace** may hold private instructions in `<project>/private/adhd-player.AGENTS.md` (the carousel
  block), the older `PROJECT-CONTEXT.md` and `HISTORY.md`, and the bot. A cloud agent cannot see them. Where they
  disagree with this file or an issue, ask the owner.
- **Work that exists only on the PC.** Some tested work was never pushed, for example a Drive library module and an ADR
  for #66 (2026-12-14). Before you redo an issue whose `wip:` label has no branch or PR, ask the owner.
- **`bezvozni/agentic-carousel`** is the source of the carousel block (`protocols/CORE_RULES.md`), the collaboration
  rule and the task loop. A cloud session may have no access to it; the block in this file is the binding copy.
- **The old repository's history** and the experiment media are in the owner's private archive. Ask the owner if
  you need something from it.
- **Chat history.** Do not assume access to any earlier chat or agent session. If a decision you need is not here, on
  an issue or in a PR, ask the owner on the issue and record the answer there.
