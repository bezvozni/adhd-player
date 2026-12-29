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

## Developer with ADHD

The user named this mode on November 26, 2026. Use English for the mode, its rules, and development tasks. The user can send ideas in any order and mix topics in one message. The agent owns capture, prioritization, and continuity. GitHub is the development Kanban.

1. Read the bound GitHub board before starting or resuming work. Read each new message in full. Capture every distinct request on its card before implementation. Add a clarification to the existing card. When a later instruction supersedes one, record the change and link the cards. Answer simple questions directly.
2. Follow the shared rule in `<workspace>/agentic-carousel/protocols/DEVELOPER_COLLABORATION.md`: one change has its own branch, and this agent works on one change at a time. Another agent may have a different card In Progress. Take a card the way "Keep the Kanban board up to date" describes. Assignees stays the human account. New ideas enter Todo without displacing this agent's active task. After capture, return to the active item. A new idea is not an implicit instruction to pause or replace it; switch only for an explicit priority/stop instruction or an actual blocker with a continuation checkpoint. When the user changes the priority, first record what worked and the next unfinished step on the displaced issue, release it the way that section describes, and continue on the other change's branch. A request to stop pauses implementation, including delegated work. Capture can continue during a pause.
3. For each item, record the result the user wants and what would demonstrate it. Distinguish a draft, a passing test, a deployed change, and a result observed by the listener. Record any concrete blocker as soon as it is known.
4. After a batch of ideas, briefly acknowledge what was captured and what is active. The user can ask “Where were we?” at any time. Give the current task, next step, and anything that needs their decision. Maintain IDs and links yourself.
5. Before closing a task, check new messages against the board. Record the ID, result and evidence on the card and in the commit or PR. Use [project history](HISTORY.md) for consequential decisions when working in the parent workspace. Accepted work reaches Done the way "Keep the Kanban board up to date" describes. Preserve the reason when the user cancels or replaces an idea.

These rules apply to the music project. Capture a new unrelated topic for later routing. Follow the workspace rules for creating a separate chat or changing projects. Future changes to how we develop the player together belong in M11 or a linked item.

## From a wish to a pull request

The contributor can start with one sentence in their own language. The agent owns the technical steps. Keep the instructions, decisions and checks needed for the change in the repository so another model can continue in a fresh chat.

1. Record the wish on its GitHub card. Describe one thing the listener could see or hear when it works. If two plausible interpretations would produce different experiences, ask one concrete question. Handle routine implementation choices yourself.
2. From the directory containing this file, run the relevant check before editing. For the web page, start with `player.html` and `node tests/page/test_player.cjs`. For queue behavior, start with `play_queue.py` and `python -B -m unittest tests.queue.test_play_queue`. For how the window looks, or what it shows compared with what is heard, run the visual tests ([tests/visual/README.md](tests/visual/README.md)). Every test lives in `tests/<area>/`; [tests/README.md](tests/README.md) says which area a new test goes to. Use the [README](README.md) to find other components. Record an existing failure before diagnosing the change.
3. Make one change in the contributor's fork. Express the wish as a test when it can be measured. For a question of taste, give the listener a short example to try. After an interruption, record the last verified result and next action on the GitHub card.
4. Run the check again. Use the [PR template](.github/PULL_REQUEST_TEMPLATE.md) to draft the contributor's wish, the actual change, the evidence and what still needs a listener. The agent prepares the branch, commit and PR text. When asked to submit, open the PR from the contributor's fork and return its link. Keep personal accounts, listening history and media local.

**One branch per change.** Every separate change gets its own branch, created from the latest `main`, and its own pull request. Never commit to `main` directly. Do not bundle unrelated changes into one branch; when a request splits into independent changes, open one branch and PR for each. A change that needs another unmerged one branches from it and says so in its PR. Push and open PRs only through the agent harness's own GitHub integration (or the workspace github-bot apps), never with the owner's personal login. The owner set this rule on December 4, 2026.

For example, “Small covers look blurry on my big screen” becomes a size check. A 48×32 image in a wide column must occupy at most 48×32 physical pixels at both 1× and 2× display density. The offline browser suite exercises this case.

## Keep the Kanban board up to date

The board is the owner's private GitHub Project, and its cards are this repository's issues. The board owns current tasks and statuses; the issues hold the continuation checkpoints. A contributor can make a wish entirely in chat. They can also edit an issue or drag its card to another column on GitHub. On the PC, run `python -B project_board.py list` at the start of a session and again before taking a card: `inbox` lists the plain issues on the board with their status. An issue whose body holds the helper's marker comment is listed under `cards`, or not at all when the marker is only quoted, so look on GitHub before reporting such an issue as missing. Read the latest title, description and status from GitHub. Carry a person's edits into the next action.

The repository is public, so the helper only reads here: `list` works and every write command is refused. What an agent writes to GitHub goes through its own GitHub access, as the carousel rules above say, and follows "Nothing personal on GitHub" below.

- Split a mixed message into distinct wishes. Match each wish against the existing issues, closed ones included. A clarification becomes a comment on its issue. A new wish becomes a new issue with a short concrete title and an observable result in the body.
- The board's built-in workflows make the routine moves; nothing in this repository drives them. A card added to the project starts in `Todo`, or in `In Progress` when an open pull request already closes its issue. An issue's card goes to `In Progress` when a pull request that closes it (`Closes #<n>`) is opened, and to `Done` when the issue is closed or that pull request is merged. Setting a card to `Done` closes its issue. With one issue and one draft PR per change the card follows the work, and an agent does not move it by hand.
- Taking a card means opening the draft PR when the work starts, before the change is done, with the `wip:` label where the agent can set labels (next section). Another agent's card may already be In Progress. The project's Agent field is not written here.
- If interrupted, leave the last verified result and the next step in a comment on the issue. When blocked or switching, also record what is needed, remove your `wip:` label, and write in the draft PR that the issue is free again: an open draft PR otherwise still reads as taken. The board has no workflow that returns a card to `Todo`, so tell the owner when a card should go back. If a person has already moved the card or edited the issue, read their changes before proceeding.
- Record the result and the checks on the issue and in the PR. A future agent can recover the result from the issue. A heading and a body must make sense to a person reading the board.
- An issue is on the board only after it is added to the project: by the project's auto-add workflow when the owner has turned it on, otherwise by the owner. When `list` misses an open issue, tell the owner.
- If GitHub is unreachable, authentication fails, or a checkout has no project binding, report that the live Kanban is unavailable. Wishes still visible in the chat are pending until a remote write is confirmed. Resume by reading the live board. Maintain no local task list, mirrored statuses or offline Kanban. Each fork chooses its own GitHub project binding.

Issues with an M-number in the title were carried over from the private repository as plain issues, and new issues get no M-number. The helper's write commands (`add`, `adopt`, `move`, `note`, `link-pr`, `seed`) manage M-numbered cards and work only where the bound repository is private or the project is draft-only, as on a fork's own board.

## Working without project_board.py

A cloud agent sees only this repository. It has no local `project_board.py` and cannot call GraphQL, so it cannot move a card or set the Agent field. An open draft PR together with a `wip:` label on the issue is then the "taken" mark that other agents read.

1. Before starting, read the open draft PRs (`GET /repos/bezvozni/adhd-player/pulls?state=open`) and the issues labelled `wip:*`, with the files each draft PR changes (`GET /repos/bezvozni/adhd-player/pulls/{n}/files`). If another agent's PR or `wip:` issue covers the same files, do not take the task: tell the owner which PR or issue holds them.
2. When you start an issue, put the label `wip:<agent>/<N>` on it, with the same `<agent>/<N>` as your branch: `POST /repos/bezvozni/adhd-player/issues/{n}/labels` with `{"labels": ["wip:claude/1"]}` (GitHub creates a missing label).
3. Open a draft PR right away, before the work is done. Its description says `Closes #<n>` and lists the files you plan to change. Update the list when the plan changes.
4. After the PR is merged or rejected, remove the label: `DELETE /repos/bezvozni/adhd-player/issues/{n}/labels/wip:<agent>%2F<N>`.

Agents that have `project_board.py` also read the `wip:` labels and draft PRs before taking a card. Copying `wip:*` labels into the board's Agent field during `list` is a separate change.

## Continuing in another coding agent

Any agent, in any harness and without chat history, starts from [docs/HANDOFF.md](docs/HANDOFF.md): the current state
of the work, the open work in order, the questions waiting for the owner, and how changes reach GitHub and the live
player. PROJECT-CONTEXT.md and HISTORY.md, linked below and above, live in the owner's PC workspace, not in this
repository.

Before continuing through Antigravity or another harness, read the current
[technical handoff in PROJECT-CONTEXT.md](PROJECT-CONTEXT.md#resume-in-another-coding-agent-on-this-pc--december-2-2026)
and the latest live GitHub continuation. Use this same working tree, preserve its
modified/untracked source and ignored private runtime, and establish one source
writer. A remote clone does not contain every tested local implementation. The
handoff does not stop the ordinary player worker or transfer browser control.

User clarification, December 2, 2026: while the listener is playing music and
recommendations are archiving, continue development in an isolated test copy.
Do not restart, stop or reconfigure the live player/archive processes, use their
accounts/database for tests, or deploy changes into their active files. Pushing
and deployment are not currently required. Use source-only copies, synthetic
state/media and separate test ports/profiles. The current audio archive already
continues while the player is open; only metadata collection yields. Read the
latest archive runbook before proposing changes to that behavior.

## Nothing personal on GitHub

The owner set this rule on December 8, 2026, before making the repository public: nothing that should not be public goes to GitHub.

- Commit author and committer use a noreply address: `30541791+bezvozni@users.noreply.github.com` for the owner, the harness's own noreply address for an agent. Never a personal email, also not in `Co-authored-by`.
- Commits, docs, code comments, issues and PRs carry no personal emails or phone numbers, no local user paths (write `C:/Users/<user>`), no names of the owner's streaming or other accounts, no links to private chats or agent sessions (ChatGPT, Claude, Claude Code session links, Codex chat ids; leave out the harness's `Claude-Session:` trailer), no details of the owner's other projects, and no listening history, cookies, tokens, databases or media.
- Describe a wish in your own words. Quote the owner only when the exact words matter for the change, and never a personal remark.
- The `Privacy` CI check (`.github/scripts/check_privacy.py`, test `tests/repo/test_check_privacy.py`) fails a PR on a non-noreply commit email, and on a personal email, a user-profile path or a private chat link in commit messages or added lines. What it cannot see is on the author and the reviewer.
