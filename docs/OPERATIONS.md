# XASS — operational reference

> Подробная техническая документация: установка, команды, переменные окружения и troubleshooting. Краткий обзор продукта находится в [главном README](../README.md).

Полный перенос с базой, медиа и ключами на другой VPS: [пошаговая миграция](MIGRATION.md). `deploy/backup.sh` теперь создаёт проверяемый полный архив вместо небезопасного копирования работающего SQLite-файла; `deploy/restore.sh` подготавливает новую установку без повторного ввода секретов.


- Telegram webhook + `/panel` (кнопки: статус, сервер, ПК, логи, настройки, экспорт).
- Heartbeat от агентов (`PC_AGENT`/`SERVER_AGENT`) с offline/recovered-уведомлениями.
- Логирование сообщений/правок/удалений (что реально доступно через Bot API updates).
- `SAVE_MODE` режимы (`SAVE_OFF`, `SAVE_BASIC`, `SAVE_FULL`, `SAVE_PRIVATE_ONLY`, `SAVE_GROUPS_ONLY`).
- При `SAVE_FULL` тексты и метаданные индексируются на backend, а байты медиа сохраняются только выбранными Windows‑агентами.
- Экспорт логов в CSV.
- Мониторинг CPU/RAM/DISK/NET/uptime + статусы systemd-сервисов.
- Edit alerts are sent as formatted cards (old/new/diff + message link) to notify chat.
- Telegram Mini App с мобильным центром управления, подключением ПК и удалёнными командами.
- Полноценное приложение XASS для Windows с установщиком, меню «Пуск», автозапуском и ассоциацией файлов `.xass`.
- Подписанные автообновления Windows-клиента из актуальной серверной папки `pc_client`.
- Подключение Windows-клиента одним файлом `xass-connect.xass` с адресом сервера и короткоживущим pair-code.
- Скачивание установщика и удалённая блокировка Windows из Telegram Mini App.

## Структура

- `app/main.py` - FastAPI backend.
- `app/telegram_handler.py` - обработка webhook updates, `/panel`, callbacks.
- `app/services/message_logging.py` - логирование сообщений/правок/удалений и медиа.
- `app/services/heartbeat.py` - heartbeat и определение offline.
- `app/services/agent_commands.py` - очередь команд обновления/перезапуска агентов.
- `app/services/agent_updates.py` - сборка и подпись пакетов обновления ПК-клиента.
- `agent/agent.py` - кроссплатформенный агент (Windows/Linux).
- `pc_client/desktop_app.py` - оконное приложение XASS для Windows.
- `pc_client/build_installer.ps1` - воспроизводимая сборка приложения и Windows-установщика.
- `miniapp.php` - Telegram Mini App.

## Быстрый старт (локально)

1. Установить Python 3.11+.
2. Создать `.env`:
   - `copy .env.example .env` (Windows) или `cp .env.example .env` (Linux).
3. Установить зависимости:
   - `python -m venv .venv`
   - Windows: `.venv\\Scripts\\activate`
   - Linux: `source .venv/bin/activate`
   - `pip install -r requirements.txt`
4. Запустить backend:
   - `uvicorn app.main:app --host 0.0.0.0 --port 8000`

На Windows всё это можно сделать одной командой: `run_server.bat`. Скрипт при необходимости установит Python 3.12 через `winget`, создаст `.venv`, установит зависимости и запустит backend. На Linux аналогичную подготовку выполняет `install.sh`.

## Настройка webhook

Укажите USE_POLLING=false, непредсказуемые TELEGRAM_WEBHOOK_PATH (один сегмент URL)
и TELEGRAM_SECRET_TOKEN, отдельный SETUP_API_KEY без префикса change-me.
Прокси должен передавать X-Telegram-Bot-Api-Secret-Token без изменений. Если
вебхук раньше работал без секрета, сначала подготовьте секрет и зарегистрируйте
вебхук с ним при обновлении. Без секрета входящие команды не принимаются.

После публикации backend наружу (HTTPS), выполнить:

```bash
curl -X POST "https://YOUR_HOST/telegram/setup-webhook" \
  -H "X-Api-Key: <SETUP_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"public_base_url":"https://YOUR_HOST"}'
```

Webhook будет установлен на:
`https://YOUR_HOST/telegram/webhook/<TELEGRAM_WEBHOOK_PATH>`

## Запуск агента

### Linux/Windows

```bash
python agent/agent.py \
  --server-url http://127.0.0.1:8000 \
  --api-key <AGENT_API_KEY> \
  --source-name my-pc \
  --source-type PC_AGENT \
  --interval-sec 30
```

Опции:
- `--include-processes` - top процессов в payload.
- `--disable-now-playing` - отключить попытку собрать now playing.
- По умолчанию агент не использует системный proxy (`trust_env=False`), чтобы localhost не уходил в прокси.
- Если нужен proxy, добавьте `--trust-env-proxy`.

## Локальный запуск бота без внешнего URL (Polling)

Если хотите, чтобы бот работал полностью локально (без webhook/ngrok), включите polling:

В `.env`:

```env
USE_POLLING=true
```

Запуск backend:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

В этом режиме backend сам забирает апдейты у Telegram через `getUpdates`.
`/telegram/setup-webhook` не нужен.

Оставьте ровно один активный процесс получения обновлений. Если ранее стоял
вебхук, снимите его вручную в момент согласованного переключения, сохраняя
очередь (drop_pending_updates=false). Запуск и ошибка 409 больше не удаляют
вебхук; старый параметр POLLING_DROP_PENDING_UPDATES игнорируется. В диагностике
владельца различаются конфликт, ограничение частоты, ошибка доступа и время
с последнего успешного опроса. /health остаётся проверкой только HTTP-процесса.

## Команды бота

- `/panel` - главное меню.
- `/status` - heartbeat статус источников.
- `/server` - метрики сервера.
- `/pc` - статус ПК-агентов.
- `/agents` - панель управления агентами (список, удаление, инструкция добавления).
- `/pairpc` - создать одноразовый код привязки для нового ПК-агента.
- `/agentzip` - отправить в чат ZIP-архив `pc_client` + одноразовый pair-code (только owner).
- `/logs` - последние логи с предыдущей/текущей версией при правках.
- `/export` - CSV экспорт.
- `/media <chat_id> <message_id>` - отправить сохранённые медиа по сообщению.
- `/chats` - список сохранённых переписок.
- `/chat <chat_id>` - последние сообщения выбранной переписки.
- `/deleted` - последние удалённые сообщения.
- `/archive` - состояние локального архива; `/archive on <агент>` и `/archive off <агент>` выбирают ПК‑хранилища.
- `/setnotify` - выставить текущий чат как канал уведомлений.
- `/seturl <url | off>` - сохранить URL сервера для автогенерации готовых команд (без плейсхолдеров).
- `/setiphoneshortcut <icloud_url | off>` - сохранить iCloud-ссылку на готовый iPhone Shortcut (кнопка импорта в боте).
- `/quiettime <ЧЧ:ММ-ЧЧ:ММ>` - задать диапазон тихих часов вручную.
- `/profile_panel` - панель редактирования контента профиля сайта (только owner).
- `/projects` - панель управления проектами (добавить/редактировать/удалить/featured/фон страницы, только owner).
- `/weatherloc <Название | Широта | Долгота | Timezone>` - задать локацию автопогоды через бота (только owner).
- `/weatherrefresh` - принудительно обновить погоду сейчас (только owner).
- `/nowsource <pc|iphone|vk>` - выбрать источник now listening (только owner; без аргумента показывает кнопки переключения).
- `/iphonehook` - показать endpoint и ключ для iPhone webhook (только owner).
- `/connect_iphone` (`/addiphone`) - автонастройка iPhone hook: бот генерирует ключ и присылает готовую команду.
- `/iphoneshortcut` (`/shortcut_iphone`) - отправить готовую заготовку для iOS Shortcuts с автоподставленными endpoint/ключом.
- `/connect_vk` (`/addvk`, `/vksetup`) - инструкция и OAuth-ссылка для VK.
- `/vkset <vk_user_id> <vk_access_token>` - сохранить VK-данные без перезапуска.
- `/vkclear` - очистить VK-данные.
- `.muz [исполнитель - трек]` - отправить музыкальную карточку (обложка + трек + альбом + кнопки поиска VK/Shazam/Google/Yandex Music). Если аргумент не указан, берется reply-текст или текущее `now_listening_text`.
- `.weather [локация]` - отправить карточку погоды в текущий диалог (температура, ощущается, ветер, влажность + кнопки Google/Яндекс/2GIS/Windy). Если локация не указана, используется сохраненная локация из профиля.

## Важные ограничения (честно)

- Онлайн/оффлайн Telegram-аккаунта владельца напрямую через Bot API не гарантируется.
  В проекте используется безопасный `heartbeat`.
- Удалённые/исчезающие сообщения нельзя гарантированно восстановить.
  Логируется только то, что система реально успела получить.

## Debian + systemd

Шаблоны:
- `deploy/systemd/serverredus-backend.service`
- `deploy/systemd/serverredus-agent.service`

Подправьте пути (`/opt/serverredus`), пользователя и переменные, затем:

```bash
sudo cp deploy/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now serverredus-backend
sudo systemctl enable --now serverredus-agent
```

Быстрое обновление установленного сервера:

```bash
./deploy/update.sh
```

Скрипт проверяет хеш `requirements.txt`, поэтому не запускает лишний `pip install`, перезапускает backend и ждёт готовность `/health` с шагом 250 мс. Сетевые вызовы Telegram после старта выполняются в фоне и больше не задерживают доступность API.

## Бэкапы

Минимальный скрипт:
- `deploy/backup.sh`

Пример:

```bash
chmod +x deploy/backup.sh
./deploy/backup.sh /opt/serverredus /opt/serverredus-backups
```

## Что заполнить для запуска

- `BOT_TOKEN`
- `OWNER_USER_ID`
- `AUTHORIZED_USER_IDS` (через запятую)
- `ADMIN_USER_IDS` (через запятую, опционально)
- `NOTIFY_CHAT_ID`
- `MONITORED_SERVICES`
- `AGENT_API_KEY`
- `AGENT_PAIR_CODE_TTL_MINUTES`, `AGENT_PAIR_CODE_LENGTH`
- `TELEGRAM_WEBHOOK_PATH`, `TELEGRAM_SECRET_TOKEN`, `SETUP_API_KEY`
- `TELEGRAM_BOT_USERNAME` — username бота без `@` для входа в iPhone/PWA
- `TELEGRAM_BOT_IDENTITY_CACHE_PATH` — локальный кэш username бота; вход продолжает работать при временной недоступности Telegram `getMe`
- `PWA_COOKIE_SECURE=true` на публичном HTTPS-сайте
- `PROFILE_JSON_PATH`, `PROFILE_BACKUPS_DIR`, `PROFILE_AUDIT_LOG_PATH`
- `PROFILE_AVATARS_DIR`
- `PROFILE_PUBLIC_URL` (опционально, для кнопки/ссылки в предпросмотре)
- `NOW_PLAYING_SOURCE_DEFAULT` (`pc_agent` / `iphone` / `vk`)
- `IPHONE_NOW_PLAYING_API_KEY`, `IPHONE_NOW_PLAYING_STALE_MINUTES`
- `VK_USER_ID`, `VK_APP_ID`, `VK_ACCESS_TOKEN`, `VK_API_VERSION`, `VK_NOW_PLAYING_REFRESH_MINUTES`

## Troubleshooting

- `409 Conflict` in polling (`getUpdates`):
  - This means more than one bot process is consuming updates.
  - Stop all duplicate `uvicorn` / bot instances and keep only one polling backend.
- `403 Forbidden` on `sendMessage`:
  - Bot cannot write to target chat/user.
  - Open a direct chat with the bot and run `/setnotify` in the chat where bot must post alerts.
- `400 Bad Request` on `copyMessage` / `deleteMessage`:
  - Telegram permissions differ by chat type and Business mode.
  - In some chats message deletion/copy is restricted by Telegram and may fail.
- `400 Bad Request` on `answerCallbackQuery`:
  - Callback is stale or already consumed; this is non-critical and handled gracefully.
- Deleted messages:
  - Bot API does not guarantee delete events for every chat type.
  - For supported delete updates, backend now stores a delete tombstone even if original message was not logged yet.
- Security:
  - If bot token appeared in logs, regenerate token in BotFather and update `.env`.

## Режим "Не в сети"

Добавлены команды:
- `/away on` - включить режим "Не в сети"
- `/away off` - выключить режим
- `/away` - показать подсказку и текущий статус
- `/awaytext <текст>` - задать автоответ пользователям
- `/awayfor <минуты>` - включить режим "не в сети" на ограниченное время
- `/awaytime <ЧЧ:ММ-ЧЧ:ММ | off>` - включить/обновить расписание режима "не в сети"
- `/awayallow <list|clear|add ID|remove ID>` - белый список пользователей, которым можно писать в режиме "не в сети"

Как работает режим:
- Когда режим включён, входящее сообщение от неавторизованного пользователя:
  - получает автоответ;
  - копируется в чат уведомлений (карточка + копия оригинала);
  - удаляется из исходного чата (если Telegram разрешает удаление в этом чате).
- Можно добавить исключения через `/panel` -> `Настройки` -> `Кому можно писать`:
  - `➕ Добавить контактом`
  - `➖ Удалить контактом`
  Контакт добавляется по `user_id`, отправлять нужно контакт Telegram-пользователя.

## Отдельная папка для ПК

Для установки на отдельный компьютер добавлена папка:
- `pc_client`

Что внутри:
- `pc_client/run_agent.bat` — запуск агента (с автоустановкой venv и зависимостей).
- `pc_client/install_autostart.bat` — добавить агент в автозагрузку Windows.
- `pc_client/uninstall_autostart.bat` — убрать из автозагрузки.
- `pc_client/client_agent.py` — клиент с первым интерактивным запуском (IP/URL сервера, код привязки, имя ПК).

Сценарий:
1. Скопировать папку `pc_client` на нужный ПК.
2. Запустить `run_agent.bat`.
3. Ввести IP/URL сервера, код привязки из `/agents` и имя ПК (или Enter).
4. Сервер зарегистрирует ПК и при первом подключении отправит подсказку с командой переименования:
   - `/pcname <старое_имя> <новое_имя>`

### Переход со старого агента на установщик

Установщик 0.7+ запускает `XASSMigrator.exe` до первого старта приложения. Мигратор:

- останавливает старые `desktop_app.py` / `client_agent.py` только в известных папках XASS;
- переносит рабочий `pc_client/config.json` в `%LOCALAPPDATA%\XASS\config.json`, если новый конфиг ещё не создан;
- удаляет старый `ServerredusPCAgent.vbs` и старые служебные файлы обновления;
- сохраняет исходники и исходный конфиг старой папки как резервную копию.

После этого новый установленный XASS становится единственным агентом в автозагрузке.

Если VPS временно недоступен, последнюю стабильную сборку можно скачать напрямую: [XASS-Setup.exe](https://github.com/lucifervalter-a11y/XASS/releases/download/agent-latest/XASS-Setup.exe). Mini App автоматически использует эту ссылку как резервную и не буферизует весь установщик в PHP/WebView.

## XASS на экране «Домой» iPhone

`miniapp.php` одновременно работает как Telegram Mini App и устанавливаемая PWA:

1. Откройте XASS внутри Telegram и перейдите в `Инструменты` → `iPhone и веб-приложение`.
2. Укажите публичный HTTPS-адрес сервера, например `https://redvps.site`, и нажмите `Создать ссылку для iPhone`.
3. XASS сохранит публичный адрес, попробует обновить кнопку Mini App у бота и выдаст одноразовую ссылку сроком на 10 минут.
4. Откройте эту ссылку в Safari. Код проверяется один раз, после чего удаляется из адресной строки, а браузер получает подписанную `HttpOnly`-сессию владельца.
5. Нажмите `Поделиться` → `На экран Домой`. Установленное PWA продолжит работать без повторного Telegram Login Widget.
6. В `Инструменты` → `Face ID и Passkey` зарегистрируйте устройство. После этого вход и подтверждение блокировки/перезапуска ПК будут использовать Face ID, Touch ID или Windows Hello.

Одноразовый код хранится в БД только как SHA-256-хэш, аннулируется после первого использования и не отправляется серверу в URL: он расположен после `#`, поэтому не попадает в HTTP-логи. Создание новой ссылки отзывает предыдущую.

`/setdomain` в BotFather остаётся дополнительной настройкой кнопки и резервного Telegram Login Widget, но больше не блокирует вход iPhone. В режиме разработки по обычному HTTP можно временно задать `PWA_COOKIE_SECURE=false`; публичный iPhone-сценарий принимает только HTTPS.

Добавляйте ключ и входите по одному и тому же адресу XASS. Если встроенный браузер Telegram не поддерживает Passkey, откройте одноразовую ссылку в Safari, Chrome или Edge и зарегистрируйте ключ там. При отмене проверки можно повторить добавление кнопкой; незавершённый ключ не сохраняется.

После загрузки новой версии PWA появится кнопка `Обновить приложение` в разделе `iPhone и веб-приложение`. Сначала сохраните изменения, затем нажмите кнопку. Автоматической перезагрузки посреди входа или работы с формой нет. Без интернета приложение показывает страницу отсутствия связи; для входа, данных и команд нужен сервер.

`Проверить обновление` в разделе сервера показывает ошибки Git отдельно от отсутствия обновлений. Обновление устанавливает проверенный commit из настроенной ветки только через fast-forward. Если локальная история разошлась с GitHub, сначала согласуйте изменения в репозитории; при недоступном GitHub установка не начинается.

## Архив сообщений на ПК

1. Установите агент версии `0.10.0` или новее.
2. В Windows‑приложении откройте `Настройки`, выберите папку локального архива и сохраните настройки.
3. В Mini App раскройте нужный агент и нажмите `Хранить архив здесь`, либо выполните `/archive on ИМЯ_АГЕНТА` в боте.
4. Агент синхронизирует события примерно раз в пять секунд. Тексты, версии и отметки удаления попадают в локальный `xass-archive.sqlite3`, файлы — в подпапку `media`.
5. Один и тот же архив можно включить сразу на нескольких агентах; каждый хранит независимую копию.

Backend не записывает новые медиафайлы на VPS: во время синхронизации он обновляет временный Telegram file path и передаёт поток авторизованному агенту. Если Telegram уже перестал отдавать файл, Mini App покажет метаданные, а сохранённая ранее локальная копия останется на ПК.

Ограничение Telegram: событие `deleted_business_messages` доступно только для Business‑диалогов, которые Telegram передал подключённому бизнес‑боту. Удаления произвольных сообщений обычный Bot API не раскрывает, поэтому обещать перехват «всего Telegram» технически невозможно.

## Делегирование доступа и Telegram Business

Владелец бота может выдавать доступ другим пользователям для подключения бота к их собственному аккаунту Telegram Business и чтения удалённых сообщений.

### Команды управления (только владелец):
- `/grant <user_id> [business|deleted|music|all]` — выдать доступ по ID.
- Ответом на пересланное сообщение пользователя: `/grant [all|music]` — автоматическое распознавание пользователя.
- `/revoke <user_id>` (или ответом на сообщение): отозвать доступ и отключить активные подключения.
- `/access` — интерактивный список всех выданных доступов со статусом Business‑подключения и кнопками быстрого отзыва.
- В главном меню `/start` доступна кнопка `👥 Доступы`.

### Для делегированных пользователей:
1. Пользователь переходит в Telegram: *Настройки → Telegram Business → Чат-боты*.
2. Добавляет бота.
3. Бот подтверждает подключение. При удалении или редактировании сообщений в бизнес-чатах пользователя, уведомление с оригинальным текстом и медиа приходит напрямую в его личный диалог с ботом.
4. Доступные пользователю команды:
   - `/deleted` — просмотр собственных удалённых сообщений.
   - `/chats` — список своих бизнес-диалогов.
   - `/chat <id>` — история диалога.
   - `/help` — инструкция.
5. Изоляция данных: владелец бота и делегированные пользователи получают уведомления и видят архивы только своих бизнес-подключений.

## Away + активность ПК

В режиме `/away on` автоответ теперь может дополняться текущей активностью ПК (через два переноса строки):
- что слушает (now playing),
- либо активное окно/приложение (например браузер/ChatGPT, если доступно).

## iPhone + VK для now listening

Можно выбрать источник now listening:
- `pc_agent` — стандартно с ПК-агента.
- `iphone` — внешний webhook (например, из Shortcuts на iPhone).
- `vk` — авто-чтение статуса музыки из VK API.

Команды:
- `/nowsource <pc|iphone|vk>` — переключить источник.
- `/iphonehook` — показать endpoint + ключ для iPhone.
- `/iphoneshortcut` — отправить «почти готовую» установку Shortcut (endpoint, ключ, кнопка открытия Shortcuts).
- `/setiphoneshortcut https://www.icloud.com/shortcuts/...` — добавить кнопку `📥 Импортировать Shortcut`.
- В `/agents` есть быстрые кнопки переключения источника (`ПК / iPhone / VK`).
- В `/agents` есть кнопки `🍎 Подключить iPhone`, `🧩 Установить Shortcut` и `🟦 Подключить VK`.
- Быстрая автогенерация iPhone ключа: `/connect_iphone`.
- Быстрое подключение VK токена: `/vkset <vk_user_id> <vk_access_token>`.
- Перед этим один раз задайте URL: `/seturl https://ваш-домен` (или `http://IP:PORT`).

iPhone webhook endpoint:
- `POST /profile/now-playing/external`
- Header: `X-Api-Key: <IPHONE_NOW_PLAYING_API_KEY>`
- JSON: `{"text":"Artist - Title","source":"iphone"}`
  или `{"artist":"Artist","title":"Title","source":"iphone"}`

Пример curl:

```bash
curl -X POST "https://YOUR_HOST/profile/now-playing/external" \
  -H "X-Api-Key: <IPHONE_NOW_PLAYING_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"artist":"Artist","title":"Title","source":"iphone"}'
```

Для VK:
- рекомендуемый способ: `/connect_vk` и затем `/vkset <vk_user_id> <vk_access_token>`;
- можно старым способом через `.env`: `VK_USER_ID` + `VK_ACCESS_TOKEN`;
- выберите режим `/nowsource vk`.
- (опционально) для готовой OAuth-ссылки задайте `VK_APP_ID` в `.env`.

## Редактор профиля сайта

Для безопасного редактирования контента страницы используется только JSON-файл профиля:
- `PROFILE_JSON_PATH` (по умолчанию `./data/profile.json`)
- никаких произвольных операций с файлами бот не делает
- ключевые авто-поля:
  - `now_listening_auto_enabled`, `now_listening_updated_at`
  - `weather_auto_enabled`, `weather_location_name`, `weather_latitude`, `weather_longitude`, `weather_timezone`, `weather_refresh_minutes`, `weather_updated_at`

Что умеет `/profile_panel`:
- ✏️ редактирование `name/title/bio/username/telegram_url/avatar_url`
- 🔗 управление `links[]` (добавить/удалить/переименовать)
- 🧩 управление `stack[]`
- 📝 изменение `quote`
- 🎵 `now_listening_text`
- 🌤 `weather_text`
- 🎧 авто-синхронизация `now_listening_text` с последнего `PC_AGENT` heartbeat
- 🌦 авто-погода (Open-Meteo) по полям `weather_location_name/weather_latitude/weather_longitude/weather_timezone`
- ⏱ авто-обновление погоды раз в `weather_refresh_minutes` (по умолчанию 60 минут)
- 👁 предпросмотр текущего профиля
- ♻️ откат к последней резервной копии

После каждого сохранения:
- создается бэкап `PROFILE_BACKUPS_DIR/profile_YYYYMMDD_HHMMSS.json`
- записывается аудит в `PROFILE_AUDIT_LOG_PATH`

Аватары:
- сначала откройте `/profile_panel` -> `🖼 Аватары`, затем отправьте фото/image-файл в этот же чат
- случайные фото/скриншоты из других чатов теперь игнорируются
- новый файл автоматически станет текущим `avatar_url` в профиле
- листание аватаров доступно в `/profile_panel` -> `🖼 Аватары`

## Projects page

- New web page: `/projects.php` (also `/projects/`).
- Data source: `data/projects.json` (or `PROJECTS_JSON_PATH` env override).
- Background source: `data/site_config.json` key `projects_background` (or `SITE_CONFIG_JSON_PATH` env override).
- Profile page now has a direct button to open Projects.

## One-file installer (Linux)

Fast setup from a clean server in one command:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/lucifervalter-a11y/XASS/main/bootstrap-install.sh)
```

What this does:
- downloads/updates repo to selected folder;
- runs `install.sh` interactive wizard automatically;
- asks for required values (BOT token, owner/admin IDs, keys, mode).

To auto-run project after install:
1. In wizard select mode `server`.
2. Confirm `Install systemd services now?` -> `y`.
3. Services will be enabled and started (`serverredus-backend`, optional `serverredus-agent`).

Manual fallback (if you already have project files):

```bash
chmod +x install.sh
./install.sh
```

## Agent Pairing (Auto Key for PC)

New flow for PC agent onboarding:

1. In bot open `/agents`:
   - press `🔑 Код подключения` (or command `/pairpc`) for pair-code only;
   - or press `📦 Скачать ZIP для ПК` (or command `/agentzip`) to get ready archive + pair-code.
2. On PC run:

```bat
run_agent.bat --server-url http://<SERVER_IP>:8001 --pair-code <PAIR_CODE>
```

You can also run `run_agent.bat` without args and enter URL + code in wizard.

What changed:
- Server endpoint `POST /agent/pair/claim` issues a per-device key.
- Heartbeat accepts both keys:
  - global `AGENT_API_KEY` (backward compatibility)
  - issued per-agent key.
- Agent key is bound to source name and is updated on `/pcname` rename.

New ENV options:
- `AGENT_PAIR_CODE_TTL_MINUTES` (default `15`)
- `AGENT_PAIR_CODE_LENGTH` (default `8`)
