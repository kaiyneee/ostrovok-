# Развёртывание 29 октября 2026

Единственное активное размещение «Штурмана»: https://shturman.37.18.102.46.sslip.io на существующей VM Cloud.ru `webapp-dev-vm` (`user1@37.18.102.46`). HTTP по IP также доступен: http://37.18.102.46. DNS-имя предоставляет внешний сервис sslip.io; HTTPS обслуживает Caddy.

## Контейнер и постоянные данные

Исходники: `/opt/shturman/current`. Runtime-конфигурация: `/opt/shturman/secrets/runtime.env`, права `600`; `.env` в исходниках является ссылкой на этот файл. Секреты не входят в образ или архив исходников. Проект Compose — `shturman`, SQLite хранится в volume `shturman_appdata`.

После перехода в `current`:

```bash
sudo docker compose -f compose.cloud.yml -f deploy/compose.shared.yml config --quiet
sudo docker compose -f compose.cloud.yml -f deploy/compose.shared.yml up -d --build --wait app
sudo docker compose -f compose.cloud.yml -f deploy/compose.shared.yml logs --tail=50 app
```

Не запускать отдельный proxy из базового Compose: порты 80/443 обслуживает существующий Caddy. Дополнительный файл отключает отдельный proxy через профиль `standalone`. Приложение не публикует собственный порт на хосте и связано с Caddy отдельной сетью `shturman_edge`. Не использовать `down -v`: это удалит БД. Изменения окружения применять через `up -d --wait app`, чтобы контейнер был пересоздан с новыми значениями.

## Модель GigaChat

Выбрана `GigaChat-3-Ultra`, endpoint `https://api.giga.chat/v1`, scope `GIGACHAT_API_PERS`. Бесплатный баланс Ultra в указанном пользователем проекте Studio — 50 млн токенов до 23 октября 2027 (снимок на 29 октября 2026). Покупка пакетов и изменение тарифа не выполнялись.

`LLM_PROVIDER=gigachat` выбирает нативный адаптер OAuth/functions. Access token кешируется, обновляется до истечения и при 401; запросы одного worker выполняются последовательно. Метаданные `functions_state_id` сохраняются между моделью и инструментами. Корневой CA поставляется в `app/certs/` и применяется только клиентом GigaChat, с включённой проверкой TLS.

Ключ GigaChat хранится в закрытом runtime-файле; в Git его нет. Старый `secrets.env.age` с настройкой OpenRouter удалён из текущей ветки как неактуальный. Перед сдачей жюри потребуется отдельно подготовить актуальный файл для организаторов с предназначенным им ключом.

Проверки адаптера: OAuth и список моделей — HTTP 200; реальный вызов инструмента `get_weather`; реальный запрос HTTP API на отель в Казани — HTTP 200, инструменты `update_brief`, `search_hotels`, `compare_hotels`, два предложения и ответ пользователю. В полном наборе 90 тестов успешны, один PostgreSQL-тест пропущен без тестовой БД.

## Совместная работа с Delphi

В `/opt/delphi/current/deploy/Caddyfile` добавлен отдельный блок из `deploy/Caddyfile.shared`. В текущей Compose-конфигурации Delphi сохранены внешняя сеть `shturman_edge` для `web` и read-only mount Caddyfile. Конфигурация применена через `caddy reload`; остальные сервисы не перезапускались. Исходные файлы сохранены в `/opt/shturman/backups/proxy-20261029T055933Z`.

При будущей выкладке Delphi необходимо сохранить дополнительный host-маршрут и сеть. Исходная страница Delphi до и после интеграции побайтово совпадала. Тестовая сессия «Штурмана» на публичном HTTPS API сохранялась после force-recreate контейнера.

## Zoo удалён

По последнему указанию пользователя копия на `168.113.209.131` удалена: контейнер, volume БД, образ, Docker-сеть, отдельный host Nginx, сертификат и каталог `/home/deploy/shturman`. Compose магазина восстановлен побайтово; исходный `app.conf` не менялся. Магазин отвечает HTTP 200. Локальная копия SQLite перед удалением сохранена в игнорируемом Git файле `var/zoo-removed-20261029.sqlite3` с правами `600`.
