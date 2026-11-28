import sys
from contextlib import redirect_stdout
from email.message import Message
from io import StringIO
import unittest
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch

# In a repository the command is python3 -m unittest discover -s tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sitecheck as sc


def page(html):
    result = sc.Landing()
    result.feed(html)
    result.close()
    return result


class SiteCheckTests(unittest.TestCase):
    def test_adaptive_h1_and_canonical_root(self):
        doc = page('<head><title>СУХО</title><link rel="canonical" href="https://sushka-moskva.ru"></head>'
                   '<h1>Сушка <span>помещений</span></h1><h1>Мобильный блок</h1>')
        result = sc.page_checks("/", doc, sc.ROOT + "/", [])
        self.assertFalse(any(kind == "ошибка" for kind, _ in result))

    def test_wrong_canonical_and_noindex(self):
        doc = page('<head><title>СУХО</title><meta name="robots" content="nofollow, NOINDEX">'
                   '<link rel="canonical" href="/otkachka-vody-msc"></head><h1>Сушка помещений</h1>')
        report = sc.page_checks("/", doc, sc.ROOT, [])
        self.assertTrue(any(kind == "ошибка" and "canonical" in reason for kind, reason in report))
        self.assertTrue(any(kind == "ошибка" and "noindex" in reason for kind, reason in report))
        self.assertTrue(sc.restricted_header(["googlebot: nofollow, noindex"]))
        self.assertTrue(sc.restricted_header(["none"]))
        self.assertFalse(sc.restricted_header(["otherbot: noindex", "noarchive"]))

    def test_only_first_document_head_supplies_metadata(self):
        doc = page('<html><head><title>СУХО</title><meta name="description" content="Наша посадочная"></head>'
                   '<body><svg><title>Схема оборудования</title></svg><title>Вложенный виджет</title>'
                   '<link rel="canonical" href="/other"><meta name="description" content="Описание виджета">'
                   '<head><meta name="robots" content="noindex"></head></body></html>')
        self.assertEqual(doc.texts["title"], ["СУХО"])
        self.assertEqual(doc.description, "Наша посадочная")
        self.assertFalse(doc.robots)
        self.assertFalse(doc.canonicals)

    def test_navigation_counts_same_site_links_only(self):
        def navigation(html):
            result = sc.page_checks("/", page(html), sc.ROOT + "/", [])
            return [text for _, text in result if "прямой HTML-ссылки" in text]
        self.assertTrue(navigation('<a href="https://example.org/otkachka-vody-msc">Каталог</a>'))
        self.assertFalse(navigation('<a href="/otkachka-vody-msc?from=home#cost">Откачка</a>'))
        report = sc.page_checks("/otkachka-vody-msc", page('<a href="/blog/">Каталог</a>'),
                                sc.ROOT + "/otkachka-vody-msc", [])
        self.assertFalse(any("прямой HTML-ссылки" in text for _, text in report))

    def test_tag_values_and_hosts(self):
        url = sc.ROOT + "/?" + urlencode(sc.TAGS)
        self.assertTrue(sc.query_survives(url))
        self.assertFalse(sc.query_survives(url.replace("technical", "changed")))
        self.assertFalse(sc.query_survives(url + "&utm_source=ad"))
        for other in ("http://sushka-moskva.ru", "https://sushka-moskva.ru@example.org", "https://sushka-moskva.ru.other.ru"):
            self.assertFalse(sc.site_url(other))
            with self.assertRaises(sc.Unavailable):
                sc.fetch(other)
        with self.assertRaises(sc.Unavailable):
            sc.SiteRedirect().redirect_request(None, None, 301, "", {}, "https://other.ru/")

    def test_daily_scope_blocks_primary_pages_even_after_redirects(self):
        for target in (sc.ROOT, sc.ROOT + "/?from=x", sc.ROOT + "/otkachka-vody-msc/", sc.ROOT + "/otkachka-vody"):
            self.assertFalse(sc.permitted_url(target, False))
            self.assertTrue(sc.permitted_url(target, True))
            with self.assertRaises(sc.Unavailable):
                sc.SiteRedirect().redirect_request(None, None, 301, "", {}, target)

    def test_daily_run_only_tags_ceiling_and_skips_primary(self):
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        urls = []
        def mock_get(url, include_primary=False):
            self.assertTrue(sc.permitted_url(url, include_primary))
            urls.append(url)
            path = sc.urlsplit(url).path
            body = (f'<head><title>СУХО</title><link rel="canonical" href="{sc.ROOT}{path}"></head>'
                    f'<h1>{" ".join(sc.PAGES[path])}</h1>').encode()
            return url, headers, body
        with patch.object(sc, "fetch", side_effect=mock_get), patch.object(sc, "sitemaps", return_value=(set(), set())):
            with redirect_stdout(StringIO()):
                self.assertEqual(sc.main([]), 0)
        self.assertEqual({sc.urlsplit(url).path for url in urls}, set(sc.DAILY))
        self.assertEqual([sc.urlsplit(url).path for url in urls if sc.urlsplit(url).query], [sc.CEILING])

    def test_conversion_routes_and_cookie_form(self):
        home = page('<div data-tooltip-hook="#popup:request"></div><form class="t972__categories"><input type="email"></form>')
        self.assertFalse(home.contact_form)
        src = page('<a href="tel:+74950000000">Вызвать</a><a href="/#form123">Заказать обратный звонок</a>'
                   '<a href="/#popup:request">Рассчитать стоимость</a>')
        self.assertEqual(src.phones, 1)
        self.assertEqual(len(src.ctas), 2)
        outside_scope = sc.anchor_checks(sc.CEILING, src, {})
        self.assertEqual(len(outside_scope), 1)
        self.assertIn("не проверялась", outside_scope[0][1])
        warnings = sc.anchor_checks("/sliv-vody-s-natyazhnogo-potolka", src, {"/": home})
        self.assertEqual(len(warnings), 1)
        self.assertIn("/#form123", warnings[0][1])
        home.ids.add("form123")
        self.assertEqual(sc.anchor_checks("/", src, {"/": home}), [])

    def test_nested_sitemaps(self):
        root = sc.ROOT
        files = {
            root + "/robots.txt": f"Sitemap: {root}/sitemap.xml\nSitemap: {root}/sitemap-feeds.xml",
            root + "/sitemap.xml": f"<urlset><url><loc>{root}/</loc></url></urlset>",
            root + "/sitemap-feeds.xml": f'<sitemapindex xmlns="urn:test"><sitemap><loc>{root}/sitemap-feed-1.xml</loc></sitemap></sitemapindex>',
            root + "/sitemap-feed-1.xml": f"<urlset><url><loc>{root}/news</loc></url></urlset>",
        }
        with patch.object(sc, "fetch", side_effect=lambda url: (url, {}, files[url].encode())):
            maps, urls = sc.sitemaps()
        self.assertEqual(len(maps), 3)
        self.assertEqual(urls, {root + "/", root + "/news"})
        self.assertFalse(sc.sitemap_url("https://elsewhere.invalid/sitemap.xml"))


if __name__ == "__main__":
    unittest.main()
