import unittest
from migration.shopify_migrate import PROFILES, MigrationError, restore_archive, verify_destination

class FakeAPI:
    def __init__(self, domain="destination.myshopify.com"):
        self.domain=domain
    def shop(self):
        return {"myshopifyDomain":self.domain,"primaryDomain":{"host":"example.com"}}
    def gql(self, query, variables=None):
        field = "blogs" if "blogs(" in query else ("articles" if "articles(" in query else "pages")
        return {field:{"nodes":[],"pageInfo":{"hasNextPage":False,"endCursor":None}}}

class MigrationSafetyTests(unittest.TestCase):
    def archive(self):
        return {"format":"valuted-shopify-migration-v1","profile":PROFILES["solepick"],
                "source":{"myshopifyDomain":"source.myshopify.com"},
                "blogs":[{"title":"Recipes","handle":"recipes"}],"articles":[],"pages":[]}
    def test_refuses_same_store(self):
        with self.assertRaises(MigrationError):
            restore_archive(FakeAPI("source.myshopify.com"),self.archive(),PROFILES["solepick"],False)
    def test_dry_run_has_no_write_path(self):
        result=restore_archive(FakeAPI(),self.archive(),PROFILES["solepick"],False)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["planned"][0]["action"],"create")
    def test_refuses_cross_profile_archive(self):
        with self.assertRaises(MigrationError):
            restore_archive(FakeAPI(),self.archive(),PROFILES["news"],False)
    def test_destination_verification_reports_missing_content(self):\n        report=verify_destination(FakeAPI(),self.archive(),PROFILES["solepick"])\n        self.assertEqual(report["status"],"incomplete")\n        self.assertEqual(report["missing"]["blogs"],["recipes"])\n    def test_profiles_are_isolated(self):
        self.assertNotEqual(PROFILES["news"]["public_domain"],PROFILES["solepick"]["public_domain"])
        self.assertNotEqual(PROFILES["beauty"]["public_domain"],PROFILES["solepick"]["public_domain"])

if __name__=="__main__": unittest.main()
