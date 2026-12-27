# ![LinkOS — короткие ссылки на своём сервере](docs/images/cover.svg)

<p align="center">
  <a href="#быстрый-старт"><strong>Быстрый старт</strong></a> ·
  <a href="#первая-ссылка-через-api">curl</a> ·
  <a href="docs/API.md">API</a> ·
  <a href="#настройки">Настройки</a> ·
  <a href="#тесты">Тесты</a>
</p>

**Один QR-код на весь митап.** До встречи `go.example.com/meetup` ведёт на регистрацию. После выступления укажите в LinkOS адрес записи доклада. Код на афише продолжит работать, а история переходов сохранится.

LinkOS объединяет управление ссылками, генерацию QR-кодов в SVG и аналитику в одной панели. Данные хранятся в SQLite. Сервер сам раздаёт интерфейс, отдельная сборка не нужна.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img src="docs/images/dashboard.png" width="100%" alt="Обзор LinkOS на демонстрационных данных. Переходы за неделю, устройства посетителей и последние ссылки">
</picture>

<details>
<summary><strong>Как это выглядит на телефоне</strong></summary>

<p align="center">
  <img src="docs/images/mobile-create.png" width="32%" alt="Создание короткой ссылки meetup">
  <img src="docs/images/mobile-qr.png" width="32%" alt="Копирование адреса и скачивание QR-кода">
  <img src="docs/images/mobile-stats.png" width="32%" alt="График переходов и распределение по устройствам">
</p>

</details>

## Быстрый старт

Понадобятся Git и Python 3.10+ с поддержкой SQLite. Команды для Bash в Linux и macOS установят единственную зависимость сервиса — [Segno](https://segno.readthedocs.io/) для QR-кодов.

> [!IMPORTANT]
> Встроенный сервер слушает все сетевые интерфейсы. Запускайте этот пример в изолированной среде разработки. Стандартный ключ `dev-secret-key` даёт полный доступ.

```bash
git clone https://github.com/Mil1n/URL-Shortener.git
cd URL-Shortener
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
PORT=9000 python -m src.server
```

1. Откройте **`http://127.0.0.1:9000/`** и введите API-ключ. После перезагрузки страницы ключ потребуется снова.
2. Нажмите **Новая ссылка**, укажите длинный URL и выберите короткое имя или оставьте поле пустым.
3. Откройте короткую ссылку в новой вкладке. Вернитесь в **Обзор** и нажмите **Обновить**. Нажатие на число переходов в строке ссылки покажет её статистику за всё время.

> [!TIP]
> **Перед печатью** задайте `SHORTENER_BASE_URL` с адресом сервиса, доступным с телефона. Скачайте SVG в разделе **QR-коды** и проверьте его камерой. Адрес `127.0.0.1` на телефоне указывает на сам телефон.

## Первая ссылка через API

Оставьте сервер запущенным. Во втором терминале создайте ссылку с именем `meetup`. Если это имя уже занято вашей ссылкой, задайте `BASE` и `KEY`, а запрос создания пропустите.

```bash
BASE=http://127.0.0.1:9000
KEY=${SHORTENER_API_KEY:-dev-secret-key}

curl -fsS "$BASE/api/links" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"slug":"meetup","destination_url":"https://example.com/registration"}'
```

Сохраните QR-код, смените назначение и проверьте, куда теперь ведёт ссылка.

```bash
curl -fsS "$BASE/qr/meetup" -o meetup.svg

curl -fsS -o /dev/null -X PATCH "$BASE/api/links/meetup" \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"destination_url":"https://example.com/recording"}'

curl -sS -o /dev/null -w '%{http_code} → %{redirect_url}\n' "$BASE/meetup"
curl -fsS "$BASE/api/links/meetup/stats" -H "X-API-Key: $KEY"
```

Первая строка ответа — `302 → https://example.com/recording`. В статистике новой ссылки вы увидите `"total_clicks":1`. Скачивание SVG само по себе переходов не добавляет.

| Что ещё можно сделать | Где посмотреть |
| --- | --- |
| Загрузить ссылки из CSV и добавить UTM-метки | [Импорт и метки](docs/API.md#импорт-и-метки) |
| Разделить трафик между двумя страницами | [Варианты назначения](docs/API.md#варианты-назначения) |
| Сравнить переходы за 7, 14 или 30 дней | [Аналитика](docs/API.md#аналитика) |
| Дать коллеге доступ только к отчётам и списку ссылок | [Ключи и права](docs/API.md#ключи-и-права) |
| Получать события `click.created` | [Вебхуки](docs/API.md#вебхуки) |

## Настройки

Передавайте переменные окружения при запуске сервера из корня проекта.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `PORT` | `8080` | Порт сервера. В примерах выбран `9000` |
| `SHORTENER_BASE_URL` | Схема и хост запроса | Публичный адрес для коротких ссылок и QR-кодов |
| `SHORTENER_DB_PATH` | `shortener.db` | Файл SQLite. Родительский каталог должен существовать |
| `SHORTENER_API_KEY` | `dev-secret-key` | Ключ с полным набором прав |
| `SHORTENER_WORKSPACE_ID` | `default` | Рабочая область основного ключа |
| `SHORTENER_WEBHOOK_TIMEOUT` | `2` | Тайм-аут HTTP-запроса к получателю вебхука в секундах |

### Перед публикацией

- Замените стандартный ключ, настройте HTTPS и используйте WSGI-сервер для эксплуатации. Точка входа — [`src.server:app`](src/server.py).
- Учитывайте, что [предпросмотр](docs/API.md#маршруты) публичный. В SQLite сохраняются исходные User-Agent и Referer. Для подсчёта уникальных переходов используется хэш IP и User-Agent.
- Ограничители частоты запросов работают в памяти одного процесса. Доставку вебхуков нужно запускать отдельно.

## Тесты

В активированном виртуальном окружении запустите серверные тесты на временных базах SQLite.

```bash
python -m unittest discover -s tests -v
```

<details>
<summary><strong>Браузерный тест с независимым чтением QR-кода</strong></summary>

[Сценарий Playwright](tests/browser_smoke.py) запускает сервер на свободном порту, создаёт ссылку через интерфейс и скачивает SVG. ZXing считывает код с изображения. Тест меняет адрес назначения, проверяет редирект и статистику, затем отключает ссылку и ожидает `410 Gone`.

```bash
python -m pip install playwright pillow zxing-cpp
python -m playwright install chromium
PYTHONPATH=. python tests/browser_smoke.py -v
```

Если команда `chromium` уже доступна в `PATH`, установку браузера можно пропустить.

</details>

---

[Сервер](src/server.py) · [Интерфейс](src/web/) · [Тесты](tests/) · [Планы развития](docs/PRODUCT_STRATEGY_RU.md)

### Надёжность API

Некорректные даты и параметры пагинации возвращают HTTP 400. Импорт CSV ограничен 1 МБ и 1000 строками на запрос. Короткие ссылки не кэшируют перенаправление и не передают Referer на целевой сайт.
