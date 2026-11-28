import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import content_routes as routes


URL = routes.ROOT + "/blog/voda-pod-laminatom-posle-zaliva"
SERVICE = routes.SERVICE["пол"]
TEXT = "После затопления оцените содержание влаги в материале и состояние покрытия. " * 7


def document(inside="", outside="", canonical=URL, text=TEXT, title="Вода под ламинатом"):
    page = routes.ArticlePage()
    page.feed(f'<head><link rel="canonical" href="{canonical}"></head><body>{outside}'
              f'<article><h1>{title}</h1><h2>Как проходит сушка?</h2><p>{text}</p>{inside}</article></body>')
    page.close()
    return page


class ContentRoutesTests(unittest.TestCase):
    def test_no_network_to_protected_pages_sources_or_redirects(self):
        for path in ("/", "/otkachka-vody", "/otkachka-vody-msc", "/blog/otkachka-iz-podvala",
                     "/sushka-sten", "/blog/path?utm=example", "/blog/../../", "/blog/%2e%2e/"):
            with self.assertRaises(routes.Unverified):
                routes.get(routes.ROOT + path, {"text/html"})
        for url in ("http://sushka-moskva.ru/blog/a", "https://example.org/blog/a", "https://sushka-moskva.ru@other.ru/blog/a"):
            self.assertFalse(routes.allowed(url))
        with self.assertRaises(routes.Unverified):
            routes.NoRedirect().redirect_request(None, None, 302, None, None, routes.ROOT)

    def test_body_and_global_nav_are_distinct(self):
        link = f'<a href="{SERVICE}?from=article#price">Сушка пола</a>'
        self.assertEqual(routes.validate(document(inside=link), URL, "пол")[0], "есть в статье")
        self.assertEqual(routes.validate(document(outside="<nav>" + link + "</nav>"), URL, "пол")[0],
                         "есть только за пределами текста статьи")
        self.assertEqual(routes.validate(document(outside=link), URL, "пол")[0],
                         "есть только за пределами текста статьи")
        other = '<a href="https://other.example/sushka-pola-posle-zatopleniya">Сушка</a>'
        self.assertEqual(routes.validate(document(inside=other), URL, "пол")[0], "прямой ссылки в HTML нет")

    def test_callout_in_second_article_counts_even_if_nav_also_has_link(self):
        link = f'<a href="{SERVICE}">Обследование и сушка пола под ламинатом</a>'
        page = document(outside="<header><nav>" + link + "</nav></header>")
        page.feed(f'<article><div><aside>Как получить помощь {link}</aside></div></article>')
        self.assertEqual(routes.validate(page, URL, "пол")[0], "есть в статье")

    def test_missing_js_content_and_canonical_do_not_become_opportunities(self):
        cases = [document(canonical=routes.ROOT + "/blog/other"), document(canonical=""), document(text=""),
                 document(text="<script>" + TEXT + "</script>"), document(title="Как заказать технику")]
        for candidate in cases:
            with self.assertRaises(routes.Unverified):
                routes.validate(candidate, URL, "пол")
        with patch.object(routes, "get", side_effect=routes.Unverified("HTTP 403")):
            self.assertEqual(routes.inspect((URL, ["пол"]))[0][2:], ("не проверено", "HTTP 403"))

    def test_editorial_mismatch_and_network_error_are_separate(self):
        with patch.object(routes, "get", return_value=b"<html></html>"):
            self.assertEqual(routes.inspect((URL, ["пол"]))[0][2], "не проверено")
        html = f'<head><link rel="canonical" href="{URL}"></head><article><h1>Чужая тема</h1><h2>Главное</h2>{TEXT}</article>'
        with patch.object(routes, "get", return_value=html.encode()):
            self.assertEqual(routes.inspect((URL, ["пол"]))[0][2], "вне темы")
        alternate = '<a href="/sushka-parketa-posle-zaliva">Сушка паркета</a>'
        self.assertIn("есть специализированная услуга", routes.validate(document(inside=alternate), URL, "пол")[0])

    def test_balanced_sample_and_duplicates(self):
        urls = [routes.ROOT + f"/blog/styazhka-posle-zatopleniya-{i}" for i in range(12)]
        urls += [routes.ROOT + f"/blog/steny-posle-zatopleniya-{i}" for i in range(12)]
        out = routes.select(urls + [URL] * 3)
        self.assertEqual(len(out), 2 * routes.PER_TOPIC)
        self.assertEqual(out, routes.select(reversed(urls + [URL])))
        self.assertEqual(sum("стены" in v for v in out.values()), routes.PER_TOPIC)

    def test_prioritised_examples_must_be_in_sitemap(self):
        self.assertFalse(routes.select([]))
        floor = routes.ROOT + "/blog/voda-v-perekrytiyah-posle-zaliva"
        walls = routes.ROOT + "/blog/steny-vysohli-no-shpaklevka-osypaetsya"
        self.assertEqual(routes.select([floor,walls]), {floor: ["пол"], walls: ["стены"]})

    def test_sitemap_discovery_and_unavailable_index(self):
        feed = routes.ROOT + "/sitemap-feeds.xml"
        child = routes.ROOT + "/sitemap-feed-123.xml"
        values = {
            routes.ROOT + "/robots.txt": f"Sitemap: {feed}".encode(),
            feed: f'<sitemapindex xmlns="urn:example"><sitemap><loc>{child}</loc></sitemap></sitemapindex>'.encode(),
            child: f"<urlset><url><loc>{URL}</loc></url><url><loc>{routes.ROOT}/</loc></url></urlset>".encode(),
        }
        with patch.object(routes, "get", side_effect=lambda url, types: values[url]):
            self.assertEqual(routes.discover(), {URL})
        with patch.object(routes, "get", return_value=b"User-agent: *"):
            with self.assertRaises(routes.Unverified):
                routes.discover()


if __name__ == "__main__":
    unittest.main()
