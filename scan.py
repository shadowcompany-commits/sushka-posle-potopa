"""Поиск возможных заказов СУХО в извещениях 44-ФЗ."""
import argparse
import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

MOSCOW = timezone(timedelta(hours=3))
REGIONS = {77: "Москва", 50: "Московская область"}
# object_info учитывает русскую морфологию. Раздельные запросы не зависят от синтаксиса OR.
TERMS = ("откачка", "осушение", "просушка", "сушка", "затопление", "подтопление")
PAGE_SIZE = 50
PAGES = 4

EXCLUDE = re.compile(
    r"сточн\w* вод|канализац|\bжбо\b|бытов\w* отход|ассенизац|септик|илосос|"
    r"выгреб|нефтепродукт|пищев\w* отход|\bбель[еяю]|прачечн|зерносуш|сухофрукт|"
    r"одежд|обув[ьи]|спецодежд|текстил|сушильн\w* шкаф|сушил\w* для рук"
)
BUILDING = re.compile(
    r"помещени|здани|подвал|цокол|квартир|паркинг|склад|стяжк|перекрыти|офис|коттедж|жил\w* дом|"
    r"\bстен(?:а|ы|ой|е|у|ам|ах|ами)?\b|\bпол(?:а|ы|ов|у|ом|ам|ами|ах)?\b"
)
EQUIPMENT = re.compile(r"оборудован|аппарат|агрегат|осушител|вентилятор|насос|установк|техник|машин|компрессор")
GOODS = re.compile(r"поставк|приобретени|закупк")
RENTAL = re.compile(r"аренд|прокат|лизинг")
WORK = re.compile(
    r"(?:услуг|работ)\w*\s+(?:по\s+)?(?:аварийн\w*\s+|профессиональн\w*\s+)?"
    r"(?:откач|осуш|просуш|сушк|ликвидац|устранен|восстанов)"
)
DAMAGE = re.compile(r"затоплен|подтоплен|протечк|после залив|ликвидац.{0,35}залив|пожаротушен")
DRY = re.compile(r"осушени|просуш|\bсушк|высушивани")
PUMP = re.compile(r"откач(?:к|ив)|водоотлив")


class SourceError(Exception):
    pass


class RateLimited(SourceError):
    pass


def retry_seconds(header):
    if not header:
        return 61
    value = header.strip()
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        until = parsedate_to_datetime(value)
        if until.tzinfo is not None:
            return max(0, (until - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        pass
    return 61


class NoRedirect(HTTPRedirectHandler):
    # Never forward the production credential to another endpoint.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, demo):
        self.host = "v2test.gosplan.info" if demo else "v2.gosplan.info"
        self.headers = {"Accept": "application/json", "User-Agent": "SUHO-procurement-monitor/1.0"}
        self.interval = 6.5 if demo else 0.5
        self.last_request = 0.0
        self.retry_at = 0.0
        self.stop_at = time.monotonic() + 540
        self.opener = build_opener(NoRedirect())
        if not demo:
            key = os.environ.get("GOSPLAN_API_KEY")
            if not key:
                raise SourceError("Для продуктового API требуется секрет GOSPLAN_API_KEY.")
            self.headers["apikey"] = key

    def page(self, region, term, offset, since):
        params = {"region": region, "stage": 1, "object_info": term, "limit": PAGE_SIZE,
                  "skip": offset, "published_after": since}
        url = f"https://{self.host}/fz44/purchases?{urlencode(params)}"
        request = Request(url, headers=self.headers)
        for attempt in range(2):
            ready = max(self.retry_at, self.last_request + self.interval)
            if self.retry_at >= self.stop_at:
                raise SourceError("HTTP 429: срок Retry-After выходит за пределы этой проверки.")
            remaining = self.stop_at - max(ready, time.monotonic())
            if remaining < 1:
                raise SourceError("Истекло время сетевой проверки.")
            time.sleep(max(0, ready - time.monotonic()))
            self.last_request = time.monotonic()
            try:
                with self.opener.open(request, timeout=min(25, remaining)) as response:
                    raw = response.read(5_000_001)
                if len(raw) > 5_000_000:
                    raise SourceError("Слишком большой ответ API.")
                data = json.loads(raw)
                if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
                    raise SourceError("Источник изменил формат ответа.")
                return data
            except HTTPError as error:
                if error.code == 429:
                    self.retry_at = time.monotonic() + retry_seconds(error.headers.get("Retry-After"))
                    raise RateLimited("HTTP 429") from None
                if attempt == 0 and error.code in (502, 503, 504):
                    time.sleep(3)
                    continue
                raise SourceError(f"HTTP {error.code}") from None
            except (URLError, OSError, TimeoutError):
                if attempt == 0:
                    time.sleep(3)
                    continue
                raise SourceError("Нет ответа от источника.") from None
            except (ValueError, UnicodeError):
                raise SourceError("Источник вернул некорректный JSON.") from None


def classify(title):
    title = " ".join(title.casefold().replace("ё", "е").split())
    if EXCLUDE.search(title):
        return
    # Поставка осушителя или его аренда сама по себе не означает заказ на выполнение работ.
    if not WORK.search(title) and (RENTAL.search(title) or (GOODS.search(title) and EQUIPMENT.search(title))):
        return
    place, damage = BUILDING.search(title), DAMAGE.search(title)
    if DRY.search(title) and (place or damage or "строительн" in title):
        return "Сушка / осушение"
    if PUMP.search(title) and (place or damage or re.search(r"\bвод[ыу]\b", title)):
        return "Откачка воды"
    if damage and place and re.search(r"ликвидац|устранен|восстанов|аварийн", title):
        return "Последствия залива — проверить состав работ"


def deadline_status(value, now):
    if not isinstance(value, str):
        return "не указан", True
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return "не распознан", True
    if parsed.tzinfo:
        local = parsed.astimezone(MOSCOW)
        return local.strftime("%d.%m.%Y %H:%M МСК"), local > now
    # The JSON can omit the time zone. Do not invent the exact hour on closing day.
    if parsed.date() == now.date():
        return "сегодня, время уточнить в ЕИС", True
    return parsed.strftime("%d.%m.%Y"), parsed.date() > now.date()


def scan(client, now):
    since = (now - timedelta(days=30)).isoformat(timespec="seconds")
    seen, candidates, issues = set(), {}, []
    complete = recovered = deferred = 0
    # Сохраняем страницу, получившую 429; возвращаемся к ней один раз в конце очереди.
    queue = deque((region, term, 0, False) for region in REGIONS for term in TERMS)
    while queue:
        region, term, first_page, retry = queue.popleft()
        label = REGIONS[region]
        try:
            for index in range(first_page, PAGES):
                rows = client.page(region, term, index * PAGE_SIZE, since)
                for row in rows:
                    number, title = row.get("purchase_number"), row.get("object_info")
                    if (not isinstance(number, str) or not re.fullmatch("[0-9]{19}", number)
                            or not isinstance(title, str) or not title.strip()
                            or "stage" not in row or "region" not in row):
                        raise SourceError("В выдаче пропущены обязательные поля.")
                    if row["stage"] != 1 or row["region"] != region:
                        raise SourceError("API вернул данные вне переданных фильтров.")
                    seen.add(number)
                    kind = classify(title)
                    deadline, pending = deadline_status(row.get("collecting_finished_at"), now)
                    if kind and pending:
                        candidates[number] = (label, kind, deadline)
                if len(rows) < PAGE_SIZE:
                    complete += 1
                    recovered += int(retry)
                    break
            else:
                raise SourceError(f"Достигнут лимит {PAGES * PAGE_SIZE} извещений.")
        except RateLimited as error:
            if retry:
                issues.append(f"{label}, «{term}» — {error} после повторной попытки.")
            else:
                deferred += 1
                queue.append((region, term, index, True))
        except SourceError as error:
            issues.append(f"{label}, «{term}» — {error}")
    lines = [
        f"Проверка закупок 44-ФЗ · {now:%d.%m.%Y %H:%M} МСК",
        f"Поиск по названию закупки за 30 дней. Завершено поисков {complete} из {len(REGIONS) * len(TERMS)}.",
        f"Восстановлено после HTTP 429: {recovered} из {deferred} отложенных поисков.",
        f"Уникальных извещений просмотрено: {len(seen)}. Возможных заказов: {len(candidates)}.",
        "Регион относится к заказчику. Адрес объекта, срок и полный объём работ уточняйте в ЕИС.",
    ]
    for number, (label, kind, deadline) in sorted(candidates.items()):
        lines.extend(["", f"{kind} · {label} · срок по данным API: {deadline}",
                      f"https://zakupki.gov.ru/epz/order/notice/view/common-info.html?regNumber={number}"])
    if issues:
        lines.extend(["", "Часть источника не проверена:"] + ["- " + issue for issue in issues])
    return "\n".join(lines), bool(issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="разовая проверка на тестовом сервере без ключа")
    args = parser.parse_args()
    try:
        client = Client(args.demo)
    except SourceError as error:
        print(error, file=sys.stderr)
        return 2
    report, incomplete = scan(client, datetime.now(MOSCOW))
    print(report)
    return int(incomplete)


if __name__ == "__main__":
    sys.exit(main())
