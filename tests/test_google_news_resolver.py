import json
import unittest
from unittest.mock import Mock, patch

from news_worker import resolve_discovery_source_url


class GoogleNewsResolverTests(unittest.TestCase):
    def test_resolves_signed_google_news_article_to_allowlisted_publisher(self):
        page = Mock(ok=True, status_code=200)
        page.text = '<div data-n-a-id="opaque-id" data-n-a-ts="123456" data-n-a-sg="signature"></div>'
        rpc = Mock(ok=True, status_code=200)
        rpc.text = ")]}'\\n\\n" + json.dumps([
            ["wrb.fr", "Fbv4je", json.dumps(["garturlres", "https://www.reuters.com/world/example-story"]), None, None, None]
        ])
        with patch("news_worker.requests.get", return_value=page) as get, patch(
            "news_worker.requests.post", return_value=rpc
        ) as post:
            result = resolve_discovery_source_url(
                "https://news.google.com/rss/articles/CBMiExampleToken?oc=5"
            )
        self.assertEqual(result, "https://www.reuters.com/world/example-story")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(post.call_count, 1)
        self.assertIn("Fbv4je", post.call_args.kwargs["url"] if "url" in post.call_args.kwargs else post.call_args.args[0])

    def test_rejects_resolved_unapproved_domain(self):
        page = Mock(ok=True, status_code=200)
        page.text = '<div data-n-a-id="opaque-id" data-n-a-ts="123456" data-n-a-sg="signature"></div>'
        rpc = Mock(ok=True, status_code=200)
        rpc.text = ")]}'\\n\\n" + json.dumps([
            ["wrb.fr", "Fbv4je", json.dumps(["garturlres", "https://unknown.example/story"]), None, None, None]
        ])
        with patch("news_worker.requests.get", return_value=page), patch(
            "news_worker.requests.post", return_value=rpc
        ):
            self.assertEqual(
                resolve_discovery_source_url("https://news.google.com/rss/articles/CBMiExampleToken"),
                "",
            )

    def test_rejects_google_page_without_signed_parameters(self):
        page = Mock(ok=True, status_code=200)
        page.text = "<html><body>Google News</body></html>"
        with patch("news_worker.requests.get", return_value=page), patch(
            "news_worker.requests.post"
        ) as post:
            self.assertEqual(
                resolve_discovery_source_url("https://news.google.com/rss/articles/CBMiExampleToken"),
                "",
            )
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
