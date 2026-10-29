# Выкладка с личного ноутбука на Cloud.ru

Сервер: **`user1@37.18.102.46`**, ВМ `webapp-dev-vm`. На нём уже есть Delphi/dating с Caddy на портах 80/443. Здесь запускается только «Штурман»: отдельный Compose-проект `shturman-hackathon`, отдельная БД и порт **18080**. Конфигурация Delphi не меняется.

Команды для ноутбука рассчитаны на Bash/zsh: macOS, Linux либо WSL/Git Bash на Windows. На ноутбуке нужны Git и рабочий SSH-доступ к этой ВМ. Docker нужен только на сервере; используем уже установленный, Compose **2.24.0+**. Выполнять шаги последовательно; при ошибке команды остановиться и исправить её до продолжения.

Для первой выкладки выполнить шаги **1–6**. Раздел 7 понадобится при следующем обновлении.

## 1. Проверить вход с личного ноутбука

**На ноутбуке:**

```bash
ssh user1@37.18.102.46
```

Если вход требует конкретный закрытый ключ, использовать `ssh -i ~/.ssh/EXISTING_CLOUDRU_KEY user1@37.18.102.46`; этот же `-i` добавить к дальнейшим `ssh` и `scp`. `EXISTING_CLOUDRU_KEY` — путь к вашему рабочему ключу. Строка `ssh-rsa …` из консоли Cloud.ru является публичным ключом и для `-i` не подходит. `Permission denied (publickey)` означает, что вход ещё не настроен; до его решения выкладку продолжать нельзя.

**В открывшемся SSH-сеансе, на сервере:**

```bash
hostname
uname -m
sudo docker compose version
sudo docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
sudo ss -ltnp '( sport = :18080 )'
df -h
free -h
exit
```

Проверить свободное место и память. Для порта 18080 список должен быть пустым, кроме заголовка. Если порт занят, выбрать другой свободный и заменить его во всех последующих командах. Образ приложения рассчитан на `linux/amd64`; на ARM-сервере потребуется эмуляция или отдельная адаптация сборки.

## 2. Скачать код и передать архив

**На ноутбуке:**

```bash
git clone https://github.com/kaiyneee/ostrovok-.git shturman
cd shturman
git switch main
git pull --ff-only

git rev-parse HEAD > /tmp/shturman-version.txt
git archive --format=tar.gz --output=/tmp/shturman-source.tar.gz HEAD
scp /tmp/shturman-source.tar.gz /tmp/shturman-version.txt user1@37.18.102.46:/tmp/
ssh user1@37.18.102.46
```

Если этот checkout уже есть, вместо `git clone` перейти в него и выполнить `git pull --ff-only`. При приватном репозитории GitHub-авторизация требуется только на ноутбуке. На сервер передаётся архив коммита: без `.git`, локального `.env`, `.venv` и локальных сессий. Если был создан файл `secrets.env.age`, он может присутствовать в архиве, но сервер его не использует.

## 3. Распаковать релиз и настроить собственный `.env`

**Далее на сервере:**

```bash
SHTURMAN_BASE="$HOME/apps/shturman"
SHTURMAN_CONFIG="$HOME/.config/shturman/.env"
SHTURMAN_VERSION="$(cat /tmp/shturman-version.txt)"
SHTURMAN_RELEASE="$SHTURMAN_BASE/releases/$SHTURMAN_VERSION"

mkdir -p "$SHTURMAN_RELEASE" "$SHTURMAN_BASE/backups" "$HOME/.config/shturman"
chmod 700 "$SHTURMAN_BASE/backups" "$HOME/.config/shturman"
tar --no-same-owner --same-permissions -xzf /tmp/shturman-source.tar.gz -C "$SHTURMAN_RELEASE"

if [ ! -f "$SHTURMAN_CONFIG" ]; then
    install -m 600 "$SHTURMAN_RELEASE/.env.example" "$SHTURMAN_CONFIG"
fi
ln -sfn "$SHTURMAN_CONFIG" "$SHTURMAN_RELEASE/.env"
cd "$SHTURMAN_RELEASE"
nano "$SHTURMAN_CONFIG"
```

В редакторе заполнить существующие строки:

```dotenv
APP_PORT=127.0.0.1:18080
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=openai/gpt-6-luna
LLM_API_KEY=ВАШ_ОТДЕЛЬНЫЙ_КЛЮЧ
```

Заменить пример ключа настоящим. Если выдан другой OpenAI-совместимый провайдер, указать его endpoint, модель и ключ. Остальные строки можно оставить пустыми — приложение использует дефолты. `DATABASE_URL` оставить пустым: будет собственная SQLite в Docker volume. Конфигурация и БД Delphi для «Штурмана» не нужны. При последующих обновлениях существующие значения, включая выбранный `APP_PORT`, сохранять; повторно переносить пример не нужно.

`.env` хранится вне релизов, права — `600`; в Git он не попадает. При следующей выкладке существующий файл сохранится. `secrets.env.age` предназначен организаторам: расшифровать его может только обладатель их закрытого ключа. Для собственного сервера заполняется runtime `.env`, как выше.

## 4. Запустить только «Штурман»

**На сервере, из каталога релиза:**

```bash
chmod 600 "$SHTURMAN_CONFIG" &&
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml config --quiet &&
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml up -d --build --wait app &&
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml ps &&
curl --fail http://127.0.0.1:18080/health &&
ln -sfn "$SHTURMAN_RELEASE" "$SHTURMAN_BASE/current"
```

Нужны `status: ok` и, после заполнения ключа, `model_configured: true`. Наличие настройки не доказывает успешного обращения к LLM — его проверяем сообщением в интерфейсе.

Команды соединены `&&`: указатель `current` меняется только после успешного запуска и проверки HTTP.

Все команды управления используют **тот же `-p shturman-hackathon`** и постоянный `--env-file`. БД сохраняется в volume `shturman-hackathon_appdata` и переживает смену каталога релиза. У контейнера настроен автоматический запуск после перезагрузки при работающем Docker daemon.

Для этой ВМ не запускать `compose.cloud.yml`: его отдельный Caddy попытается занять уже используемые 80/443. Не выполнять `down -v`, `docker system prune` или команды управления Compose-проектом Delphi.

## 5. Проверить через SSH-туннель

**В новом терминале на ноутбуке:**

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:18080 user1@37.18.102.46
```

Оставить терминал открытым и перейти в браузере на **http://localhost:18080**. Дополнительные входящие порты Cloud.ru для этого не нужны.

Проверить запрос на отель в Казани: двое взрослых, будущие даты, три ночи, до 8 000 ₽ за ночь. Сравнить варианты, выбрать отель, изменить даты, подтвердить демозаказ и перезагрузить страницу. Диалог и заказ должны восстановиться. Цены и покупка остаются демонстрационными.

**На сервере** проверить сохранение сессий после пересоздания контейнера; скрипт создаёт отдельную тестовую сессию и не вызывает LLM:

```bash
python3 scripts/smoke_deployment.py prepare --url http://127.0.0.1:18080 --record /tmp/shturman-smoke.json
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml up -d --force-recreate --no-build --pull never --wait app
python3 scripts/smoke_deployment.py verify --url http://127.0.0.1:18080 --record /tmp/shturman-smoke.json
```

Ожидаются `prepare OK` и `verify OK`. Также проверить, что прежний адрес Delphi открывается и его контейнеры сохранили прежнее состояние.

## 6. Открыть временный публичный демодоступ

После проверки через туннель можно опубликовать отдельный **HTTP-порт 18080**, сохранив 80/443 за Delphi.

1. В Cloud.ru открыть группу безопасности сетевого интерфейса ВМ. Добавить **одно входящее TCP-правило для порта 18080**: свой адрес `/32` для личной проверки или `0.0.0.0/0` для общедоступного показа жюри. Если на ВМ включён firewall, разрешить этот же порт в нём; существующие правила SSH/Delphi сохранять.
2. На сервере открыть `nano "$SHTURMAN_CONFIG"` и заменить строку порта на `APP_PORT=0.0.0.0:18080`.
3. Пересоздать только приложение:

```bash
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml up -d --no-build --pull never --wait app
curl --fail http://127.0.0.1:18080/health
```

**На ноутбуке:**

```bash
curl --fail http://37.18.102.46:18080/health
```

Адрес для жюри: **http://37.18.102.46:18080/**. Проверить его в инкогнито с другой сети. Это временный HTTP-доступ; для постоянной публикации нужен HTTPS на отдельном hostname. Ключ LLM хранится на backend; общий предел расходов задаётся в настройках ключа провайдера.

Если нужен HTTPS через существующий Caddy Delphi, сначала проверить его активную конфигурацию и Docker-сеть. Добавляется отдельный hostname с маршрутом на «Штурман», затем выполняется проверка конфигурации и graceful reload. `127.0.0.1` внутри контейнера Caddy не является адресом хоста. Изменение должно сохраняться в постоянном startup-конфиге: один admin API reload или правка внутри контейнера потеряются при пересоздании. Это отдельная настройка; приведённые команды её автоматически не выполняют. Подпуть `/shturman` не поддерживается из-за абсолютных `/api` и `/static`.

## 7. Обновление и резервная копия

Перед **следующей** выкладкой сохранить работающий образ и копию БД. **На сервере:**

```bash
(
set -e
SHTURMAN_BASE="$HOME/apps/shturman"
SHTURMAN_CONFIG="$HOME/.config/shturman/.env"
SHTURMAN_OLD_RELEASE="$(readlink -f "$SHTURMAN_BASE/current")"
SHTURMAN_OLD_VERSION="$(basename "$SHTURMAN_OLD_RELEASE")"
SHTURMAN_BACKUP_ID="$(date -u +%Y%m%dT%H%M%SZ)-$SHTURMAN_OLD_VERSION"
SHTURMAN_BACKUP="$SHTURMAN_BASE/backups/$SHTURMAN_BACKUP_ID"
mkdir -p "$SHTURMAN_BACKUP"
chmod 700 "$SHTURMAN_BACKUP"
cd "$SHTURMAN_OLD_RELEASE"

SHTURMAN_CONTAINER="$(sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml ps -q app)"
SHTURMAN_IMAGE="$(sudo docker inspect --format '{{.Image}}' "$SHTURMAN_CONTAINER")"
sudo docker image tag "$SHTURMAN_IMAGE" "shturman-rollback:$SHTURMAN_BACKUP_ID"
sudo docker inspect --format '{{.Config.Image}}' "$SHTURMAN_CONTAINER" > "$SHTURMAN_BACKUP/image-name.txt"
printf 'shturman-rollback:%s\n' "$SHTURMAN_BACKUP_ID" > "$SHTURMAN_BACKUP/image-tag.txt"
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml exec -T app python -c 'import sqlite3; s=sqlite3.connect("/app/var/shturman.sqlite3"); d=sqlite3.connect("/app/var/pre-update.sqlite3"); s.backup(d); d.close(); s.close()'
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml cp app:/app/var/pre-update.sqlite3 "$SHTURMAN_BACKUP/sessions.sqlite3"
sudo chown "$(id -u):$(id -g)" "$SHTURMAN_BACKUP/sessions.sqlite3"
sudo chmod 600 "$SHTURMAN_BACKUP/sessions.sqlite3"
ln -sfn "$SHTURMAN_OLD_RELEASE" "$SHTURMAN_BASE/previous"
ln -sfn "$SHTURMAN_BACKUP" "$SHTURMAN_BASE/previous-backup"
)
```

Затем повторить шаги **2–5** для нового коммита. Старый релиз и образ сохраняются; `.env` не перезаписывается, volume остаётся тем же. Не запускать параллельные выкладки с двух ноутбуков: `/tmp/shturman-source.tar.gz` — один входящий архив. Копия на той же ВМ не защищает от потери диска; при необходимости забрать её на ноутбук по SSH.

### Откат образа

Если новая версия не заработала, **на сервере**:

```bash
SHTURMAN_BASE="$HOME/apps/shturman"
SHTURMAN_CONFIG="$HOME/.config/shturman/.env"
SHTURMAN_OLD_RELEASE="$(readlink -f "$SHTURMAN_BASE/previous")"
SHTURMAN_BACKUP="$(readlink -f "$SHTURMAN_BASE/previous-backup")"
SHTURMAN_IMAGE_NAME="$(cat "$SHTURMAN_BACKUP/image-name.txt")"
SHTURMAN_SAVED_TAG="$(cat "$SHTURMAN_BACKUP/image-tag.txt")"
cd "$SHTURMAN_OLD_RELEASE"
sudo docker image tag "$SHTURMAN_SAVED_TAG" "$SHTURMAN_IMAGE_NAME" &&
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml up -d --no-build --pull never --wait app &&
curl --fail http://127.0.0.1:18080/health &&
ln -sfn "$SHTURMAN_OLD_RELEASE" "$SHTURMAN_BASE/current"
```

Откат возвращает сохранённый образ под исходный тег, а затем запускает его без пересборки и скачивания. Поэтому следующие обычные команды Compose используют ту же версию. Рабочая БД и новые сессии сохраняются. Восстановление БД из копии — отдельное действие с остановкой приложения: оно удалит изменения после копирования; автоматически этого не делать. Перед версиями с изменением формата данных отдельно проверить обратную совместимость. Изменения runtime `.env` откат образа не отменяет.

## Диагностика

Из активного релиза на сервере:

```bash
cd "$HOME/apps/shturman/current"
SHTURMAN_CONFIG="$HOME/.config/shturman/.env"
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml ps
sudo docker compose --env-file "$SHTURMAN_CONFIG" -p shturman-hackathon -f docker-compose.yml logs --tail=80 app
```

- `Permission denied (publickey)` — нужен действующий SSH-ключ личного ноутбука.
- `address already in use` — порт занят; выбрать свободный и изменить `.env`, туннель и проверочные URL.
- Локальный `/health` отвечает, публичный нет — проверить адрес привязки `APP_PORT` и правила Cloud.ru/host firewall.
- `model_configured: false` — ключ не заполнен в серверном `.env`; после исправления выполнить `up -d --no-build --pull never --wait app`.
- Ключ настроен, но чат выдаёт ошибку — проверить доступность провайдера, имя модели и лимит ключа; healthcheck их не проверяет.

Не публиковать `.env` или вывод обычного `docker compose config`: он раскрывает значения. Для проверки синтаксиса используется `config --quiet`.

Справочные источники: [изоляция Compose-проектов](https://docs.docker.com/compose/how-tos/project-name/), [параметры compose up](https://docs.docker.com/reference/cli/docker/compose/up/), [Caddy reload](https://caddyserver.com/docs/command-line#caddy-reload), [инструкция Delphi](https://github.com/1TyuR1/dating/blob/58530786c74c04e435002feac125a025af51efb2/deploy/README.md).
