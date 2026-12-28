# LinkOS API

[← Быстрый старт](../README.md#быстрый-старт) · [Маршруты](#маршруты) · [Примеры](#ссылки) · [Ошибки](#ошибки)

Запустите сервер по [инструкции](../README.md#быстрый-старт). В отдельном терминале задайте адрес сервера и ключ. Ключ по умолчанию не выдаётся; задайте свой секретный ключ.

```bash
BASE=http://127.0.0.1:9000
KEY=${SHORTENER_API_KEY:?Задайте собственный API-ключ}
```

Запросы к `/api/*` требуют заголовок `X-API-Key`. Тела запросов и ответов используют JSON в UTF-8, кроме загрузки CSV. Примеры ниже можно выполнить по порядку. Для повторного запуска выберите свободные имена ссылок.

## Маршруты

| Метод и путь | Право | Результат |
| --- | --- | --- |
| `GET /health` | Публичный | `{"status":"ok"}` |
| `GET /{slug}` | Публичный | Записывает переход и возвращает `302` с заголовком `Location` |
| `GET /preview/{slug}` | Публичный | Показывает адрес назначения и параметры ссылки без перехода, без ID рабочей области |
| `GET /preview/{slug}/page` | Публичный | HTML-предпросмотр адресов без скриптов и автоматического перенаправления |
| `GET /qr/{slug}` | Публичный | Возвращает SVG с коротким адресом |
| `GET /api/links` | `links:read` | Список ссылок и данные о страницах |
| `POST /api/links` | `links:write` | Создаёт ссылку и возвращает `201` |
| `PATCH /api/links/{slug}` | `links:write` | Меняет назначение, срок действия или доступность |
| `DELETE /api/links/{slug}` | `links:write` | Отключает ссылку, сохраняя имя и историю |
| `POST /api/links/import` | `links:write` | Принимает CSV и сообщает результат по строкам |
| `GET /api/overview` | `links:read` | Сводка рабочей области, со статистикой при наличии `stats:read` |
| `GET /api/links/{slug}/stats` | `stats:read` | Статистика одной ссылки |
| `GET /api/keys` | `keys:read` | Список ключей без их секретных значений |
| `POST /api/keys` | `keys:write` | Выпускает ключ |
| `GET /api/webhooks` | `webhooks:read` | Список подписок |
| `POST /api/webhooks` | `webhooks:write` | Создаёт подписку |
| `POST /api/webhooks/deliveries/process` | `webhooks:write` | Обрабатывает до 20 ожидающих доставок |

Браузер открывает панель на `/` и `/admin`. Для совместимости `GET /admin` с заголовком `X-API-Key` и правом `links:read` возвращает HTML-таблицу последних 50 ссылок рабочей области.

> [!NOTE]
> Отключение и истечение срока блокируют редирект. Предпросмотр и QR-код существующей ссылки остаются публичными. Предпросмотр раскрывает в том числе адреса вариантов A/B.

## Ссылки

Обязательное поле `destination_url` принимает адрес HTTP или HTTPS. Проверка отклоняет встроенные учётные данные, локальные имена и частные IP-адреса. Метка `safety_status` служит подсказкой и не гарантирует безопасность сайта.

Если пропустить `slug`, сервер сгенерирует имя из семи символов. Собственное имя должно быть уникальным во всём сервисе и содержать от 3 до 64 латинских букв, цифр, дефисов или знаков подчёркивания. Служебные имена перечислены в [validation.py](../src/validation.py).

```bash
curl -fsS "$BASE/api/links" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"destination_url":"https://example.com/meetup/schedule","slug":"schedule"}'

curl -fsS "$BASE/preview/schedule"
curl -fsS "$BASE/qr/schedule" -o schedule.svg
```

В ответе создания есть `slug`, `short_url`, `destination_url`, `created_at`, `expires_at`, `is_active`, `workspace_id` и `safety_status`. Для ссылок с несколькими адресами добавляется массив `destinations`.

### Поиск

```bash
curl -fsS "$BASE/api/links?q=sched&is_active=true&limit=10&offset=0&include_clicks=true" \
  -H "X-API-Key: $KEY"
```

- `q` ищет по короткому имени и адресу назначения. `is_active` проверяет только флаг включения. У включённой ссылки срок уже мог истечь.
- `created_from` и `created_to` ограничивают даты создания. По умолчанию новые ссылки идут первыми. `sort=created_at` выводит сначала старые.
- `limit` задаёт размер страницы от 1 до 500, по умолчанию 100. `offset` задаёт число пропускаемых записей. В ответе есть массив `links` и объект `pagination` с полями `total`, `limit` и `offset`.
- `include_clicks=true` добавляет к каждой строке `total_clicks` за всё время, если ключу доступно `stats:read`.

### Отключение и возврат в работу

```bash
curl -fsS -X DELETE "$BASE/api/links/schedule" -H "X-API-Key: $KEY"

curl -fsS -X PATCH "$BASE/api/links/schedule" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"is_active":true,"expires_at":null,"destination_url":"https://example.com/slides"}'
```

Для `expires_at` укажите дату в ISO 8601, например `2030-07-01T18:00:00Z`. Дата без часового пояса трактуется как UTC. Значение `null` снимает ограничение.

## Импорт и метки

CSV должен начинаться со строки заголовков. Обязательна только колонка `destination_url`. Можно добавить `slug`, `expires_at` и метки `utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, `utm_term`. Эти же метки работают в JSON при создании ссылки и при обновлении её адреса.

```bash
curl -fsS "$BASE/api/links/import" \
  -H "X-API-Key: $KEY" -H 'Content-Type: text/csv' \
  --data-binary @- <<'CSV'
destination_url,slug,utm_source,utm_campaign
https://example.com/tickets,poster,print,meetup
https://example.com/tickets,invite,email,meetup
CSV
```

Для готового файла замените `@-` и блок с данными на `@links.csv`. Проверьте оба массива в ответе. `created` содержит созданные ссылки, `errors` — номера строк и причины ошибок. Статус `201` означает, что удалось создать хотя бы одну ссылку.

## Варианты назначения

Чтобы разделить переходы примерно поровну, укажите два одинаковых веса и включите основной URL в список вариантов.

```bash
curl -fsS "$BASE/api/links" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{
    "slug": "tickets",
    "destination_url": "https://example.com/a",
    "destinations": [
      {"label":"a","url":"https://example.com/a","weight":1},
      {"label":"b","url":"https://example.com/b","weight":1}
    ]
  }'
```

Вес — целое число от 1 до 10 000. Если в массиве нет основного URL, сервер добавляет вариант `control` с весом 100. Для одной ссылки посетитель с теми же IP и User-Agent получает тот же вариант, пока набор вариантов неизменен. Распределение видно в `variants` в статистике ссылки.

`PATCH` не меняет список вариантов. Для нового распределения создайте отдельную ссылку.

## Аналитика

```bash
curl -fsS "$BASE/api/overview?days=14" -H "X-API-Key: $KEY"
curl -fsS "$BASE/api/links/schedule/stats?include_recent=true" -H "X-API-Key: $KEY"
```

**Рабочая область.** `days` принимает 7, 14 или 30. По умолчанию учитываются 7 календарных дней, включая сегодня, по UTC. Сводка содержит `workspace_id`, `total_links`, `active_links` и `can_edit`. С правом `stats:read` добавляется объект `stats` с числами переходов, рядом `clicks_by_day` и распределением `devices`. Активные ссылки считаются на момент запроса с учётом срока действия.

**Одна ссылка.** Без фильтров статистика охватывает всё время. Параметры `date_from` и `date_to` задают включительные границы в ISO 8601. Параметр `include_recent=true` добавляет до 10 последних переходов. Для получения исходного User-Agent добавьте также `include_user_agent=true`.

| Поля | Как читать |
| --- | --- |
| `total_clicks`, `unique_clicks` | Все переходы, включая ботов, и число разных хэшей IP и User-Agent. Один посетитель с разных устройств может учитываться несколько раз |
| `bot_clicks`, `bot_ratio` | Число и доля запросов, которые [классификатор](../src/analytics.py) распознал как бот по User-Agent |
| `top_referrers`, `clicks_by_day` | Источники и динамика по дням. Отсутствующий Referer обозначается как `direct` |
| `devices`, `browsers`, `operating_systems`, `countries`, `variants` | Разбивка по устройствам, браузерам, ОС, странам и вариантам назначения |

Страна берётся из заголовка `CF-IPCountry` или `X-Country`. Без них сервер возвращает `UNKNOWN`.

## Ключи и права

Основной ключ задаётся через `SHORTENER_API_KEY`. Для просмотра панели и аналитики можно выпустить отдельный ключ без доступа к редактированию.

```bash
curl -fsS "$BASE/api/keys" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"name":"reports","scopes":["links:read","stats:read"]}'
```

Сохраните `api_key` из ответа в менеджере секретов. Получить исходное значение повторно нельзя. Для выпущенных ключей в SQLite хранится SHA-256-хэш. При создании можно задать `expires_at`. Без явного списка прав выдаются `links:read`, `links:write` и `stats:read`. Право `keys:write` позволяет назначать новым ключам только подмножество прав текущего ключа; выдавайте его только администраторам.

## Вебхуки

Чтобы подписаться на переходы, замените пример адреса на свой HTTPS-приёмник. Сохраните поле `secret` из ответа для проверки подписи.

```bash
curl -fsS "$BASE/api/webhooks" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/hooks/linkos","events":["click.created"]}'
```

При переходе сервер записывает событие в очередь. Для отправки вызывайте `POST /api/webhooks/deliveries/process` из планировщика. Запрос обрабатывает до 20 доставок собственной рабочей области, для каждой доступно до трёх попыток. Доставка выключена по умолчанию. Оператор должен явно включить её и задать точный список доверенных HTTPS-получателей в окружении. Обработка требует основного ключа; перенаправления не выполняются, остальные события остаются в очереди.

Получатель вычисляет HMAC-SHA256 от исходных байтов тела запроса с ключом `secret` и сравнивает шестнадцатеричную строку с заголовком `X-Shortener-Signature`. Для сравнения используйте функцию с постоянным временем выполнения, например `hmac.compare_digest` в Python.

## Ошибки

| HTTP | Что проверить |
| --- | --- |
| `400` | Формат тела запроса, адреса, короткого имени или срока действия. Для CSV проверьте `errors` |
| `401` | Наличие и срок действия ключа |
| `403` | Права ключа на выбранное действие |
| `404` | Путь, имя ссылки и принадлежность рабочей области |
| `409` | Имя уже занято. Отключённые ссылки сохраняют свои имена |
| `410` | Ссылка отключена или истёк срок действия |
| `429` | Достигнут лимит запросов. Повторите попытку через минуту |

## Link Studio

Все маршруты под `/api/studio/` требуют ключ. Любые приватные данные и изменения ограничены областью авторизованного ключа; ответы не кэшируются. Для модулей используются следующие дополнительные маршруты.

| Метод и путь | Права | Результат |
| --- | --- | --- |
| `GET /api/studio/organize` | `links:read` | Папки и ссылки, `q`, `tag`, `folder`, `limit`, `before` |
| `POST /api/studio/organize/folders` | `links:write` | Создать именованную папку |
| `PATCH/DELETE /api/studio/organize/folders/{id}` | `links:write` | Переименовать или удалить пустую папку |
| `PATCH /api/studio/organize/links/{slug}` | `links:write` | Сохранить `folder_id`, `tags`, `note` |
| `POST /api/studio/qr` | `links:read` | QR-карточка прямого действующего адреса своей ссылки; `slug`, `palette`, `size` |
| `GET /api/studio/analytics?days=30` | `links:read` + `stats:read` | Агрегаты двух смежных завершённых UTC-периодов; необязательный `slug` |
| `GET /api/studio/audit/events` | `links:read` | События с момента обновления, `limit`, `before` |
| `GET /api/studio/audit/inventory` | `links:read` | Отключённые и просроченные ссылки |
| `GET /api/studio/audit/review/{slug}` | `links:read` | Текущие адреса, возможность восстановления и ревизия |
| `POST /api/studio/audit/restore/{slug}` | `links:read` + `links:write` | Включить отключённую действующую ссылку с `confirm: true` и актуальной `revision` |
| `GET /api/studio/security` | соответствующие права разделов | Доступные операции, флаги, метаданные ключей |
| `POST /api/studio/security/keys/{id}/revoke` | `keys:read` + `keys:write` | Необратимый отзыв своего дополнительного ключа (`confirm`, `confirm_key_id`) |
| `GET /api/studio/security/destinations?slug=...` | `links:read` | Текущие точные адреса собственной ссылки |
| `POST /api/studio/security/retention/preview` | `stats:read` + `keys:write` | Предварительная выборка старых кликов (`days`: 30/90/180/365) |
| `POST /api/studio/security/retention/prune` | `stats:read` + `keys:write` | Только после явного подтверждения точной предварительной выборки; не автоматический процесс |

Подтверждение восстановления и очистки использует актуальное состояние базы; при изменении данных предварительную проверку нужно выполнить снова. Для нового QR-кода выберите активную ссылку с единственным назначением. Короткий динамический QR на прежнем маршруте `/qr/{slug}` остаётся доступен.
