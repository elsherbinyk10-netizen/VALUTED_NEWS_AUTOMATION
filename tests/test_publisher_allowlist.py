import unittest

from news_worker import is_trusted_publisher_url


class TrustedPublisherAllowlistTests(unittest.TestCase):
    def test_accepts_established_egyptian_and_arabic_publishers(self):
        for url in (
            "https://english.ahram.org.eg/News/123.aspx",
            "https://www.egypttoday.com/Article/1/News",
            "https://dailynewsegypt.com/2026/12/06/example/",
            "https://www.madamasr.com/en/2026/12/06/example/",
            "https://arabic.reuters.com/example",
            "https://www.aljazeera.com/news/2026/12/6/example",
            "https://www.alarabiya.net/example",
            "https://www.skynewsarabia.com/example",
        ):
            with self.subTest(url=url):
                self.assertTrue(is_trusted_publisher_url(url))

    def test_accepts_subdomains_of_allowlisted_publishers(self):
        self.assertTrue(is_trusted_publisher_url("https://arabic.reuters.com/world/story"))
        self.assertTrue(is_trusted_publisher_url("https://english.ahram.org.eg/story"))

    def test_rejects_lookalike_or_unlisted_domains(self):
        for url in (
            "https://reuters.com.example.org/story",
            "https://notreuters.com/story",
            "https://unknown-news.example/story",
            "https://news.google.com/rss/articles/example",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_trusted_publisher_url(url))


if __name__ == "__main__":
    unittest.main()
