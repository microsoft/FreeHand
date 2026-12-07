<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand. Дайте модели свободу действий!" width="640">
  </picture>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FreeHand/"><img alt="Project Page" src="https://img.shields.io/badge/project_page-FreeHand-FF8A2A?style=for-the-badge&labelColor=0B0B0C"></a>
  <a href="https://arxiv.org/abs/2612.02442"><img alt="arXiv" src="https://img.shields.io/badge/arXiv-2612.02442-FF4A4A?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=0B0B0C"></a>
  <a href="https://pypi.org/project/freehand-ai/"><img alt="PyPI" src="https://img.shields.io/pypi/v/freehand-ai?style=for-the-badge&logo=pypi&logoColor=white&labelColor=0B0B0C&color=0E9FD8"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.ja.md">日本語</a> · <a href="README.ko.md">한국어</a> · <a href="README.fr.md">Français</a> · <a href="README.es.md">Español</a> · <b>Русский</b></p>
<p align="center"><sub>Это перевод; если он расходится с README на английском, верной считается английская версия.</sub></p>

# Freehand

<!-- agentopt-series-line:start -->
> 🧭 **Freehand входит в серию AgentOpt**, которая охватывает каждую часть агентной системы: [SkillLens](https://microsoft.github.io/SkillLens/) · [SkillOpt](https://microsoft.github.io/SkillOpt/) · [Resource2Skill](https://microsoft.github.io/Resource2Skill/) · [EnvOpt](https://microsoft.github.io/EnvOpt/) · [EvalOpt](https://microsoft.github.io/EvalOpt/) · **Freehand**. Подробнее на [странице серии AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series-line:end -->

<p align="center">
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/daily?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/weekly?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
</p>

**Агентная обвязка (agent harness), которая оставляет решения модели.**

Freehand даёт передовой модели описание среды выполнения длиной около 200 слов, один инструмент `bash` и управление
собственным контекстом. В сравнении с Codex, Claude Code, Gemini CLI, OpenCode, Pi и DeepSeek Harness на пяти
бенчмарках с тремя семействами моделей он набрал больше всех баллов и обошёлся дешевле всех во всех проверенных нами
конфигурациях, а в среднем оказался и самым быстрым.

**Используйте его с передовой моделью.** Freehand оставляет решения модели, поэтому он окупается, когда модель умеет
принимать их хорошо: со слабыми моделями традиционные обвязки по-прежнему работают лучше ([Результаты](#результаты)).

[Быстрый старт](#быстрый-старт) · [Статья](https://arxiv.org/abs/2612.02442) · [Использование](docs/usage.md) ·
[Шлюзы](docs/gateway.md) · [Бенчмарки](docs/benchmarks.md) · [Безопасность](docs/security.md) ·
[Список изменений](CHANGELOG.md)

> Альфа-версия. **У Freehand нет песочницы:** команды модели выполняются с вашими правами, и никто ничего не
> спрашивает заранее. Для кода, которому вы не доверяете, используйте контейнер или виртуальную машину
> ([как это сделать](docs/container.md)) и прочитайте [модель безопасности](docs/security.md).

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Freehand в сравнении с фирменными обвязками, OpenCode, Pi и DeepSeek Harness, в среднем по пяти бенчмаркам с GPT-6-astra и Claude Opus 5.5: лучший средний балл (63.2%), самая низкая средняя стоимость задачи ($3.23) и самое короткое среднее нормализованное время на задачу (31.7 минуты).">
</p>

## Новости

- **[2026.12]** 📄 Опубликована [статья о Freehand](https://arxiv.org/abs/2612.02442), а пакет `freehand-ai` выложен в открытый доступ на [PyPI](https://pypi.org/project/freehand-ai/).

## Установка

Поддерживаемые платформы: **macOS и Linux**. CLI и веб-интерфейс также работают в Linux под WSL2.
**Нативная поддержка Windows появится скоро.** Десктопные сборки выпускаются для macOS (Apple Silicon и Intel) и
Linux (x64); подробности сборки в [desktop/README.md](desktop/README.md).

На macOS или Linux:

```bash
curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
```

Или установите из [PyPI](https://pypi.org/project/freehand-ai/) (Python 3.10+):

```bash
pip install freehand-ai
# или: uv tool install freehand-ai
```

Скрипт устанавливает [uv](https://docs.astral.sh/uv/), если его нет, а затем Freehand с собственным Python 3.12. Если
uv у вас уже есть, то же самое делает `uv tool install --python 3.12 git+https://github.com/microsoft/FreeHand`.
`freehand update` обновляет установку через uv tool. Чтобы работать над самим Freehand, см. [Разработку](#разработка).

## Быстрый старт

### Терминал

```bash
freehand login            # войти через ChatGPT (Plus или Pro); или по API-ключу: freehand login openai | anthropic
cd your/project
freehand                  # интерактивная сессия в этой папке
freehand -c               # продолжить последнюю сессию здесь
freehand -p "fix the failing test"   # без интерфейса: ход работы в stderr, итоговый ответ в stdout
freehand web              # те же сессии в окне браузера
```

Все команды, клавиши, слэш-команды и настройки описаны в [docs/usage.md](docs/usage.md) и
[docs/config.md](docs/config.md).

### Десктопное приложение (бета)

<p align="center">
  <img src="docs/assets/desktop-demo.webp" width="900" alt="Десктопное приложение Freehand открывается с анимированным логотипом. В проекте textkit дан запрос 'Add a word_count function to textkit.py, with tests.' GPT-6-astra читает код, добавляет функцию и семь тестов, запускает их и сообщает, что все 12 тестов проходят.">
  <br>
  <sub>GPT-6-astra в десктопном приложении с момента запуска. 22 секунды работы модели показаны на скорости 2×.</sub>
</p>

Десктопное приложение необязательно. Оно размещает рядом с беседой файлы, изменения, Git и терминал, а сессии и
настройки у него общие с терминалом, так что сессия, начатая в одном, продолжается в другом.

Неподписанные предварительные установщики (macOS Apple Silicon `.dmg`/`.zip` и Linux `.AppImage`, `.deb` и `.rpm`)
доступны на [GitHub Releases](https://github.com/microsoft/FreeHand/releases). Подписанные и нотаризованные сборки для
macOS пока не публикуются, поэтому перетащите **Freehand.app** в **Applications** и перед первым запуском один раз
снимите атрибут карантина:

```bash
xattr -cr /Applications/Freehand.app
```

Или соберите его из исходников (нужны Node 22.12 или новее и `freehand` из раздела [Установка](#установка)):

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand/desktop
npm install
npm run app        # собирает desktop/dist/mac-arm64/Freehand.app; `npm start` запускает без сборки
```

Войдите из приложения или командой `freehand login`. Подробнее в [desktop/README.md](desktop/README.md),
[docs/web-ui.md](docs/web-ui.md) и [docs/workbench.md](docs/workbench.md).

## Идея

https://github.com/user-attachments/assets/ed6a45ba-9923-444d-b872-0a55e5368f16

«Горький урок» (The Bitter Lesson) гласит, что знания, встроенные в системы ИИ, сначала помогают, но со временем
общие методы их перерастают. Популярные обвязки встраивают очень многое: промпты предписывают, как подходить к задаче,
наборы инструментов и тайм-ауты фиксируют, как действовать, а сжатие по порогу решает, что запомнить, — и всё это ещё
до того, как модель увидела задачу. Для слабых моделей эти заготовки служат костылём, для передовых становятся клеткой.
Freehand следует одному правилу: **дать модели оболочку, собственную память и счётчик, а всё остальное пусть она
решает сама.**

<p align="center">
  <img src="docs/assets/harness-overview.png" width="900"
       alt="Популярные обвязки (Codex, Claude Code, Gemini CLI, OpenCode, Pi) дают модели подробные инструкции, 20+ готовых инструментов, напоминания во время работы и автоматическое сжатие по фиксированному порогу. Freehand даёт ей описание среды выполнения длиной около 200 слов и один инструмент bash с тайм-аутами, которые задаёт сама модель, а свою историю модель сокращает сама.">
</p>

| Решение | Типичная обвязка | Freehand |
|---|---|---|
| Как подходить к задаче (стратегия) | правила, рабочие процессы и напоминания в длинном системном промпте | чисто описательный промпт среды выполнения, без правил |
| Какие инструменты использовать (исполнение) | десятки заранее спроектированных инструментов | один инструмент `bash`, из которого модель строит то, что нужно задаче |
| Сколько длится команда (исполнение) | фиксированные тайм-ауты и интервалы опроса | модель задаёт тайм-аут каждой команды и может запускать задачи в фоне |
| Что остаётся в контексте (память) | автоматическое сжатие по фиксированному порогу | модель сама управляет своим контекстом во время работы |

Автоматическое сжатие по-прежнему доступно как опция и по умолчанию выключено. Если вы его предпочитаете, включите его
в **Settings → Context** или в `config.json`; см. [docs/config.md](docs/config.md#optional-context-compaction).
Его реализация адаптирована из [pi](https://github.com/badlogic/pi-mono).

До начала задачи модель видит около 0.35K токенов и один инструмент. После каждого хода она также видит свой счётчик:
размер контекста, токены (с долей из кэша), стоимость и затраченное время.

Сторона, которую видит модель, намеренно остаётся такой маленькой. Сторона для человека полная: десктопное приложение
(бета), браузерный интерфейс (`freehand web`) и терминальный интерфейс, с потоковым Markdown, прерыванием, сессиями и
их возобновлением, отменой каждого хода, сменой модели, отображением стоимости и контекста и экспортом в HTML.
[`freehand acp`](docs/acp.md) также предоставляет того же агента по ACP v1 для редакторов и других локальных клиентов.

## Результаты

В 11 конфигурациях (пять бенчмарков с GPT-6-astra, Claude Opus 5.5 и Gemini 4 Carbon) у Freehand был самый высокий
балл и самая низкая стоимость в каждой из них, а также самое короткое среднее время на задачу. По сравнению с
фирменными обвязками он набрал на 5.1 пункта больше при стоимости на 49% ниже, а также обошёл OpenCode, Pi, DeepSeek
Harness и mini-swe-agent, который тоже работает только через bash. В контролируемом повторном запуске бок о бок на
одних и тех же машинах и API-эндпоинтах каждой из остальных обвязок потребовалось на 17–62% больше времени.

| Бенчмарк | Модель | Freehand (балл · стоимость задачи) | Фирменная обвязка (балл · стоимость задачи) |
|---|---|---|---|
| Terminal-Bench 4 | GPT-6-astra | **57.1%** · **$3.12** | Codex 54.6% · $5.88 |
| | Claude Opus 5.5 | **61.9%** · **$3.38** | Claude Code 54.9% · $4.91 |
| | Gemini 4 Carbon | **57.1%** · **$8.76** | Gemini CLI 49.5% · $13.72 |
| Terminal-Bench Science | GPT-6-astra | **63.8%** · **$7.71** | Codex 58.1% · $12.99 |
| | Claude Opus 5.5 | **55.2%** · **$8.16** | Claude Code 54.3% · $12.86 |
| Agents' Last Exam | GPT-6-astra | **67.5%** · **$1.92** | Codex 63.6% · $4.45 |
| | Claude Opus 5.5 | **66.5%** · **$1.16** | Claude Code 62.2% · $2.29 |
| OSWorld 2.1 | GPT-6-astra | **76.2%** · **$3.96** | Codex 68.3% · $14.94 |
| | Claude Opus 5.5 | **80.1%** · **$2.09** | Claude Code 74.9% · $7.49 |
| AutomationBench | GPT-6-astra | **49.5%** · **$0.56** | Codex 44.8% · $0.89 |
| | Claude Opus 5.5 | **54.4%** · **$0.19** | Claude Code 47.9% · $0.27 |

С моделями уровнем ниже порядок меняется на обратный. На Terminal-Bench 4 фирменная обвязка набирает больше с GPT-6 Sol
(Codex 34.9% против 29.2%), Claude Sonnet 5.5 (Claude Code 41.6% против 34.9%) и DeepSeek V4.1 Flash (DeepSeek Harness
28.9% против 23.8%). Freehand создан для передовых моделей; с моделью поменьше её фирменная обвязка может подойти вам
лучше.

Остальные базовые линии, абляции и анализ приведены в статье; [docs/benchmarks.md](docs/benchmarks.md) показывает, как
запускать бенчмарки с Freehand.

## Модели и провайдеры

| Провайдер | Как войти |
|---|---|
| OpenAI (по умолчанию) | `freehand login` с подпиской ChatGPT Plus или Pro, или `freehand login openai` с API-ключом |
| Anthropic | `freehand login anthropic`, затем `freehand --provider anthropic` |
| GitHub Copilot (экспериментально) | [Установите дополнительный SDK](docs/copilot.md), затем `freehand login copilot` |
| Amazon Bedrock | `freehand login bedrock` (Claude) или `freehand login bedrock-openai`, с API-ключом Bedrock и регионом |
| Azure OpenAI, Claude в Microsoft Foundry | `freehand login azure` или `freehand login azure-claude`, с API-ключом, ресурсом и развёртыванием |
| Google Vertex AI | `pip install 'freehand-ai[vertex]'` и `gcloud auth application-default login`, затем `freehand login vertex` (Gemini) или `freehand login vertex-claude`, с проектом |
| Любой OpenAI-совместимый Chat Completions API | `freehand --provider openai-chat --api-base <url> --api-key-env <VAR>` |
| Шлюз вроде LiteLLM, для GPT, Claude и Gemini за одним ключом | [docs/gateway.md](docs/gateway.md) |

`/model` переключает модель, а вместе с ней и провайдера, прямо в запущенной сессии.

## Безопасность

Freehand — локальный инструмент, который действует с вашими правами. У него нет песочницы и нет запросов на
подтверждение: границу вокруг Freehand проводите вы, а внутри неё каждое решение принимает модель.

- Команды выполняются от вашего имени, с вашими файлами, сетью, учётными данными и переменными окружения.
- Для кода, которому вы не доверяете, используйте контейнер или виртуальную машину:
  [docs/container.md](docs/container.md).
- Содержимое репозитория — недоверенный ввод. `AGENTS.md` и навыки проекта загружаются только в папках, которым вы
  доверяете.
- Никакой телеметрии. Freehand обращается только к сервису модели и MCP-серверам, которые вы настроили (в веб- и
  десктопном интерфейсах публичные веб-ссылки в ответах также подгружают значки сайтов из сервиса фавиконок Google; см.
  [docs/security.md](docs/security.md)).

Полная модель безопасности, включая отмену, локальные файлы и браузерный интерфейс, описана в
[docs/security.md](docs/security.md). Чтобы сообщить об уязвимости, см. [SECURITY.md](SECURITY.md).

## Разработка

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand
uv sync --extra dev
uv run pyflakes src tests
uv run pytest -q
```

Структура кода и правила внесения изменений описаны в [CONTRIBUTING.md](CONTRIBUTING.md) и [AGENTS.md](AGENTS.md).

<!-- agentopt-series:start -->
## 🧭 Серия AgentOpt

Freehand входит в серию **AgentOpt** от Microsoft Research. Каждый проект занимается одной частью агентной системы: её навыками, средами для обучения, оценщиком, который её судит, или обвязкой, в которой она работает. Проекты перечислены по дате выхода.

| Проект | Что делает | Статья | Код | Страница проекта |
|---|---|---|---|---|
| SkillLens | Изучает, что делает навыки, сгенерированные моделью, полезными: от опыта к извлечению и применению | [arXiv](https://arxiv.org/abs/2605.23899) | [Код](https://github.com/microsoft/SkillLens) | [Страница проекта](https://microsoft.github.io/SkillLens/) |
| SkillOpt | Обучает переиспользуемые навыки на естественном языке для замороженных агентов | [arXiv](https://arxiv.org/abs/2605.23904) | [Код](https://github.com/microsoft/SkillOpt) | [Страница проекта](https://microsoft.github.io/SkillOpt/) |
| Resource2Skill | Превращает руководства и ресурсы, написанные людьми, в исполняемые навыки агента | [arXiv](https://arxiv.org/abs/2606.29538) | [Код](https://github.com/microsoft/Resource2Skill) | [Страница проекта](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | Строит среды для обучения, которые нужны агенту | [arXiv](https://arxiv.org/abs/2611.41901) | [Код](https://github.com/microsoft/EnvOpt) | [Страница проекта](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | Развивает оценщики для открытых задач на основе отзывов людей | [arXiv](https://arxiv.org/abs/2612.02431) | [Код](https://github.com/microsoft/EvalOpt) | [Страница проекта](https://microsoft.github.io/EvalOpt/) |
| **Freehand** (этот репозиторий) | Агентная обвязка, которая оставляет решения модели | [arXiv](https://arxiv.org/abs/2612.02442) | [Код](https://github.com/microsoft/FreeHand) | [Страница проекта](https://microsoft.github.io/FreeHand/) |

Новые проекты AgentOpt уже в пути. Обзор: [страница серии AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series:end -->

## Участие в разработке

Проект приветствует вклад и предложения. См. [CONTRIBUTING.md](CONTRIBUTING.md).

## Цитирование

Если Freehand оказался полезен в вашем исследовании, пожалуйста, цитируйте:

```bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Zhuang, Bohan and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
```

## Товарные знаки

Этот проект может содержать товарные знаки или логотипы проектов, продуктов или сервисов. Разрешённое использование
товарных знаков или логотипов Microsoft регулируется
[Руководством Microsoft по товарным знакам и бренду](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general)
и должно ему соответствовать. Использование товарных знаков или логотипов Microsoft в изменённых версиях этого проекта
не должно вводить в заблуждение или подразумевать спонсорство Microsoft. Любое использование товарных знаков или
логотипов третьих сторон регулируется их правилами.

Freehand не аффилирован с OpenAI, Anthropic или Google и не одобрен ими. ChatGPT, Codex, Claude, Claude Code, Gemini и
Gemini CLI — товарные знаки их владельцев и упоминаются здесь только для описания совместимости.

## Лицензия

MIT. См. [LICENSE](LICENSE).
