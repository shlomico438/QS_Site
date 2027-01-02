#!/usr/bin/env python3
"""SEO head URLs always use www.getquickscribe.com, never ECS *.on.aws."""

from __future__ import annotations

import unittest
from unittest.mock import patch


class SeoCanonicalOriginTests(unittest.TestCase):
    def test_rejects_on_aws_host(self):
        import siteapp

        with patch.dict(
            "os.environ",
            {"QS_CANONICAL_ORIGIN": "https://qu-69459015c3b2436ea0e90ed07c69522d.ecs.eu-north-1.on.aws"},
            clear=False,
        ):
            self.assertEqual(siteapp._seo_canonical_origin(), "https://www.getquickscribe.com")

    def test_rejects_alb_hostname(self):
        import siteapp

        with patch.dict(
            "os.environ",
            {"QS_CANONICAL_ORIGIN": "https://ecs-express-gateway-alb-8d56b504-1698335533.eu-north-1.elb.amazonaws.com"},
            clear=False,
        ):
            self.assertEqual(siteapp._seo_canonical_origin(), "https://www.getquickscribe.com")

    def test_keeps_production_domain(self):
        import siteapp

        with patch.dict(
            "os.environ",
            {"QS_CANONICAL_ORIGIN": "https://www.getquickscribe.com"},
            clear=False,
        ):
            self.assertEqual(siteapp._seo_canonical_origin(), "https://www.getquickscribe.com")


class SeoHreflangTests(unittest.TestCase):
    def test_home_and_english_home(self):
        import siteapp

        with patch.object(siteapp, "_seo_canonical_origin", return_value="https://www.getquickscribe.com"):
            home = siteapp._seo_hreflang_urls("/")
            en_home = siteapp._seo_hreflang_urls("/en")
        self.assertEqual(home["he"], "https://www.getquickscribe.com/")
        self.assertEqual(home["en"], "https://www.getquickscribe.com/en")
        self.assertEqual(en_home["he"], "https://www.getquickscribe.com/")
        self.assertEqual(en_home["en"], "https://www.getquickscribe.com/en")

    def test_medical_locale_pair(self):
        import siteapp

        with patch.object(siteapp, "_seo_canonical_origin", return_value="https://www.getquickscribe.com"):
            he = siteapp._seo_hreflang_urls("/medical")
            en = siteapp._seo_hreflang_urls("/en/medical")
        self.assertEqual(he["he"], "https://www.getquickscribe.com/medical")
        self.assertEqual(he["en"], "https://www.getquickscribe.com/en/medical")
        self.assertEqual(en["he"], he["he"])
        self.assertEqual(en["en"], he["en"])

    def test_products_locale_pair(self):
        import siteapp

        with patch.object(siteapp, "_seo_canonical_origin", return_value="https://www.getquickscribe.com"):
            he = siteapp._seo_hreflang_urls("/products")
            en = siteapp._seo_hreflang_urls("/en/products")
        self.assertEqual(he["he"], "https://www.getquickscribe.com/products")
        self.assertEqual(he["en"], "https://www.getquickscribe.com/en/products")
        self.assertEqual(en["he"], he["he"])
        self.assertEqual(en["en"], he["en"])


class ProductsLocaleRoutesTests(unittest.TestCase):
    def test_en_products_is_ok(self):
        import siteapp

        siteapp.app.config["TESTING"] = True
        with siteapp.app.test_client() as client:
            response = client.get("/en/products")
        self.assertEqual(response.status_code, 200)

    def test_en_products_slash_redirects(self):
        import siteapp

        siteapp.app.config["TESTING"] = True
        with siteapp.app.test_client() as client:
            response = client.get("/en/products/")
        self.assertEqual(response.status_code, 301)
        self.assertTrue(str(response.headers.get("Location") or "").endswith("/en/products"))


class MedicalSeoHtmlTests(unittest.TestCase):
    def setUp(self):
        import siteapp

        siteapp.app.config["TESTING"] = True
        self.client = siteapp.app.test_client()

    def test_medical_home_omits_general_marketing(self):
        html = self.client.get("/medical").get_data(as_text=True)
        self.assertIn("תמלול וסיכום ביקורים לרופאים בעברית | QuickScribe Medical", html)
        self.assertIn("מקליטים את הביקור ומקבלים סיכום קליני", html)
        self.assertNotIn("HIPAA", html.split("</head>", 1)[0])
        self.assertNotIn("אקדמיה ותובנות מחקר", html)
        self.assertNotIn("כל פורמט, בכל מכשיר", html)
        self.assertNotIn("סופרת", html)
        self.assertNotIn("₪35", html)
        self.assertIn("HealthApplication", html)
        self.assertIn("Dictate only", html)
        main = html.split("<main", 1)[1].split("</main>", 1)[0]
        self.assertLess(main.find("<h1"), main.find("<h2"))
        self.assertLess(main.find("<h1"), main.find("<h3"))
        self.assertEqual(main.count("<h1"), 1)
        desc = html.split('name="description" content="', 1)[1].split('"', 1)[0]
        self.assertLessEqual(len(desc), 155)

    def test_english_medical_home_translation(self):
        html = self.client.get("/en/medical").get_data(as_text=True)
        self.assertIn("Visit transcription and clinical summaries for doctors in Hebrew | QuickScribe Medical", html)
        self.assertIn("A clinical summary in your style, and in your template", html)
        self.assertNotIn("אקדמיה ותובנות מחקר", html)

    def test_general_home_keeps_marketing(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("אקדמיה ותובנות מחקר", html)
        self.assertIn("כל פורמט, בכל מכשיר", html)

    def test_medical_hreflang_pair(self):
        html = self.client.get("/medical").get_data(as_text=True)
        self.assertIn('hreflang="he" href="https://www.getquickscribe.com/medical"', html)
        self.assertIn('hreflang="en" href="https://www.getquickscribe.com/en/medical"', html)
        self.assertIn('rel="canonical" href="https://www.getquickscribe.com/medical"', html)

    def test_medical_trailing_slash_redirects(self):
        response = self.client.get("/medical/")
        self.assertEqual(response.status_code, 301)
        location = str(response.headers.get("Location") or "")
        self.assertTrue(location.endswith("/medical"), location)
        self.assertFalse(location.endswith("/medical/"), location)

    def test_medical_trailing_slash_keeps_query(self):
        response = self.client.get("/medical/?ref=gsc")
        self.assertEqual(response.status_code, 301)
        location = str(response.headers.get("Location") or "")
        self.assertTrue(location.endswith("/medical?ref=gsc"), location)

    def test_english_medical_trailing_slash_redirects(self):
        response = self.client.get("/en/medical/")
        self.assertEqual(response.status_code, 301)
        location = str(response.headers.get("Location") or "")
        self.assertTrue(location.endswith("/en/medical"), location)
        self.assertFalse(location.endswith("/en/medical/"), location)

    def test_sitemap_medical_listed(self):
        import siteapp

        with siteapp.app.test_client() as client:
            index = client.get("/sitemap.xml").get_data(as_text=True)
            medical = client.get("/sitemap-medical.xml").get_data(as_text=True)
            robots = client.get("/robots.txt").get_data(as_text=True)
        pages = client.get("/sitemap-pages.xml").get_data(as_text=True)
        self.assertIn("<sitemapindex", index)
        self.assertEqual(index.count("<sitemap>"), 2)
        self.assertIn("<urlset", pages)
        self.assertNotIn("<sitemapindex", pages)
        self.assertIn("<urlset", medical)
        self.assertNotIn("/medical", pages)
        self.assertIn("https://www.getquickscribe.com/medical/blog", medical)
        self.assertIn("<lastmod>2026-08-24</lastmod>", medical)
        self.assertNotIn("?", medical.split("<loc>", 1)[1])
        self.assertEqual(robots.count("Sitemap:"), 1)
        self.assertIn("Sitemap: https://www.getquickscribe.com/sitemap.xml", robots)
        self.assertNotIn("sitemap-medical.xml", robots)

    def test_hebrew_only_medical_pages_are_not_english_urls(self):
        for path, hebrew in (
            ("/en/medical/accuracy", "/medical/accuracy"),
            ("/en/medical/accuracy/", "/medical/accuracy"),
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 301, path)
            location = str(response.headers.get("Location") or "")
            self.assertTrue(location.endswith(hebrew), location)
        accuracy = self.client.get("/medical/accuracy").get_data(as_text=True)
        self.assertIn('rel="canonical" href="https://www.getquickscribe.com/medical/accuracy"', accuracy)
        self.assertIn('hreflang="he" href="https://www.getquickscribe.com/medical/accuracy"', accuracy)
        self.assertNotIn("/en/medical/accuracy", accuracy)
        # Resources pillar lives only at /resources (no medical duplicate).
        for path in ("/medical/resources", "/medical/resources/", "/en/medical/resources", "/en/medical/resources/"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 301, path)
            location = str(response.headers.get("Location") or "")
            self.assertTrue(location.endswith("/resources"), location)
        resources = self.client.get("/resources").get_data(as_text=True)
        self.assertIn('rel="canonical" href="https://www.getquickscribe.com/resources"', resources)
        self.assertNotIn('hreflang="en"', resources)
        self.assertNotIn("/en/medical/resources", resources)
        self.assertNotIn("/medical/resources", resources)

    def test_medical_offer_prices_say_billed_yearly(self):
        import json
        import re

        html = self.client.get("/medical").get_data(as_text=True)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        offers = []
        for block in blocks:
            data = json.loads(block)
            if data.get("@type") == "SoftwareApplication":
                offers = data["offers"]
        by_name = {offer["name"]: offer for offer in offers}
        self.assertIn("בתשלום שנתי", by_name["Dictate only"]["description"])
        self.assertIn("₪99", by_name["Dictate only"]["description"])
        self.assertEqual(by_name["Dictate only"]["price"], "90")
        self.assertIn("בתשלום שנתי", by_name["Professional"]["description"])
        self.assertIn("₪139", by_name["Professional"]["description"])
        self.assertEqual(by_name["Professional"]["price"], "125")
        self.assertIn("דברו איתנו", by_name["Clinic"]["description"])
        self.assertEqual(by_name["Clinic"]["price"], "0")


class EnglishHomeSlashTests(unittest.TestCase):
    def test_en_trailing_slash_redirects_to_en(self):
        import siteapp

        siteapp.app.config["TESTING"] = True
        with siteapp.app.test_client() as client:
            response = client.get("/en/")
        self.assertEqual(response.status_code, 301)
        location = str(response.headers.get("Location") or "")
        self.assertTrue(location.endswith("/en"), location)
        self.assertFalse(location.endswith("/en/"), location)

    def test_en_double_slash_redirects_to_en(self):
        import siteapp

        siteapp.app.config["TESTING"] = True
        with siteapp.app.test_client() as client:
            response = client.get("/en//")
        self.assertEqual(response.status_code, 301)
        location = str(response.headers.get("Location") or "")
        self.assertTrue(location.endswith("/en"), location)
        self.assertFalse(location.endswith("/en/"), location)


if __name__ == "__main__":
    unittest.main()
