# NAT Request Intake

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