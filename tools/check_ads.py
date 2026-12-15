"""Локальная сверка посадочных и блоков «Параметры URL» Яндекс Директа."""
import argparse
import csv
import sys
from collections import Counter
from urllib.parse import parse_qsl, urlsplit


FIELDS = ("Услуга", "Ссылка на сайт", "Параметры кампании", "Параметры группы", "Параметры объявления")
LANDINGS = {
    "сушка": ("/sushka-pomescheniy", "/"),
    "откачка": ("/otkachka-vody-msc",),
    "потолок": ("/sliv-vody-s-natyazhnogo-potolka",),
}
TAGS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "callibri")


def parse_params(raw):
    """Сохраняем повторяющиеся ключи для диагностики, декодируем параметры один раз."""
    raw = raw.removeprefix("?")
    if raw and ("#" in raw or "://" in raw.split("=", 1)[0] or
                any("=" not in pair or not pair.split("=", 1)[0] for pair in raw.split("&") if pair)):
        raise ValueError("Нужна строка параметров вида ключ=значение&ключ=значение.")
    result = {}
    for key, value in parse_qsl(raw, keep_blank_values=True):
        result.setdefault(key, []).append(value)
    return result


def audit_row(row):
    """Возвращает только контролируемые сообщения, без пользовательских URL и значений меток."""
    service, link, *settings = (row[k].strip() for k in FIELDS)
    if not service or not link or "?" in (service, link, *settings):
        return ["Данных недостаточно для проверки."], []
    expected_paths = LANDINGS.get(service.casefold())
    if expected_paths is None:
        return ["Неизвестное направление, проверьте колонку «Услуга»."], []
    errors, notes = [], []
    try:
        url = urlsplit(link)
        if (url.scheme != "https" or url.hostname != "sushka-moskva.ru" or
                url.port not in (None, 443) or url.username is not None or
                url.password is not None or (url.path or "/") not in expected_paths):
            errors.append("Ссылка отличается от проверяемой посадочной для этого направления.")
        inline = parse_params(url.query)
        blocks = [parse_params(value) for value in settings]
    except ValueError:
        return errors + ["Не удалось разобрать ссылку или одну из строк параметров."], []

    # Применяется один целиком выбранный блок. Отдельно сохраняются параметры самой ссылки.
    active_level = next((i for i in reversed(range(len(blocks))) if blocks[i]), None)
    active = blocks[active_level] if active_level is not None else {}
    lower_sources = [inline] + blocks[:active_level]
    effective = {**inline, **active}
    for tag in TAGS:
        values = effective.get(tag)
        if values is None:
            if any(tag in block for block in blocks):
                errors.append(f"{tag} потерян при выборе блока с более высоким приоритетом.")
            else:
                errors.append(f"В итоговой ссылке отсутствует {tag}.")
            continue
        if len(values) > 1:
            errors.append(f"В итоговом источнике параметр {tag} указан несколько раз.")
        if any(not value.strip() for value in values):
            errors.append(f"У {tag} есть пустое значение.")
        if tag in active and any(tag in source and source[tag] != active[tag]
                                 for source in lower_sources):
            notes.append(f"Проверьте замену значения {tag} приоритетным блоком.")
    return errors, notes


def read_csv(stream):
    first = stream.readline()
    stream.seek(0)
    for delimiter in (";", ",", "\t"):
        headers = next(csv.reader([first], delimiter=delimiter), [])
        if all(headers.count(name) == 1 for name in FIELDS):
            return csv.DictReader(stream, delimiter=delimiter, strict=True)
    raise ValueError("Не найдены пять обязательных заголовков из шаблона CSV.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", metavar="CSV", help="локальная таблица, UTF-8")
    args = parser.parse_args(argv)
    counts = Counter()
    try:
        with open(args.csv_file, encoding="utf-8-sig", newline="") as f:
            reader = read_csv(f)
            for record, row in enumerate(reader, 1):
                counts["total"] += 1
                if None in row or any(row.get(col) is None for col in FIELDS):
                    problems, notes = ["Число столбцов в записи не соответствует заголовку."], []
                else:
                    problems, notes = audit_row(row)
                counts["errors"] += bool(problems)
                counts["notes"] += bool(notes)
                for message in problems + notes:
                    print(f"Запись {record}. {message}")
    except (OSError, UnicodeError, ValueError, csv.Error):
        print("Не удалось прочитать CSV. Проверьте файл, кодировку UTF-8 и заголовки шаблона.", file=sys.stderr)
        return 2
    if not counts["total"]:
        print("В CSV нет записей для проверки.", file=sys.stderr)
        return 2
    print(f"Проверено записей {counts['total']}. С замечаниями по маршруту или разметке {counts['errors']}. "
          f"С заменой значений для ручной сверки {counts['notes']}.")
    return int(bool(counts["errors"]))


if __name__ == "__main__":
    sys.exit(main())
