"""Проверка опубликованных посадочных СУХО. Только HTTP GET, без выполнения JavaScript."""
import argparse
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

ROOT = "https://sushka-moskva.ru"
CEILING = "/sliv-vody-s-natyazhnogo-potolka"
DAILY = {
    CEILING: ("слив", "вод", "потол"),
    "/sushka-sten": ("суш", "стен"),
    "/sushka-pola-posle-zatopleniya": ("суш", "пол"),
}
PRIMARY = {"/": ("суш", "помещен"), "/otkachka-vody-msc": ("откач", "вод")}
PAGES = {**DAILY, **PRIMARY}
TAGS = {"utm_source": "github_qa", "utm_medium": "technical", "utm_campaign": "landing_check"}
CTA = re.compile(r"рассчит|обратн\w* звон|выз[оы]в|оставить заявку|заказать|обсудить", re.I)
LIMIT = 6 * 1024 * 1024


class Unavailable(Exception):
    """Проверка недоступна или ответ нельзя интерпретировать."""


class Missing(Exception):
    """Публичный сервер подтвердил отсутствие документа."""


def site_url(url):
    part = urlsplit(url)
    return part.scheme == "https" and part.netloc.lower() == "sushka-moskva.ru"


def permitted_url(url, include_primary):
    if not site_url(url):
        return False
    path = urlsplit(url).path.rstrip("/") or "/"
    return include_primary or (path not in PRIMARY and path != "/otkachka-vody")


class SiteRedirect(HTTPRedirectHandler):
    def __init__(self, include_primary=False):
        super().__init__()
        self.include_primary = include_primary

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not permitted_url(newurl, self.include_primary):
            raise Unavailable("редирект за пределы выбранных адресов")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, include_primary=False):
    if not permitted_url(url, include_primary):
        raise Unavailable("адрес вне выбранной проверки")
    request = Request(url, headers={"User-Agent": "SUHO-sitecheck/1.0"})
    for attempt in range(2):
        try:
            with build_opener(SiteRedirect(include_primary)).open(request, timeout=14) as response:
                body = response.read(LIMIT + 1)
                if len(body) > LIMIT:
                    raise Unavailable("ответ превышает лимит чтения")
                if response.status != 200:
                    raise Unavailable(f"неожиданный ответ HTTP {response.status}")
                return response.geturl(), response.headers, body
        except HTTPError as exc:
            if exc.code in (404, 410):
                raise Missing(f"HTTP {exc.code}") from None
            if exc.code not in (502, 503, 504) or attempt:
                raise Unavailable(f"HTTP {exc.code}") from None
        except (URLError, OSError):
            if attempt:
                raise Unavailable("нет ответа по HTTPS") from None
        time.sleep(1)


class Landing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.texts = {"h1": [], "title": []}
        self.in_head = False
        self.head_seen = False
        self.svg_depth = 0
        self.links = set()
        self.capture = None
        self.anchor = None
        self.ctas = []
        self.phones = 0
        self.ids = set()
        self.hooks = set()
        self.canonicals = []
        self.robots = []
        self.description = ""
        self.in_contact_form = False
        self.contact_form = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "svg":
            self.svg_depth += 1
        if self.svg_depth:
            return
        if tag == "head" and not self.head_seen:
            self.in_head = self.head_seen = True
        if tag == "body":
            self.in_head = False
            self.head_seen = True
        if tag == "h1" or (tag == "title" and self.in_head):
            self.capture = (tag, [])
        if tag == "a":
            href = a.get("href", "").strip()
            if href:
                self.links.add(href)
            self.anchor = (href, [a.get("aria-label", ""), a.get("title", "")])
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        if a.get("data-tooltip-hook"):
            self.hooks.add(a["data-tooltip-hook"])
        if self.in_head and tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonicals.append(a.get("href", "").strip())
        if self.in_head and tag == "meta":
            name = a.get("name", "").lower()
            if name in ("robots", "googlebot", "yandex", "yandexbot"):
                self.robots.append(a.get("content", ""))
            if name == "description":
                self.description = a.get("content", "").strip()
        if tag == "form":
            self.in_contact_form = "t972__" not in a.get("class", "") and "cookie" not in a.get("class", "").lower()
        if tag == "input" and self.in_contact_form:
            if a.get("type", "").lower() in ("tel", "email") or a.get("autocomplete", "") in ("email", "tel"):
                self.contact_form = True

    def handle_data(self, data):
        if self.svg_depth:
            return
        if self.capture:
            self.capture[1].append(data)
        if self.anchor:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if self.svg_depth:
            if tag == "svg":
                self.svg_depth -= 1
            return
        if tag == "head":
            self.in_head = False
        if self.capture and tag == self.capture[0]:
            self.texts[tag].append(" ".join(" ".join(self.capture[1]).split()))
            self.capture = None
        if tag == "form":
            self.in_contact_form = False
        if tag == "a" and self.anchor:
            href, words = self.anchor
            if href.lower().startswith("tel:"):
                if re.fullmatch(r"\+?[0-9 ()\-]+", href[4:]) and len(re.sub(r"\D", "", href[4:])) >= 6:
                    self.phones += 1
            elif href and CTA.search(" ".join(words)):
                self.ctas.append(href)
            self.anchor = None


def has_noindex(value):
    return bool(re.search(r"(?:^|[,;\s])(?:noindex|none)(?=$|[,;\s])", value.lower()))


def restricted_header(values):
    for value in values:
        scoped = True
        for directive in value.split(","):
            agent = re.match(r"^\s*([\w*-]+):\s*(.*)", directive)
            if agent and agent[1].lower() not in ("max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"):
                scoped = agent[1].lower() in ("googlebot", "yandex", "yandexbot", "*")
                directive = agent[2]
            if scoped and has_noindex(directive):
                return True
    return False


def is_target(url, path):
    parts = urlsplit(url)
    return site_url(url) and (parts.path or "/") == path and not parts.fragment


def page_checks(path, doc, final_url, robot_headers):
    flags = []
    if not is_target(final_url, path) or urlsplit(final_url).query:
        flags.append(("ошибка", "чистый URL ведёт на другой адрес"))
    if not doc.texts["title"] or not any(doc.texts["title"]):
        flags.append(("ошибка", "нет title"))
    if not any(all(s in heading.casefold() for s in PAGES[path]) for heading in doc.texts["h1"]):
        flags.append(("ошибка", "в HTML нет H1 с темой услуги"))
    if not doc.description:
        flags.append(("замечание", "не указано meta description"))
    if not doc.canonicals:
        flags.append(("замечание", "canonical отсутствует"))
    else:
        for href in doc.canonicals:
            target = urljoin(final_url, href)
            if not href or not is_target(target, path) or urlsplit(target).query:
                flags.append(("ошибка", "canonical отличается от целевого адреса"))
                break
    if any(has_noindex(value) for value in doc.robots) or restricted_header(robot_headers):
        flags.append(("ошибка", "noindex для общего или поискового робота"))
    navigation_target = {"/": "/otkachka-vody-msc", "/otkachka-vody-msc": "/blog"}.get(path)
    if navigation_target:
        targets = (urljoin(final_url, href) for href in doc.links)
        if not any(site_url(url) and urlsplit(url).path.rstrip("/") == navigation_target for url in targets):
            flags.append(("замечание", f"нет прямой HTML-ссылки на `{navigation_target}`"))
    if not doc.phones:
        flags.append(("замечание", "в HTML нет ссылки с телефонным номером"))
    if not doc.ctas and not doc.contact_form:
        flags.append(("замечание", "в HTML нет распознанной кнопки заявки или контактной формы"))
    return flags


def query_survives(url):
    params = parse_qs(urlsplit(url).query, keep_blank_values=True)
    return all(params.get(name) == [value] for name, value in TAGS.items())


def anchor_checks(path, doc, pages):
    missing = set()
    external_cta = set()
    for href in doc.ctas:
        target = urljoin(ROOT + path, href)
        part = urlsplit(target)
        other = pages.get(part.path or "/")
        if not site_url(target) or not part.fragment:
            continue
        fragment = part.fragment
        if other is None:
            if (part.path or "/") in PRIMARY and re.fullmatch(r"form[0-9]{1,20}", fragment):
                external_cta.add((part.path or "/", fragment))
            continue
        if fragment in other.ids or "#" + fragment in other.hooks:
            continue
        if fragment.startswith(("popup:", "form", "rec")):
            # Tilda or custom JS can create anchors after load.
            missing.add((part.path or "/", fragment))
    flags = []
    for target_path, fragment in sorted(external_cta):
        flags.append(("замечание", f"кнопка ведёт на `{target_path}#{fragment}` другой страницы. Цель не проверялась"))
    for target_path, fragment in sorted(missing):
        anchor = f"{target_path}#{fragment}" if re.fullmatch(r"(?:form|rec)[0-9]{1,20}|popup:[a-zA-Z0-9_-]{1,60}", fragment) else target_path
        flags.append(("замечание", f"у кнопки цель `{anchor}` отсутствует в HTML. Проверить в браузере"))
    return flags


def sitemap_url(url):
    p = urlsplit(url)
    return site_url(url) and bool(re.fullmatch(r"/sitemap(?:-[a-zA-Z0-9_-]+)?\.xml", p.path)) and not (p.query or p.fragment)


def sitemaps():
    _, _, body = fetch(ROOT + "/robots.txt")
    roots = [line.split(":", 1)[1].strip() for line in body.decode("utf-8-sig").splitlines()
             if line.lower().startswith("sitemap:")]
    if not roots or not all(sitemap_url(url) for url in roots):
        raise Unavailable("в robots.txt нет поддерживаемого списка карт сайта")
    pending = list(dict.fromkeys(roots))
    visited, urls = set(), set()
    while pending:
        url = pending.pop()
        if url in visited:
            continue
        if len(visited) >= 16:
            raise Unavailable("достигнут лимит обхода карт сайта")
        visited.add(url)
        _, _, body = fetch(url)
        root = ElementTree.fromstring(body)
        kind = root.tag.rsplit("}", 1)[-1]
        if kind not in ("urlset", "sitemapindex"):
            raise Unavailable("неизвестный формат карты сайта")
        node = "url" if kind == "urlset" else "sitemap"
        locations = [(n.text or "").strip() for n in root.findall(f"{{*}}{node}/{{*}}loc")]
        if kind == "urlset":
            urls.update(locations)
        else:
            if not all(sitemap_url(link) for link in locations):
                raise Unavailable("дочерняя карта за пределами проверяемого набора адресов")
            pending.extend(locations)
    return visited, urls


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-primary", action="store_true",
                        help="вручную добавить главную и основную страницу откачки к проверке чтением HTML")
    args = parser.parse_args(argv)
    selected = PAGES if args.include_primary else DAILY
    pages = {}
    flags = []
    print(f"### Проверка посадочных СУХО · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n")
    for path in selected:
        address = ROOT + path
        stats = []
        try:
            final, headers, body = fetch(address, include_primary=args.include_primary)
            if headers.get_content_type() != "text/html":
                raise Unavailable("ответ без типа text/html")
            doc = Landing()
            doc.feed(body.decode(headers.get_content_charset() or "utf-8", errors="replace"))
            doc.close()
            pages[path] = doc
            flags.extend((path, *item) for item in page_checks(path, doc, final, headers.get_all("X-Robots-Tag", [])))
            stats.extend(("HTTP 200", f"H1 {len(doc.texts['h1'])}", f"телефонных ссылок {doc.phones}", f"кнопок заявки {len(doc.ctas)}"))
            if path == CEILING:
                tagged, _, _ = fetch(address + "?" + urlencode(TAGS))
                if is_target(tagged, path) and query_survives(tagged):
                    stats.append("UTM сохранены")
                else:
                    flags.append((path, "ошибка", "метки или адрес потеряны при загрузке размеченной страницы"))
        except Missing as exc:
            flags.append((path, "ошибка", str(exc)))
        except (Unavailable, LookupError) as exc:
            flags.append((path, "не проверено", str(exc) if isinstance(exc, Unavailable) else "неизвестная кодировка"))
        print(f"- `{path}` — " + (", ".join(stats) or "нет данных"))
    for path, doc in pages.items():
        flags.extend((path, *item) for item in anchor_checks(path, doc, pages))
    try:
        maps, urls = sitemaps()
        print(f"- Карты из robots.txt — файлов {len(maps)}, уникальных URL {len(urls)}.")
        for path in selected:
            if not any(is_target(url, path) and not urlsplit(url).query for url in urls):
                flags.append((path, "замечание", "канонического адреса нет в просмотренных картах"))
    except Missing as exc:
        flags.append(("robots.txt / sitemap", "ошибка", str(exc)))
    except (Unavailable, ElementTree.ParseError, UnicodeError) as exc:
        flags.append(("robots.txt / sitemap", "не проверено", str(exc) if isinstance(exc, Unavailable) else "ответ не распознан"))
    print()
    for path, level, reason in flags:
        print(f"- **{level}** · `{path}` — {reason}.")
    if not flags:
        print("Проверки исходного HTML и HTTP прошли.")
    print("\nJavaScript, учёт посещения в Метрике, звонок и доставка заявки в CRM в этот контроль не входят.")
    if any(level == "ошибка" for _, level, _ in flags):
        return 1
    return 2 if any(level == "не проверено" for _, level, _ in flags) else 0


if __name__ == "__main__":
    sys.exit(main())
