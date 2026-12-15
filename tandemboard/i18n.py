"""Tiny translation layer: messages are written in English, RU holds the Russian catalogue.

The language comes from TANDEM_LANG (en | ru), otherwise from the locale (LC_ALL, LC_MESSAGES, LANG).
"""

import os

LANGS = ('en', 'ru')


def explicit_lang() -> str:
    """Language set with TANDEM_LANG, or '' when the web UI should decide from the browser."""
    raw = (os.environ.get('TANDEM_LANG') or '').strip().lower()[:2]
    return raw if raw in LANGS else ''


def lang() -> str:
    if chosen := explicit_lang():
        return chosen
    for var in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        if value := os.environ.get(var):
            return 'ru' if value.lower().startswith('ru') else 'en'
    return 'en'


def tr(message: str, /, **kwargs: object) -> str:
    text = RU.get(message, message) if lang() == 'ru' else message
    return text.format(**kwargs) if kwargs else text


RU: dict[str, str] = {
    # statuses
    'Backlog': 'Бэклог',
    'To do': 'К работе',
    'In progress': 'В работе',
    'Review': 'На проверке',
    'Blocked': 'Заблокировано',
    'Done': 'Готово',
    'Open': 'Открыт',
    'Closed': 'Закрыт',
    'closed': 'закрыт',
    # output
    'unknown status {status!r}; allowed: {allowed}': 'неизвестный статус {status!r}; допустимо: {allowed}',
    'not an epic number: {raw!r} (expected TAN-E3, E-3 or 3)': (
        'не похоже на номер эпика: {raw!r} (ожидается TAN-E3, E-3 или 3)'
    ),
    'not a task number: {raw!r} (expected TAN-12 or 55)': 'не похоже на номер задачи: {raw!r} (ожидается TAN-12 или 55)',
    'not a {what} number: {raw!r}': 'не похоже на номер: {what} {raw!r}',
    'key {key} is used by several projects: {names}': 'ключ {key} есть у нескольких проектов: {names}',
    'key {key} is used by project {name}': 'ключ {key} уже у проекта {name}',
    'a project key is 1-10 letters and digits and starts with a letter': (
        'ключ проекта — от 1 до 10 букв и цифр, начинается с буквы'
    ),
    '{what} {ref} not found': '{what} {ref} не найдено',
    'epic': 'эпик',
    'task': 'задача',
    '{ref} created': '{ref} создана',
    '{ref} updated': '{ref} обновлена',
    'epic {ref} created': 'эпик {ref} создан',
    'task created': 'создана задача',
    'status {old} → {new}': 'статус {old} → {new}',
    'comment': 'комментарий',
    'artifact @{id} {name}': 'артефакт @{id} {name}',
    'edited: {fields}': 'правка: {fields}',
    'badges: {changes}': 'бейджи: {changes}',
    'no epic': 'без эпика',
    'hidden from the board': 'скрыта с доски',
    'shown on the board': 'выведена на доску',
    'unlinked': 'отвязан',
    'epic: {v}': 'эпик: {v}',
    'project: {v}': 'проект: {v}',
    'assignee: {v}': 'исполнитель: {v}',
    'agent: {v}': 'агент: {v}',
    'on board: no (hidden)': 'на доске: нет (скрыта)',
    'on board: yes': 'на доске: да',
    'updated: {v}': 'обновлено: {v}',
    'Description': 'Описание',
    'Notes (for the agent)': 'Служебное (для агента)',
    'Artifacts': 'Артефакты',
    'History': 'История',
    'no tasks': 'задач нет',
    'done {done}/{total}': 'готово {done}/{total}',
    'new tasks are created hidden': 'новые задачи создаются скрытыми',
    'new tasks are visible': 'новые задачи видны на доске',
    'hidden from the board: {n} of {total}; {state}. Show all:': 'скрыто с доски: {n} из {total}; {state}. Показать все:',
    'Tasks': 'Задачи',
    'Board: http://{host}:{port}  (data: {root})': 'Доска: http://{host}:{port}  (данные: {root})',
    'pass -a BADGE and/or -r BADGE': 'укажите -a БЕЙДЖ и/или -r БЕЙДЖ',
    'no badges': 'без бейджей',
    'on the board': 'на доске',
    'tasks {n}, epics {e}': 'задач {n}, эпиков {e}',
    '#{id} created': '#{id} создана',
    'comment added': 'комментарий добавлен',
    '--name works with a single file only': '--name можно указать только для одного файла',
    'no such file: {path}': 'нет такого файла: {path}',
    '{n} bytes': '{n} байт',
    '#{id} updated': '#{id} обновлена',
    'no epics': 'эпиков нет',
    'its tasks stay off the board until published': 'задачи не будут видны на доске до tandem epic publish',
    'E-{id} created': 'E-{id} создан',
    'E-{id} updated': 'E-{id} обновлён',
    'tasks are on the board': 'задачи на доске',
    'tasks are hidden from the board': 'задачи скрыты с доски',
    'E-{id} deleted, its tasks are left without an epic': 'E-{id} удалён, задачи остались без эпика',
    'error: {msg}': 'ошибка: {msg}',
    # validation
    'task #{id} not found': 'задача #{id} не найдена',
    'artifact @{id} not found': 'артефакт @{id} не найден',
    'actor must be one of {values}': 'actor должен быть одним из {values}',
    'empty title': 'пустой заголовок',
    'assignee must be one of {values}': 'исполнитель должен быть одним из {values}',
    'the MR link must start with http:// or https://': 'ссылка на MR должна начинаться с http:// или https://',
    'empty comment': 'пустой комментарий',
    'a link must start with a scheme, e.g. https://': 'ссылка должна начинаться со схемы, например https://',
    'epic E-{id} not found': 'эпик E-{id} не найден',
    'epic status must be one of {values}': 'статус эпика должен быть одним из {values}',
    'epic {epic} is in project {epic_project!r}, the task in {project!r}: an epic holds only its own project': (
        'эпик {epic} — в проекте {epic_project!r}, задача — в {project!r}: в эпике только задачи его проекта'
    ),
    'this artifact is a link, not a file': 'это ссылка, а не файл',
    'the artifact file is missing on disk': 'файл артефакта пропал с диска',
    # projects
    'linked directory {path}': 'привязанная папка {path}',
    'git repository {path}': 'git-репозиторий {path}',
    'project (default: the current one; "all" = every project)': 'проект (по умолчанию — текущий; "all" — все проекты)',
    'projects: show | ls | link | unlink | rename': 'проекты: show | ls | link | unlink | rename',
    'the project of the current directory and how it was detected': 'проект текущей папки и откуда он взялся',
    'all projects with task counts and linked directories': 'все проекты с числом задач и привязанными папками',
    'link a directory to a project': 'привязать папку к проекту',
    'directory (default: the current one)': 'папка (по умолчанию — текущая)',
    'remove the link of a directory': 'отвязать папку',
    'rename a project or merge it into another': 'переименовать проект или слить с другим',
    'all projects (same as: project ls)': 'все проекты (то же, что project ls)',
    'project: {v} (-p all for every project)': 'проект: {v} (-p all — все проекты)',
    'no project here: not a git repository and no linked directory': 'здесь нет проекта: это не git-репозиторий и папка не привязана',
    'link one: tandem project link NAME': 'привязать: tandem project link ИМЯ',
    'from: {v}': 'откуда: {v}',
    'no projects': 'проектов нет',
    '(no project)': '(без проекта)',
    'open {n}': 'открыто {n}',
    'no such directory: {path}': 'нет такой папки: {path}',
    '{path} → project {name}': '{path} → проект {name}',
    'unlinked {path}': '{path} отвязана',
    '{path} was not linked': '{path} не была привязана',
    'project {old} → {new}, tasks moved: {n}': 'проект {old} → {new}, перенесено задач: {n}',
    'empty project name': 'пустое имя проекта',
    'only tasks of the component (backend, frontend, …)': 'только задачи компонента (backend, frontend, …)',
    'defaults to the project of the current directory': 'по умолчанию — проект текущей папки',
    'component; defaults to the one of the current directory': 'компонент; по умолчанию — компонент текущей папки',
    'component (none = clear)': 'компонент (none — убрать)',
    'component of the project in this directory: backend, frontend, …': 'какая часть проекта в этой папке: backend, frontend, …',
    # workflow and agent sessions
    'AI review': 'ИИ-ревью',
    'AI review skipped: the task has no merge request link.': 'ИИ-ревью пропущено: у задачи нет ссылки на merge request.',
    'Cancelled by the human.': 'Остановлено человеком.',
    'Could not start the agent: {error}': 'Не удалось запустить агента: {error}',
    'Internal error of the runner: {error}': 'Внутренняя ошибка запуска агентов: {error}',
    'Runner errors are logged to {path}': 'Ошибки запуска агентов пишутся в {path}',
    'Human review': 'Проверка человеком',
    'JSON value or plain text': 'значение JSON или просто текст',
    'No directory is linked to this project. Link one: {hint}': 'К проекту не привязана папка. Привяжите: {hint}',
    'Open the session:': 'Открыть сессию:',
    'Rework': 'Доработка',
    'The AI reviewer still asks for changes after {n} rounds.': 'ИИ-ревьюер всё ещё просит правок после {n} кругов.',
    'The agent session ended but did not move the task.': 'Сессия агента закончилась, но задачу не передвинула.',
    'The agent session failed: {result}': 'Сессия агента завершилась ошибкой: {result}',
    'The session ended without a result.': 'Сессия закончилась без результата.',
    'a skill like /review-mr, a file path, or the rules as text': 'навык вроде /review-mr, путь к файлу или сами правила текстом',
    'agent sessions started by the board': 'сессии агентов, запущенные доской',
    'agent settings of a project: model, tools, rules for each job': 'настройки агента для проекта: модель, инструменты, правила для каждой работы',
    'agent: {job}': 'агент: {job}',
    'ask an agent to order a column (needs `tandem serve` running)': 'попросить агента упорядочить колонку (нужен запущенный `tandem serve`)',
    'bad column id {id!r}: use lowercase letters, digits and _': 'плохой id колонки {id!r}: только строчные латинские буквы, цифры и _',
    'columns of a project and the links between them': 'колонки проекта и связи между ними',
    'defaults to the project of the current directory; "all" = the board columns': 'по умолчанию проект текущей папки; "all" — колонки доски',
    'give every project these columns, also those with their own': 'дать эти колонки всем проектам, и тем, у которых свои',
    'Board columns: for every project without columns of its own': 'Колонки доски: для всех проектов без своих колонок',
    'Columns of {project}: its own': 'Колонки {project}: свои',
    'Columns of {project}: the board columns': 'Колонки {project}: колонки доски',
    'choose a project: tandem workflow reset -p NAME': 'выберите проект: tandem workflow reset -p NAME',
    'choose either a project or all projects': 'выберите либо проект, либо все проекты',
    'board settings: show | set KEY VALUE': 'настройки доски: show | set КЛЮЧ ЗНАЧЕНИЕ',
    'changes → {to}': 'правки → {to}',
    'choose a template: {names}': 'выберите шаблон: {names}',
    'column (default: the first queue column)': 'колонка (по умолчанию — первая колонка-очередь)',
    "column id, or next to follow the column's link": 'id колонки или next — по связи колонки',
    'column ids must be unique': 'id колонок должны быть уникальными',
    'column {id} has no agent job': 'у колонки {id} нет работы для агента',
    'column {id} has no link for this verdict': 'у колонки {id} нет связи для такого вердикта',
    'column {id} needs a verdict: use `tandem review {task} approve|changes -m "..."`': 'в колонке {id} нужен вердикт: `tandem review {task} approve|changes -m "..."`',
    'column {id}: only the human closes a task, an agent step cannot lead to {target}': 'колонка {id}: закрывает задачу только человек, шаг агента не может вести в {target}',
    'only the human closes a task: {id} is a done column. Leave the task for the human to accept': 'закрывает задачу только человек: {id} — конечная колонка. Оставьте задачу человеку на приёмку',
    'a board session acts as the agent: --as human is not available here': 'сессия доски действует как агент: --as human здесь недоступен',
    'column {id} has no next column': 'у колонки {id} не задана следующая колонка',
    'column {id} still has {n} task(s): choose where to move them': 'в колонке {id} ещё есть задачи ({n}): выберите, куда их перенести',
    'column {id}: a review job needs a column for requested changes': 'колонка {id}: для ревью нужна колонка, куда уходят задачи с правками',
    'column {id}: job must be one of {values}': 'колонка {id}: работа должна быть одной из {values}',
    'column {id}: role must be one of {values}': 'колонка {id}: роль должна быть одной из {values}',
    'column {id}: the {job} job needs a column with the {role} role': 'колонка {id}: работе {job} нужна колонка с ролью {role}',
    'column {id}: {key} cannot point to itself': 'колонка {id}: {key} не может указывать на саму себя',
    'column {id}: {key} points to unknown column {target!r}': 'колонка {id}: {key} указывает на неизвестную колонку {target!r}',
    "column; defaults to the board's first column for new tasks": 'колонка; по умолчанию — колонка для новых задач',
    'extra requirements for the order': 'дополнительные требования к порядку',
    'fail → {to}': 'сбой → {to}',
    'log: {path}': 'лог: {path}',
    'no agent sessions yet': 'сессий агентов пока нет',
    'one agent session: details, log, how to open it': 'одна сессия агента: подробности, лог, как открыть',
    "one-line reason for the task's place in the column": 'одной строкой — почему задача на этом месте в колонке',
    'cli must be one of {values}': 'cli должен быть одним из: {values}',
    'agent must be one of {values}': 'агент должен быть одним из: {values}',
    "agent CLI for this task's sessions; default: the column's or the project's agent": (
        'в каком агенте запускать сессии этой задачи; по умолчанию агент колонки или проекта'
    ),
    "agent CLI for this task's sessions (none = the column's or the project's agent)": (
        'в каком агенте запускать сессии этой задачи (none = агент колонки или проекта)'
    ),
    'Claude Code hooks (used by the plugin and by board sessions)': 'хуки Claude Code (их вызывают плагин и сессии доски)',
    'Codex picks them up in new sessions: ask it to "set up tandem" or mention a task number.': 'Codex подхватит их в новых сессиях: попросите его «настрой tandem» или назовите номер задачи.',
    'Neither Claude Code nor Codex found: agent features stay off until you install one.': 'Не найдены ни Claude Code, ни Codex: функции агентов будут выключены, пока не установите один из них.',
    'Which agent should the board start for its jobs?': 'Какого агента доска будет запускать для своих работ?',
    'codex = ~/.agents/skills, claude = ~/.claude/skills (if you do not use the plugin)': 'codex = ~/.agents/skills, claude = ~/.claude/skills (если не ставите плагин)',
    'install the Tandem skills for Codex (and other agents that read skills)': 'установить навыки Tandem для Codex (и других агентов, которые читают навыки)',
    'installed: {path}': 'установлено: {path}',
    'task brief for an agent: description, notes, comments, earlier sessions': 'бриф задачи для агента: описание, заметки, комментарии, прошлые сессии',
    'which agent CLI the board starts: claude, codex or kimi': 'какого агента запускает доска: claude, codex или kimi',
    'command that starts {cli}, e.g. what your alias runs ("" = {cli} on PATH)': 'команда для запуска {cli}, например то, что запускает ваш алиас ("" = {cli} из PATH)',
    'Neither Claude Code nor Codex found on PATH.': 'Ни Claude Code, ни Codex не найдены в PATH.',
    'If you start one with an alias or from another folder, type the command it runs (Enter to skip).': 'Если вы запускаете агента через алиас или из другой папки, введите команду, которую он запускает (Enter — пропустить).',
    '`type claude` or `alias` in your shell shows what an alias runs.': '`type claude` или `alias` в терминале покажут, что запускает алиас.',
    'Command for {name}: ': 'Команда для {name}: ',
    '{cmd} not found: skipped. Set it later in Settings → Agents.': '{cmd} не найдено: пропускаю. Задайте команду позже в Настройках → Агенты.',
    '{cli} command: unbalanced quotes in {cmd!r}': 'команда {cli}: незакрытые кавычки в {cmd!r}',
    'column {id}: a custom agent step needs instructions': 'колонка {id}: для своего шага агента нужна инструкция',
    'column {id}: access must be read or write': 'колонка {id}: доступ — read (только читать) или write (менять код)',
    '{cli} is not installed or not on PATH.': '{cli} не установлен или его нет в PATH.',
    'Could not create a git worktree: {error}': 'Не удалось создать рабочую копию git (worktree): {error}',
    'open the session: {cmd}': 'открыть сессию: {cmd}',
    'order updated': 'порядок обновлён',
    'permission_mode must be one of {values}': 'permission_mode должен быть одним из {values}',
    'print the full log': 'вывести лог целиком',
    'prioritization is already running for this project': 'приоритизация для этого проекта уже идёт',
    'prioritization is turned off in the settings': 'приоритизация выключена в настройках',
    'prioritization queued: run {id}': 'приоритизация поставлена в очередь: запуск {id}',
    'put tasks on top of their column in this order': 'поставить задачи наверх их колонки в этом порядке',
    'record the AI review verdict and move the task on': 'записать вердикт ИИ-ревью и передвинуть задачу',
    'run {id} not found': 'запуск {id} не найден',
    '{path} is from a newer tandemboard (schema {found} > {known}): update it': (
        '{path} создан более новой версией tandemboard (схема {found} > {known}): обновите tandemboard'
    ),
    'short summary for the human ("-" reads stdin)': 'короткое резюме для человека ("-" — из stdin)',
    "start the agent job of the task's column now": 'запустить работу агента для колонки задачи прямо сейчас',
    'stop the session': 'остановить сессию',
    'task #{id} already has an agent session running': 'по задаче #{id} уже идёт сессия агента',
    'template to apply; for agent: the column': 'какой шаблон применить; для agent — колонка',
    'the board is not running: start `tandem serve` and the session will start': 'доска не запущена: запустите `tandem serve`, и сессия стартует',
    'the board needs a column with the done role': 'нужна колонка с ролью done',
    'the board needs a column with the queue role': 'нужна колонка с ролью queue',
    'the board needs at least one column': 'нужна хотя бы одна колонка',
    'unknown run kind {kind!r}': 'неизвестный тип запуска {kind!r}',
    'usage: tandem project config KEY VALUE': 'использование: tandem project config КЛЮЧ ЗНАЧЕНИЕ',
    'usage: tandem settings set KEY VALUE': 'использование: tandem settings set КЛЮЧ ЗНАЧЕНИЕ',
    'where to move tasks of removed columns': 'куда перенести задачи из удаляемых колонок',
    '{job} queued: run {id}': '{job} в очереди: запуск {id}',
    '{key} must be between {lo} and {hi}': '{key} должен быть от {lo} до {hi}',
    # setup
    'mode must be one of {values}': 'режим должен быть одним из {values}',
    'set up the board: how you work and what agents should do': 'настроить доску: как вы работаете и что делают агенты',
    'simple | review | ai (AI reviewer)': 'simple | review | ai (с ИИ-ревьюером)',
    'AI review of MRs': 'ИИ-ревью MR',
    'agent fixes review comments': 'агент исправляет замечания ревью',
    'agent implements its tasks': 'агент сам делает свои задачи',
    'model for agent sessions ("" = default)': 'модель для сессий агентов ("" — по умолчанию)',
    'also link the current directory to this project': 'заодно привязать текущую папку к этому проекту',
    'do not ask, use the flags and defaults': 'ничего не спрашивать, взять флаги и значения по умолчанию',
    '[Y/n]': '[Д/н]',
    '[y/N]': '[д/Н]',
    'Choose 1-{n} [{d}]: ': 'Выберите 1-{n} [{d}]: ',
    'Tandem board setup. Enter keeps the suggested answer.': 'Настройка Tandem. Enter — оставить предложенный ответ.',
    'How do you work with tasks?': 'Как вы работаете с задачами?',
    'Simple: To do → In progress → Done': 'Просто: К работе → В работе → Готово',
    'With review: … → Review → Done, plus Backlog and Blocked': 'С проверкой: … → На проверке → Готово, плюс Бэклог и Заблокировано',
    'With an AI reviewer: … → AI review ⇄ Rework → Human review → Done': 'С ИИ-ревьюером: … → ИИ-ревью ⇄ Доработка → Проверка человеком → Готово',
    'Claude Code CLI not found: agent features stay off until you install it.': 'Claude Code CLI не найден: функции агентов выключены, пока его не установите.',
    'Add a "Prioritize" button that lets an agent order the backlog?': 'Добавить кнопку «Упорядочить», чтобы агент расставлял бэклог по приоритету?',
    'Let an AI reviewer check merge requests?': 'Пусть ИИ-ревьюер проверяет merge request?',
    'Let an agent fix the review comments and send the task back?': 'Пусть агент исправляет замечания ревью и возвращает задачу на ревью?',
    'Let an agent implement tasks assigned to it when they reach "In progress"?': 'Пусть агент сам делает назначенные ему задачи, когда они попадают в «В работе»?',
    'Columns:': 'Колонки:',
    'Done. Open the board: tandem serve → {url}': 'Готово. Откройте доску: tandem serve → {url}',
    'Next: in each repository run `tandem project link NAME` so agents know where the code is.': 'Дальше: в каждом репозитории выполните `tandem project link ИМЯ`, чтобы агенты знали, где код.',
    # CLI help
    'add a badge': 'добавить бейдж',
    'remove a badge': 'снять бейдж',
    'Task board shared by a human and an AI agent': 'Доска задач человека и ИИ-агента',
    'who performs the action': 'от чьего имени действие',
    '"-" reads stdin': '"-" — читать из stdin',
    'list tasks': 'список задач',
    'filter by project ("." = current repository)': 'фильтр по проекту ("." — текущий репозиторий)',
    'include done': 'включая done',
    'only tasks assigned to the agent': 'только назначенные агенту',
    'only tasks of the epic (none = without an epic)': 'только задачи эпика (none — без эпика)',
    'only tasks with the badge': 'только задачи с бейджем',
    'the whole task: description, notes, artifacts, history': 'задача целиком: описание, служебное, артефакты, история',
    'create a task': 'создать задачу',
    'description for the human, in plain words': 'описание для человека, простым языком',
    'notes for the agent: paths, commands, hypotheses': 'служебное поле для агента: пути, команды, гипотезы',
    'defaults to the current git repository name': 'по умолчанию — имя текущего git-репозитория',
    'badge (repeatable: -t api -t urgent)': 'бейдж (можно несколько: -t api -t срочно)',
    'keep off the board': 'не показывать на доске',
    'show on the board even if the epic is hidden': 'показать на доске, даже если эпик скрыт',
    'epic of the task (E-3 or 3)': 'эпик задачи (E-3 или 3)',
    'change status': 'сменить статус',
    'note for the status change': 'пояснение к смене статуса',
    'add a comment (markdown)': 'комментарий (markdown)',
    'attach file(s)': 'прикрепить файл(ы)',
    'artifact name (single file only)': 'имя артефакта (только для одного файла)',
    'attach a link (dashboard, document, extra MR)': 'прикрепить ссылку (дашборд, документ, ещё один MR)',
    'attach a text artifact (report, log) without a file': 'прикрепить текстовый артефакт (отчёт, лог) без файла',
    'change task fields': 'изменить поля задачи',
    'description for the human': 'описание для человека',
    'replace the notes': 'заменить служебное поле',
    'append to the notes': 'дописать в служебное поле',
    'move to an epic (none = remove from the epic)': 'перенести в эпик (none — убрать из эпика)',
    'merge request link (none = unlink)': 'ссылка на merge request (none — отвязать)',
    'link a merge request to the task (one link; calling again replaces it)': (
        'привязать merge request к задаче (одна ссылка; повторный вызов заменяет)'
    ),
    'MR link, or none to unlink': 'ссылка на MR или none, чтобы отвязать',
    'epics: ls | add | show | edit | tag | publish | hide | close | reopen | rm': (
        'эпики: ls | add | show | edit | tag | publish | hide | close | reopen | rm'
    ),
    'list epics with progress': 'список эпиков с прогрессом',
    'include closed': 'включая закрытые',
    'only epics with the badge': 'только эпики с бейджем',
    'create an epic': 'создать эпик',
    'notes for the agent': 'служебное поле для агента',
    'badge (repeatable)': 'бейдж (можно несколько)',
    'keep the epic tasks off the board until published': 'задачи эпика не показывать на доске до tandem epic publish',
    'an epic and its tasks': 'эпик и его задачи',
    'change an epic': 'изменить эпик',
    'epic badges: tandem epic tag E-1 -a api [-r old]': 'бейджи эпика: tandem epic tag E-1 -a api [-r старый]',
    'show all tasks of the epic on the board': 'показать на доске все задачи эпика',
    'hide the epic tasks from the board (new ones are created hidden)': (
        'скрыть задачи эпика с доски (и создавать новые скрытыми)'
    ),
    'close the epic': 'закрыть эпик',
    'reopen the epic': 'открыть снова',
    'delete the epic (its tasks stay)': 'удалить эпик (задачи останутся)',
    'print the content of an artifact': 'вывести содержимое артефакта',
    'add or remove badges: tandem tag 1 2 3 -a api [-r old]': 'повесить или снять бейджи: tandem tag 1 2 3 -a api [-r старый]',
    'all badges with task counts': 'все бейджи с числом задач',
    'hide tasks from the board': 'скрыть задачи с доски',
    'show tasks on the board': 'показать задачи на доске',
    'list statuses': 'список статусов',
    'print the working guide for AI agents': 'вывести инструкцию для ИИ-агента',
    'start the web board': 'запустить веб-доску',
    # following a session live
    'Press Enter to continue this session in {cli}, Ctrl+C to quit.': 'Enter — продолжить эту сессию в {cli}, Ctrl+C — выйти.',
    'Session {state}.': 'Сессия {state}.',
    'Tandem · {target}{job} · run {id}': 'Tandem · {target}{job} · сессия {id}',
    'failed': 'упала',
    'finished': 'завершена',
    'stopped': 'остановлена',
    'running': 'идёт',
    'queued': 'в очереди',
    'session started': 'сессия началась',
    'waiting for a free slot…': 'ждёт свободного места…',
    'watch the session live, then continue it': 'следить за сессией вживую, потом продолжить её',
    # sessions in a terminal window
    'Continue it later: {cmd}': 'Продолжить потом: {cmd}',
    'In a terminal window: you watch the agent work and can step in': 'В окне терминала: вы смотрите, как агент работает, и можете вмешаться',
    'In the background: you see the result, the log and a "Watch live" button': 'В фоне: видны итог, лог и кнопка «Следить»',
    'Could not open a terminal window: {error}': 'Не удалось открыть окно терминала: {error}',
    'Ghostty is not installed; using another terminal.': 'Ghostty не установлен; открываю другой терминал.',
    'No terminal emulator found; set one in the settings.': 'Эмулятор терминала не найден; укажите его в настройках.',
    'exit code {code}': 'код выхода {code}',
    'No terminal window could be opened: the session runs in the background.': 'Окно терминала открыть не удалось: сессия идёт в фоне.',
    'Run {id} is not waiting for a terminal window.': 'Сессия {id} не ждёт окна терминала.',
    'The one the board is started from (now: {name})': 'Тот, из которого запущена доска (сейчас: {name})',
    'The session was closed.': 'Сессию закрыли.',
    'The terminal window was closed before the agent reported.': 'Окно терминала закрыли раньше, чем агент отчитался.',
    'Where should agent sessions run?': 'Где идут сессии агентов?',
    'Which terminal should open?': 'Какой терминал открывать?',
    'sessions must be one of {values}': 'sessions — одно из: {values}',
    'terminal for sessions: auto, terminal, iterm, warp, ghostty, a path to a terminal, or a command with {cmd}': 'терминал для сессий: auto, terminal, iterm, warp, ghostty, путь к терминалу или команда с {cmd}',
    'terminal must be one of {values}, a path to a terminal, or a command with {{cmd}}': 'terminal — одно из: {values}, путь к терминалу или команда с {{cmd}}',
    'Terminal not found: {path}': 'Терминал не найден: {path}',
    'where agent sessions run: background or terminal': 'где идут сессии агентов: background (в фоне) или terminal (в окне терминала)',
    # what agent sessions may do (permissions.py)
    'Codex cannot limit which commands a session runs: with your gh/glab login a session that should only read and comment could push, approve or merge. Give reviewers a token with comment rights only (TANDEM_REVIEW_GH_TOKEN or TANDEM_REVIEW_GITLAB_TOKEN), choose Claude Code for this project, or allow it anyway.': (
        'Codex не умеет ограничивать команды сессии: с вашим входом в gh/glab сессия, которой положено только читать '
        'и комментировать, может запушить, одобрить или слить merge request. Дайте ревьюерам токен только с правом комментировать (TANDEM_REVIEW_GH_TOKEN или '
        'TANDEM_REVIEW_GITLAB_TOKEN), выберите для проекта Claude Code или разрешите всё равно.'
    ),
    'In the background: you see the log and can watch it live.': 'В фоне: виден лог, можно следить вживую.',
    'In a terminal window: you watch it and answer its questions.': 'В окне терминала: вы следите и отвечаете на его вопросы.',
    'In a new git worktree of the project folder, not in your checkout.': 'В новом git worktree папки проекта, не в вашей рабочей копии.',
    'In the project folder, as it is checked out now.': 'В папке проекта, в том виде, как она сейчас.',
    'In a throwaway copy of the project (a git worktree in the board folder), removed when it ends.': (
        'Во временной копии проекта (git worktree в папке доски), которая удаляется в конце.'
    ),
    'Files of the project, and other files your user can read: the agent CLI does not limit reading.': (
        'Файлы проекта и другие файлы, доступные вашему пользователю: CLI агента чтение не ограничивает.'
    ),
    'The board: tasks, comments and notes, through tandem.': 'Доску: задачи, комментарии и заметки, через tandem.',
    'Any file in its worktree; commits to its branch.': 'Любые файлы в своём worktree; коммиты в свою ветку.',
    'Only its rules file in .tandem/ of the project folder; no code.': 'Только свой файл правил в .tandem/ папки проекта; код — нет.',
    'No files: edits are denied. Tests and linters it runs may still write their own output.': (
        'Никаких файлов: правки запрещены. Тесты и линтеры, которые он запускает, могут писать свои результаты.'
    ),
    'Files in its throwaway copy only: your checkout and the branch stay as they are, it cannot commit.': (
        'Только файлы своей временной копии: ваша рабочая копия и ветка не меняются, коммитить он не может.'
    ),
    'No files.': 'Никаких файлов.',
    'The board through tandem: comments, notes, moves and verdicts.': 'Доску через tandem: комментарии, заметки, переносы и вердикты.',
    'Commands outside the allowed list pass a safety check that stops risky ones.': (
        'Команды вне списка разрешённых проходят проверку безопасности, рискованные она останавливает.'
    ),
    'Commands: only the allowed list; the rest is denied.': 'Команды: только из списка разрешённых, остальные запрещены.',
    'Any command, without checks.': 'Любые команды, без проверок.',
    'Commands outside the allowed list: it asks you first.': 'Команды вне списка разрешённых: сначала спрашивает вас.',
    'Commands: reading ones (git diff, git log, grep…), gh and glab; the rest is denied.': (
        'Команды: читающие (git diff, git log, grep…), gh и glab; остальные запрещены.'
    ),
    'Commands: only tandem.': 'Команды: только tandem.',
    'Any command inside the Codex sandbox: it writes only to its folder and the board folder.': (
        'Любые команды в песочнице Codex: писать можно только в свою папку и папку доски.'
    ),
    'Pushes and merge requests, with your gh/glab login.': 'Пуши и merge request — под вашим входом в gh/glab.',
    'Review comments and replies in the merge request, with your gh/glab login.': (
        'Замечания и ответы в merge request — под вашим входом в gh/glab.'
    ),
    'Review comments and replies in the merge request, with the reviewer token.': (
        'Замечания и ответы в merge request — с токеном ревьюера.'
    ),
    'Nothing outside the board.': 'Ничего за пределы доски.',
    'Merging: gh pr merge, glab mr merge and merge API calls are denied.': (
        'Сливать: gh pr merge, glab mr merge и слияние через API запрещены.'
    ),
    'Commits, pushes, approving or closing the merge request: these commands are denied.': (
        'Коммитить, пушить, одобрять или закрывать merge request: эти команды запрещены.'
    ),
    'gh and glab use your login. Denied commands are matched by their text, so an unusual API call could slip through; a reviewer token with comment rights only closes that.': (
        'gh и glab работают под вашим входом. Запреты сверяются с текстом команды, поэтому необычный вызов API может '
        'пройти; токен ревьюера только с правом комментировать закрывает эту дыру.'
    ),
    'Codex cannot deny commands: only the instructions keep it from merging.': (
        'Codex не умеет запрещать команды: от слияния его удерживают только инструкции.'
    ),
    'Codex may write the board folder directly, not only through tandem: it needs that for tandem.': (
        'Codex может писать в папку доски напрямую, а не только через tandem: без этого tandem не работает.'
    ),
    'bypassPermissions: no checks at all, the agent can run anything on your computer.': (
        'bypassPermissions: никаких проверок, агент может запустить на компьютере что угодно.'
    ),
    'The project allows extra tools; denied commands stay denied.': (
        'Проект разрешает дополнительные инструменты; запрещённые команды остаются запрещены.'
    ),
    'The reviewer token covers GitHub only: glab still uses your login.': 'Токен ревьюера только для GitHub: glab работает под вашим входом.',
    'The reviewer token covers GitLab only: gh still uses your login.': 'Токен ревьюера только для GitLab: gh работает под вашим входом.',
    'Implementation': 'Реализация',
    'Custom step that only checks': 'Свой шаг, который только проверяет',
    'Custom step that changes code': 'Свой шаг, который меняет код',
    'Prioritization': 'Приоритизация',
    'Where': 'Где',
    'Reads': 'Читает',
    'Changes': 'Меняет',
    'Runs': 'Запускает',
    'Sends': 'Отправляет',
    'Cannot': 'Не может',
    'Not started: {why} Decide in Settings → Agents.': 'Не запущено: {why} Решите в Настройках → Агенты.',
    'what agent sessions may read, change and send, before they start': (
        'что сессии агентов могут читать, менять и отправлять — до запуска'
    ),
    'defaults to the project of the current directory; "all" = the board': 'по умолчанию — проект текущей папки; "all" — вся доска',
    'Agent sessions of project {name}': 'Сессии агентов проекта {name}',
    'Agent sessions of the board': 'Сессии агентов доски',
    'No column starts an agent session.': 'Ни одна колонка не запускает сессию агента.',
    'allowed by you': 'вы разрешили',
    'waits for your decision': 'ждёт вашего решения',
    'To allow it anyway: tandem settings set agent.accepted_gaps \'["{gap}"]\'': (
        'Чтобы всё равно разрешить: tandem settings set agent.accepted_gaps \'["{gap}"]\''
    ),
    'Reviewer token: set TANDEM_REVIEW_GH_TOKEN or TANDEM_REVIEW_GITLAB_TOKEN before `tandem serve`.': (
        'Токен ревьюера: задайте TANDEM_REVIEW_GH_TOKEN или TANDEM_REVIEW_GITLAB_TOKEN перед `tandem serve`.'
    ),
    # Stop all
    'interrupted': 'прервана',
    'Continue this session: `{cmd}`': 'Продолжить эту сессию: `{cmd}`',
    'Interrupted sessions are not restarted: continue them with `tandem run ID -f` or `tandem job ID`.': 'Прерванные сессии не запускаются заново: продолжите их через `tandem run ID -f` или `tandem job ID`.',
    'Not sent yet: {changed} changed file(s) not committed, {unpushed} commit(s) not pushed.': 'Не отправлено: изменённых файлов без коммита — {changed}, неотправленных коммитов — {unpushed}.',
    'Nothing left unsent: everything is committed and pushed.': 'Неотправленного нет: всё закоммичено и отправлено.',
    'Resume: `tandem resume{flag}`': 'Продолжить: `tandem resume{flag}`',
    'Still paused: {what}.': 'Ещё на паузе: {what}.',
    'Stop all in {scope}: {running} running, {queued} queued.': 'Остановить всё ({scope}): идёт — {running}, в очереди — {queued}.',
    'Stop them and pause the queue?': 'Остановить их и поставить очередь на паузу?',
    'Stopped by the human (Stop all).': 'Остановлена человеком («Остановить всё»).',
    'Stopped: {n}. The queue is paused ({queued} waiting).': 'Остановлено: {n}. Очередь на паузе (ждут: {queued}).',
    'The board does not restart it on its own: Resume lets the queue go on, "Run now" starts a new session.': 'Доска не запустит её заново сама: «Продолжить» снимает очередь с паузы, «Запустить сейчас» начинает новую сессию.',
    'The merge request is already open: {url}. Continue on its branch, do not open another.': 'Merge request уже открыт: {url}. Продолжайте в его ветке, новый не открывайте.',
    'The queue goes on: {scope}.': 'Очередь снова идёт: {scope}.',
    'The queue is paused: {what}. `tandem resume` lets it go on.': 'Очередь на паузе: {what}. `tandem resume` снимает паузу.',
    'Working copy: `{path}`, branch `{branch}`.': 'Рабочая копия: `{path}`, ветка `{branch}`.',
    'do not ask for confirmation': 'не спрашивать подтверждения',
    'let the paused queue start agent sessions again': 'снять очередь с паузы: агенты снова запускаются',
    'nothing stopped': 'ничего не остановлено',
    'project (default: the current one; "all" = the whole board)': 'проект (по умолчанию текущий; "all" — вся доска)',
    'project {name}': 'проект {name}',
    'stop every agent session and pause the queue (of a project or the board)': 'остановить все сессии агентов и поставить очередь на паузу (проекта или всей доски)',
    'the whole board': 'вся доска',
    # an agent for each column, Kimi Code
    "agent CLI for the column's job": 'какой агент выполняет работу колонки',
    'usage: tandem workflow agent COLUMN {clis}|none': 'использование: tandem workflow agent КОЛОНКА {clis}|none',
    'unknown column {id}': 'неизвестная колонка {id}',
    'column {id} starts no agent job': 'колонка {id} не запускает работу агента',
    'column {id}: agent must be one of {values}': 'колонка {id}: агент должен быть одним из: {values}',
    'Kimi Code has no sandbox and no command rules in print mode: a session that should only read and comment '
    'could change files, commit, push, approve or merge. A reviewer token limits gh/glab only. Choose Claude Code '
    'for this job, or allow it anyway.': (
        'У Kimi Code нет песочницы и правил для команд в режиме печати: сессия, которой положено только читать и '
        'комментировать, может менять файлы, коммитить, пушить, одобрять или сливать. Токен ревьюера ограничивает '
        'только gh/glab. Выберите для этой работы Claude Code или разрешите всё равно.'
    ),
    'Any command, without checks: Kimi Code has no sandbox or command rules in print mode.': (
        'Любые команды без проверок: у Kimi Code нет песочницы и правил для команд в режиме печати.'
    ),
    'Any file your user can write: it starts in a throwaway copy, but nothing keeps it there.': (
        'Любые файлы, доступные вашему пользователю на запись: сессия начинает во временной копии, но ничто не '
        'держит её там.'
    ),
    'Kimi Code cannot deny commands: only the instructions keep it from pushing or merging.': (
        'Kimi Code не умеет запрещать команды: от пуша и слияния его удерживают только инструкции.'
    ),
}
