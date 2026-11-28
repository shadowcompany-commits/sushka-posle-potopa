"""Найти статьи о стенах и полах, где читателю пригодится ссылка на услугу СУХО."""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

ROOT = "https://sushka-moskva.ru"
SERVICE = {"пол": "/sushka-pola-posle-zatopleniya", "стены": "/sushka-sten"}
ANCHOR = {"пол": "Как проходит сушка пола и стяжки", "стены": "Как проходит сушка стен"}
SLUG = {
    "пол": re.compile(r"(?:^|-)(?:parket[a-z]*|laminat[a-z]*|styazh[a-z]*|perekryti[a-z]*|pol|pola|polom)(?:-|$)"),
    "стены": re.compile(r"(?:^|-)(?:shtukatur[a-z]*|sten(?:a|e|y|u|oi)?)(?:-|$)"),
}
TOPIC = {
    "пол": re.compile(r"паркет|ламинат|стяжк|перекрыти|\bпол(?:а|у|ом|y|ы|ов)?\b", re.I),
    "стены": re.compile(r"штукатур|\bстен(?:[аыеу]|ой|ами|ах|ам)?\b", re.I),
}
WATER = re.compile(r"zatop|zaliv|namok|moknet|mokry|protech|techet|vlazhn|sushk|sohnut|vysohl|voda-pod")
# These published articles are candidates only while their canonical URLs remain in the feed.
REVIEWED = {
    "пол": {"voda-v-perekrytiyah-posle-zaliva"},
    "стены": {"skolko-sohnut-steny-posle-zatopleniya", "steny-vysohli-no-shpaklevka-osypaetsya"},
}
CONTEXT = re.compile(r"суш|осуш|сохн|высых|намок|влаж|протеч|после залива|затоп", re.I)
ARTICLE = re.compile(r"/(?:blog|tpost)/[a-z0-9-]+")
MAP = re.compile(r"/sitemap-(?:feeds|feed-[0-9]+)\.xml")
PER_TOPIC = 6
MAX_FEEDS = 4
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SKIP_TEXT = {"head", "script", "style", "svg", "template", "noscript", "nav", "footer", "header"}
MAX_BODY = 3 * 1024 * 1024


class Unverified(Exception):
    """Данных недостаточно для вывода о наличии или отсутствии ссылки."""


class TopicMismatch(Unverified):
    """URL подошёл, но видимые заголовки и содержание не подтверждают тему."""


def allowed(url):
    part = urlsplit(url)
    return (part.scheme == "https" and part.netloc == "sushka-moskva.ru"
            and not (part.query or part.fragment)
            and not any(term in part.path for term in ("otkach", "otka4"))
            and bool(part.path in ("/robots.txt", "/blog") or MAP.fullmatch(part.path) or ARTICLE.fullmatch(part.path)))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Unverified(f"HTTP {code}, переход не выполнялся")


def get(url, types):
    if not allowed(url):
        raise Unverified("адрес вне области проверки")
    try:
        request = Request(url, headers={"User-Agent": "SUHO-editorial-check/1.0"})
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            if response.status != 200 or response.headers.get_content_type() not in types:
                raise Unverified("неожиданный тип документа или статус")
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise Unverified("превышен лимит чтения")
            return body
    except HTTPError as exc:
        raise Unverified(f"HTTP {exc.code}") from None
    except (OSError, URLError):
        raise Unverified("нет ответа по HTTPS") from None


def discover():
    robots = get(ROOT + "/robots.txt", {"text/plain"}).decode("utf-8-sig")
    declared = [line.split(":", 1)[1].strip() for line in robots.splitlines() if line.lower().startswith("sitemap:")]
    feed = ROOT + "/sitemap-feeds.xml"
    if feed not in declared:
        raise Unverified("robots.txt не указывает sitemap-feeds.xml")
    def xml(url):
        return ElementTree.fromstring(get(url, {"text/xml", "application/xml"}))
    idx = xml(feed)
    if idx.tag.rsplit("}", 1)[-1] != "sitemapindex":
        raise Unverified("индекс потока имеет другой формат")
    maps = sorted({(x.text or "").strip() for x in idx.findall("{*}sitemap/{*}loc")})
    if not maps or len(maps) > MAX_FEEDS:
        raise Unverified("нет дочерних карт или превышен бюджет обхода")
    urls = set()
    for url in maps:
        if not allowed(url) or not MAP.fullmatch(urlsplit(url).path) or url == feed:
            raise Unverified("неподдерживаемый адрес дочерней карты")
        data = xml(url)
        if data.tag.rsplit("}", 1)[-1] != "urlset":
            raise Unverified("неподдерживаемая дочерняя карта")
        for loc in data.findall("{*}url/{*}loc"):
            url = (loc.text or "").strip()
            if allowed(url) and ARTICLE.fullmatch(urlsplit(url).path):
                urls.add(url)
    return urls


def select(urls):
    selected = {}
    unique = sorted(set(urls))
    for theme in SERVICE:
        matches = []
        for url in unique:
            slug = url.rsplit("/", 1)[-1]
            if SLUG[theme].search(slug) and WATER.search(slug):
                # Give first place to explicit flood/water cases over indirect consequences.
                priority = 0 if re.search(r"posle-zatop|posle-zaliv|voda-pod|namokla-stena", slug) else 1
                matches.append(((-1 if slug in REVIEWED[theme] else priority), len(slug), url))
        for _, _, url in sorted(matches)[:PER_TOPIC]:
            selected.setdefault(url, []).append(theme)
    return selected


class ArticlePage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.canonical = []
        self.head_seen = False
        self.links = []
        self.words = []
        self.title = []
        self.sections = []
        self.base = None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        parent = self.stack[-1] if self.stack else ("", False, False, False, None)
        head = parent[3]
        if tag == "head":
            head = not self.head_seen
            self.head_seen = True
        if tag == "body":
            self.head_seen = True
            head = False
        if head and tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical.append(a.get("href", ""))
        if head and tag == "base" and self.base is None:
            self.base = a.get("href")
        article = parent[1] or tag == "article" or "articleBody" in a.get("itemprop", "").split()
        excluded = (parent[2] or tag in SKIP_TEXT or "hidden" in a or a.get("aria-hidden") == "true")
        heading = parent[4]
        if tag in ("h1", "h2") and article and not excluded:
            heading = []
            (self.title if tag == "h1" else self.sections).append(heading)
        if tag == "a" and a.get("href") and not any(n[0] in ("script", "template", "noscript", "svg", "head") for n in self.stack):
            # A callout/CTA inside any of the CMS article blocks counts as an editorial link.
            # This includes embedded <aside>, <nav>, and closing <footer> in the article itself.
            self.links.append((a["href"].strip(), article))
        if tag not in VOID:
            self.stack.append((tag, article, excluded, head, heading))

    def handle_endtag(self, tag):
        if tag not in VOID:
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index][0] == tag:
                    del self.stack[index:]
                    break

    def handle_data(self, data):
        if self.stack and data.strip():
            _, article, excluded, _, heading = self.stack[-1]
            if article and not excluded:
                self.words.append(data.strip())
                if heading is not None:
                    heading.append(data.strip())


def validate(page, url, theme):
    base = urljoin(url, page.base) if page.base else url
    if {urljoin(base, value) for value in page.canonical if value} != {url}:
        raise Unverified("canonical отсутствует, неоднозначен или ведёт на другой URL")
    body = " ".join(page.words)
    title = " ".join(word for heading in page.title for word in heading)
    if len(body) < 350 or not title or not page.sections:
        raise Unverified("в HTML не удалось выделить полноценную статью с H1 и разделами")
    if not TOPIC[theme].search(title) or not CONTEXT.search(body):
        raise TopicMismatch("тема услуги не подтверждена заголовком и текстом")
    target = SERVICE[theme]
    links = [(urlsplit(urljoin(base, href)), inside) for href, inside in page.links]
    relevant = [(p.path.rstrip("/"), inside) for p, inside in links
                if p.scheme == "https" and p.netloc == "sushka-moskva.ru"]
    if any(path == target and inside for path, inside in relevant):
        return "есть в статье", ""
    if any(path == target for path, _ in relevant):
        status = "есть только за пределами текста статьи"
    else:
        status = "прямой ссылки в HTML нет"
    narrower = {
        "пол": ("/sushka-parketa-posle-zaliva", "/sushka-uteplitelya-pod-plavayuschey-styazhkoy"),
        "стены": ("/sushka-shtukaturki", "/sushka-kirpichnyh-sten", "/sushka-betonnyh-sten"),
    }
    existing = sorted({path for path, inside in relevant if inside and path in narrower[theme]})
    if existing:
        status += "; в тексте есть специализированная услуга " + ", ".join(existing)
    # Prefer a real related subheading; never repeat arbitrary HTML/Markdown from a webpage.
    headings = [" ".join(words) for words in page.sections]
    nearby = next((h for h in headings if CONTEXT.search(h) and TOPIC[theme].search(h)), None)
    nearby = nearby or next((h for h in headings if CONTEXT.search(h)), "")
    nearby = re.sub(r"[^А-Яа-яЁёA-Za-z0-9 ,.?()—–-]", "", nearby)
    return status, " ".join(nearby.split())[:110]


def inspect(item):
    url, themes = item
    try:
        html = get(url, {"text/html"}).decode("utf-8-sig")
        page = ArticlePage()
        page.feed(html)
        page.close()
    except (Unverified, UnicodeError, ValueError) as exc:
        msg = str(exc) if isinstance(exc, Unverified) else "не удалось разобрать HTML"
        return [(url, t, "не проверено", msg) for t in themes]
    result = []
    for theme in themes:
        try:
            status, heading = validate(page, url, theme)
        except TopicMismatch as exc:
            status, heading = "вне темы", str(exc)
        except (Unverified, ValueError) as exc:
            status, heading = "не проверено", str(exc) if isinstance(exc, Unverified) else "не удалось разобрать адрес ссылки"
        result.append((url, theme, status, heading))
    return result


def main():
    print(f"### Ссылки из статей на услуги · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n")
    try:
        urls = discover()
        batch = select(urls)
        if not batch:
            raise Unverified("в доступной карте нет адресов статей с выбранными формулировками")
    except (Unverified, UnicodeError, ElementTree.ParseError, ValueError) as exc:
        print(str(exc) if isinstance(exc, Unverified) else "Не удалось прочитать XML или адреса.")
        print(f"Откройте {ROOT}/blog и проверьте ссылки каталога на статьи о намокшем поле или стенах.")
        return 2
    print(f"Из карты потока допущено к отбору {len(urls)} адресов статей. Для проверки выбрано {len(batch)}. "
          f"До {PER_TOPIC} статей на тему.\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        findings = [row for group in pool.map(inspect, batch.items()) for row in group]
    counts = Counter(row[2] for row in findings)
    for url, theme, state, heading in findings:
        target = SERVICE[theme]
        print(f"- [{urlsplit(url).path}]({url}) → [{target}]({ROOT}{target}) — {state}.")
        if state in ("не проверено", "вне темы"):
            print(f"  Причина — {heading}.")
        elif "есть специализированная услуга" in state:
            print("  Проверьте, помогает ли существующая ссылка решить задачу читателя. Дополнительная общая ссылка может быть лишней.")
        elif state != "есть в статье":
            where = f" Вариант места — раздел «{heading}»." if heading else " Место — после абзаца о сушке этой конструкции."
            print(f'  Для редактора: `<a href="{target}">{ANCHOR[theme]}</a>`.{where}')
    alternate = sum(count for state, count in counts.items() if "есть специализированная услуга" in state)
    missing = len(findings) - counts["есть в статье"] - counts["вне темы"] - counts["не проверено"] - alternate
    print(f"\nПар «статья → услуга» — {len(findings)}. Целевая ссылка в статье — {counts['есть в статье']}. "
          f"Есть более узкая услуга — {alternate}. Предложения редактору — {missing}. "
          f"Вне темы — {counts['вне темы']}. Не удалось проверить — {counts['не проверено']}.")
    print("Проверяется явная ссылка на указанный URL в HTML статьи. Редактор сверяет контекст и другие подходящие услуги перед вставкой.")
    return 2 if counts["не проверено"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
