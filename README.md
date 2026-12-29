# NAT Request Intake

## Локальный запуск (dev)

Требования: Docker с compose, Poetry. PostgreSQL и Keycloak в dev поднимаются в Docker (в проде — вне Docker, см. серверный `nat-platform` compose).

1. Скопировать `.env.example` в `.env` и отредактировать под среду.
2. Создать host-каталоги shared-томов (должны быть доступны для записи uid 1000):
   ```bash
   mkdir -p ../nat-result-aggregator/app/data/aggregated ./data/assomi
   ```
3. **Keycloak обязателен для работы API.** В базовом `docker-compose.yml` сервисы Keycloak закомментированы, но `fastapi_keycloak_middleware` запрашивает публичный ключ realm при первом же запросе (включая `/health`) — без Keycloak API не отвечает ни на один запрос и контейнер становится unhealthy. Поднимите Keycloak временным `docker-compose.override.yml` (сервисы `postgres` + `keycloak` из закомментированного блока базового compose, `Dockerfile.keycloak`, импорт `keycloak/realm-config.json`); файл игнорируется git. Учтите: поставляемый `realm-config.json` описывает только realm — clients/users/roles для полноценной авторизации нужно создать отдельно.
4. Запуск и проверка:
   ```bash
   docker compose up -d --build
   curl http://127.0.0.1:8000/health
   ```
   На некоторых хостах `localhost` (IPv6 `::1`) не доходит до проброшенных портов Docker — используйте `127.0.0.1`.
5. Агрегатор (`nat-result-aggregator`) поднимается своим compose и требует external-сетей:
   ```bash
   docker network create nat_shared_network
   # nat_request_intake_keycloak_network создаётся compose этого репозитория
   cd ../nat-result-aggregator
   cp .env.example .env.real   # отредактировать; KEYCLOAK_ENABLED=false для dev
   docker compose -f docker-compose.real.yml --env-file .env.real up -d --build
   curl http://127.0.0.1:8006/spin/health   # readiness Informix
   ```
   Миграции схемы выполняет только intake (`alembic upgrade head` в entrypoint `fastapi_app`); у агрегатора собственных миграций нет.

### Порты: dev compose vs серверный nat-platform

| Сервис | Dev (host) | Прод (host) |
|---|---|---|
| fastapi_app | 8000 | 8000 |
| email_poller | 8001 | 8001 |
| nat_task_status_worker | 8002 | 8002 |
| nat_batch_notify_worker | 8003 | 8003 |
| nat_result_aggregator | 8006 | 8004 |
| assomi_worker | 8004 | 8005 |
| intake_result_email_worker | 8005 | 8006 |
| Keycloak | 8080 (override) | вне Docker (`auth-ck.beltelecom.by`) |

Внутри контейнеров адреса сервисов одинаковы в обеих средах (`fastapi_backend:8000`, `spin_service:8002` в dev / `nat_result_aggregator:8004` в проде — задаются env-переменными `BATCH_NOTIFY_URL`/`BATCH_MATCH_SPIN_URL`).

## Счётчики этапов SPIN и ASSOMI

### SPIN (`aggregation_tasks`, отдаются в /spin/result-processing и мониторинге)

| Счётчик | Обозн. | Смысл |
|---|---|---|
| `total_lines` | R | строки агрегированного файла, прошедшие `_correct_line` |
| `total_to_match` | P | строки, распарсенные в (ip, timestamp, region) |
| `unique_input_count` | U | уникальные пары (ip, timestamp), взятые в обработку |
| `matched_count` | M_row | сопоставленные входные строки (с дубликатами) |
| `matched_unique_count` | M_uniq | уникальные пары, для которых нашлась сессия |
| `written_count` | W | строки, записанные в `*_spin_matched.csv` (уникальные полные сессии) |
| `parse_dropped_count` | вычисл. | R − P |
| `skipped_incomplete_count` | вычисл. | M_uniq − W |

### ASSOMI (`assomi_tasks`, отдаются в /assomi и мониторинге)

| Счётчик | Обозн. | Смысл |
|---|---|---|
| `total_lines` | T | непустые CSV-записи, прочитанные из всех spin-matched файлов (для manual ASSOMI — из загруженного файла) |
| `login_row_count` | L | записи с непустым логином (дубликаты считаются) |
| `unique_login_count` | F | уникальные полные логины |
| `unique_local_count` | C | уникальные локальные части (до `@`), отправленные в ASSOMI = взято на сопоставление |
| `found_count` / `missing_count` | | найдено / не найдено на уровне локальных частей; found + missing = C |
| `parse_dropped_count` | вычисл. | T − L |
| `duplicate_login_rows` | вычисл. | L − F (повторные сессии тех же абонентов) |
| `domain_collapsed_count` | вычисл. | F − C (схлопывание доменов) |
| `spin_written_matches_input` | мониторинг | T == W (SPIN); null для manual_assomi и неизвестных операндов; false = файлы изменились между стадиями |

### Инварианты

R ≥ P ≥ M_row ≥ M_uniq ≥ W = T ≥ L ≥ F ≥ C = found + missing = строк данных в ASSOMI CSV

Равенство `W = T` выполняется для источников `nat` и `manual_spin`.

### Примечания

- Счётчики пишутся только при успешном завершении задачи; у исторических и
  незавершённых задач поля равны `null`.
- При нескольких абонентах ASSOMI на одну локальную часть побеждает первый
  (first-wins), дубль логируется предупреждением.
- `force`-перезапуск SPIN в агрегаторе не сбрасывает ASSOMI-задачу каскадно;
  расхождение видно по `spin_written_matches_input=false`.