# CodexSwapper

Минималистичное Windows-приложение на базе `pywebview` + Microsoft Edge WebView2 для быстрого переключения аккаунтов **OpenAI Codex (ChatGPT) CLI / Desktop**, мониторинга квот и базовой диагностики сети/VPN.

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0A0B0E?style=flat-square)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-22C55E?style=flat-square)

## Скачать готовый `.exe`

Не нужно ставить Python — скачай готовый файл из раздела Releases:

- **[Скачать CodexSwapper.exe (v1.0.0)](https://github.com/drag46795-beep/CodexSwapper/releases/download/v1.0.0/CodexSwapper.exe)** (~13 МБ, Windows 10/11)
- [Все релизы](https://github.com/drag46795-beep/CodexSwapper/releases/latest)

После скачивания просто запусти `CodexSwapper.exe` (требуется Microsoft Edge WebView2 Runtime — в Windows 10/11 обычно уже установлен).

## Возможности

- **Переключение аккаунтов в один клик** — атомарная замена `%USERPROFILE%\.codex\auth.json` (поддерживается переменная `CODEX_HOME`).
- **Автобэкапы и автосинхронизация** — перед каждым `Swap`, повторным входом или восстановлением сохраняется снимок в `%USERPROFILE%\.codex-accounts\backups\` (хранится до 25 копий), а свежий refresh-токен текущего профиля возвращается обратно в профиль.
- **Актуальные лимиты Codex (остаток)** — отображает реальный остаток по 5-часовому и 7-дневному окнам через `https://chatgpt.com/backend-api/wham/usage`, дату/время сброса и `исп. %` в таблице «Лимиты» и подсказках.
- **Добавление аккаунтов как в ChatGPT** — кнопка «Добавить аккаунт» сохраняет текущую сессию (если ещё не сохранена) или запускает авторизацию через `codex login` (автоматически ищет `codex` в `PATH` и в `%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe`), а при отсутствии CLI открывает `https://chatgpt.com/auth/login` в браузере.
- **Диагностика VPN и обхода** — проверяет доступность `chatgpt.com`, `auth.openai.com`, `api.openai.com`, статус доступа к Usage API, активные VPN-адаптеры, системный прокси и потенциально конфликтующие процессы (например, одновременную работу DPI-обходчиков и VPN).
- **Интерфейс WebView2** — глубокая обсидиановая тёмная тема, светлая, OLED и системная темы, чёткие векторные SVG-иконки, поиск (`Ctrl+K`), обновление (`Ctrl+R`), управление стрелками/`Enter`, компактный режим и контекстное меню профилей.

## Как устроено хранение данных

- Активный файл Codex: `%USERPROFILE%\.codex\auth.json` (переопределяется через `CODEX_HOME`)
- Профили, бэкапы, настройки, кэш лимитов и аватаров: `%USERPROFILE%\.codex-accounts\` (переопределяется через `CODEX_SWAP_HOME`)

> **Важно о безопасности:** токены никогда не отправляются на сторонние серверы и не отображаются в интерфейсе. Единственный сетевой запрос с токеном — `GET https://chatgpt.com/backend-api/wham/usage` для получения остатков лимитов. Подробнее — в [SECURITY.md](SECURITY.md).

## Требования

- Windows 10 / 11
- Microsoft Edge WebView2 Runtime (предустановлен в большинстве систем Windows 10/11)
- Для запуска из исходников или сборки: Python 3.10+

## Запуск из исходников

```powershell
git clone https://github.com/drag46795-beep/CodexSwapper.git
cd CodexSwapper

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python main.py
```

## Сборка standalone `.exe`

```powershell
pip install -r requirements-dev.txt
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Готовый файл появится в `dist\CodexSwapper.exe`.

## Структура проекта

```text
CodexSwapper/
├── main.py                  # Точка входа pywebview / WebView2
├── backend.py               # Логика профилей, бэкапов, лимитов и диагностики VPN
├── ui/
│   ├── index.html           # Разметка интерфейса и векторные SVG-иконки
│   ├── styles.css           # Темы (Dark / Light / OLED) и стили
│   └── app.js               # Логика UI и взаимодействие с Python-мостом
├── app_icon.png / .ico      # Иконка приложения (16..256 px)
├── build.ps1                # Скрипт сборки одного .exe через PyInstaller
├── requirements.txt         # Зависимости запуска
├── requirements-dev.txt     # Зависимости разработки и сборки
├── SECURITY.md              # Политика безопасности и приватности
└── .github/workflows/
    └── build.yml            # CI-сборка Windows .exe в GitHub Actions
```

## Примечания и частые вопросы

- **Нужно ли перезапускать Codex после Swap?** Да — уже запущенные сессии Codex CLI / Desktop кэшируют токен при старте.
- **Почему HTTP 403 при проверке лимитов не всегда означает истёкший токен?** Ошибка `403` может приходить от Cloudflare или из-за неподдерживаемого региона — приложение отличает `401` (истёкший токен) от `403` (ограничение доступа / VPN).
- **Эндпоинт `wham/usage`** является внутренним эндпоинтом OpenAI — формат ответа может меняться со временем.

## Лицензия

[MIT](LICENSE)
