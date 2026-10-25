# Размещение на сервере Cloud.ru

Один Linux-сервер, Docker Engine и Compose **2.24.0+**. Конфигурация поднимает приложение и Caddy; БД SQLite и сертификаты хранятся в отдельных volumes. Публичны только порты 80 и 443. Приложение работает одним worker, как и локальная версия.

## Первый запуск

В сетевых правилах Cloud.ru разрешить входящие TCP 80/443 и SSH со своего адреса. Если есть домен, направить его A-запись на публичный IP сервера. Если есть AAAA-запись, она тоже должна вести на этот сервер.

Передать репозиторий на сервер через Git или архив конкретного коммита. Например, из локального checkout:

```bash
git archive --format=tar.gz --output=/tmp/shturman.tar.gz HEAD
scp /tmp/shturman.tar.gz SERVER:/tmp/shturman.tar.gz
```

`SERVER` — настроенный SSH-алиас. Архив содержит только отслеживаемые файлы: локальные ключи, `.env`, база и `.venv` в него не входят. На сервере распаковать в отдельный каталог:

```bash
mkdir -p ~/shturman
tar -xzf /tmp/shturman.tar.gz -C ~/shturman
cd ~/shturman
cp .env.example .env
chmod 600 .env
```

Заполнить `LLM_API_KEY`, `LLM_BASE_URL` и `LLM_MODEL` в `.env` серверным редактором. Ключ остаётся на backend. Формат подключения организаторов можно подставить после выдачи доступа; до этого чат явно сообщает, что модель не подключена. Контейнер и интерфейс запускаются без ключа.

В том же `.env` задать `SITE_ADDRESS=demo.example.org` для домена. Caddy получает и обновляет HTTPS-сертификат автоматически при доступных портах и корректном DNS. Без домена оставить `SITE_ADDRESS=:80`: адрес демонстрации будет `http://PUBLIC_IP`.

```bash
docker compose -f compose.cloud.yml config --quiet
docker compose -f compose.cloud.yml up -d --build --wait
curl --fail http://127.0.0.1/health
```

При домене последнюю команду заменить на `curl --fail https://demo.example.org/health`. Ожидается `status: ok`; `model_configured` показывает только наличие настройки модели, а не доступность внешнего API.

## Проверка перед показом жюри

1. Открыть публичный адрес в новом браузере и отправить запрос на подбор отеля в Казани.
2. Сравнить отели, выбрать один, изменить бюджет или даты, проверить итог и подтвердить демозаказ.
3. Перезагрузить страницу: диалог и заказ должны восстановиться.
4. Выполнить `docker compose -f compose.cloud.yml restart app`, затем снова проверить восстановление в том же браузере.
5. Убедиться, что в карточках явно указано демонстрационное происхождение цены, а реальные погодные данные подписаны как исторические.

CI отдельно проверяет сборку Docker, конфигурацию Caddy, доступ через proxy и сохранение состояния после пересоздания контейнера. Полный диалог с моделью требует действующего API-ключа и проверяется после его настройки.

## Обновление и сохранность данных

В Git-checkout обновить код обычным `git pull --ff-only`; при доставке архивом распаковать новый архив в тот же каталог. `.env` отсутствует в архиве и сохраняется. Затем:

```bash
docker compose -f compose.cloud.yml up -d --build --wait
docker compose -f compose.cloud.yml logs --tail=100 app proxy
```

`docker compose down` сохраняет volumes. `down -v` удаляет БД и сертификаты, поэтому для обычной остановки его использовать нельзя. Имя проекта зафиксировано как `shturman`, volumes не зависят от имени каталога.

Копия БД создаётся штатным SQLite backup через работающий контейнер:

```bash
docker compose -f compose.cloud.yml exec -T app python -c 'import sqlite3; source=sqlite3.connect("/app/var/shturman.sqlite3"); target=sqlite3.connect("/app/var/backup.sqlite3"); source.backup(target); target.close(); source.close()'
docker compose -f compose.cloud.yml cp app:/app/var/backup.sqlite3 ./backup.sqlite3
```

Лимит сессии приложения проверяется между запросами модели. Общий денежный предел задаётся в настройках API-ключа провайдера. Платежи и заказы в приложении остаются демонстрационными.

Параметры Caddy и Compose сверены с [Caddyfile environment variables](https://caddyserver.com/docs/caddyfile/concepts#environment-variables), [Caddy reverse proxy](https://caddyserver.com/docs/quick-starts/reverse-proxy) и [Docker env_file](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/).
