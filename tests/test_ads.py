import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from tools import check_ads as ads


CAMPAIGN = "utm_source=yandex&utm_medium=cpc&utm_campaign={campaign_id}&utm_content={ad_id}&utm_term={keyword}&callibri=demo"


def row(service="сушка", url="https://sushka-moskva.ru/", campaign=CAMPAIGN, group="", ad=""):
    return dict(zip(ads.FIELDS, (service, url, campaign, group, ad)))


class AdsTests(unittest.TestCase):
    def test_campaign_only(self):
        self.assertEqual(ads.audit_row(row()), ([], []))

    def test_ad_shadows_group_and_campaign(self):
        problems, notes = ads.audit_row(row(group="utm_source=other", ad="callibri=demo"))
        self.assertEqual(len(problems), 5)
        self.assertTrue(all("потерян" in m for m in problems))
        self.assertFalse(notes)

    def test_group_wins_and_inline_adds_missing_keys(self):
        problems, notes = ads.audit_row(row(url="https://sushka-moskva.ru/?" + CAMPAIGN,
                                             group="utm_source=group"))
        self.assertFalse(problems)
        self.assertEqual(len(notes), 1)
        self.assertIn("utm_source", notes[0])

    def test_fully_populated_block_replaces_inline_blank(self):
        self.assertFalse(ads.audit_row(row(url="https://sushka-moskva.ru/?utm_content="))[0])

    def test_empty_duplicate_and_missing_tags(self):
        p, _ = ads.audit_row(row(campaign="utm_source=&utm_source=test"))
        self.assertTrue(any("пустое" in m for m in p))
        self.assertTrue(any("несколько" in m for m in p))
        self.assertTrue(any("отсутствует callibri" in m for m in p))

    def test_unknown_is_not_empty_setting(self):
        errors, _ = ads.audit_row(row(group="?"))
        self.assertEqual(errors, ["Данных недостаточно для проверки."])

    def test_wrong_service_path(self):
        problems, _ = ads.audit_row(row("потолок", "https://sushka-moskva.ru/otkachka-vody-msc"))
        self.assertEqual(len(problems), 1)

    def test_duplicate_ad_overrides(self):
        p, n = ads.audit_row(row(group="utm_source=other", ad=CAMPAIGN))
        self.assertFalse(p)
        self.assertEqual(len(n), 1)

    def test_cli_csv_and_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "private.csv")
            template = ";".join(ads.FIELDS) + "\n"
            path.write_text(template + "сушка;https://example.invalid/private-id;?;;\n", encoding="utf-8-sig")
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured):
                exit_code = ads.main([str(path)])
            self.assertEqual(exit_code, 1)
            self.assertNotIn("private", captured.getvalue())

    def test_invalid_syntax(self):
        self.assertTrue(ads.audit_row(row(ad="not-a-parameter"))[0])
        self.assertTrue(ads.audit_row(row(url="https://sushka-moskva.ru:bad"))[0])


if __name__ == "__main__":
    unittest.main()
