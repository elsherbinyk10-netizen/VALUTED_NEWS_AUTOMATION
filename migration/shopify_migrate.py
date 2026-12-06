#!/usr/bin/env python3
"""Portable Shopify content migration with store locks, dry-run restore and read-back verification.

Supported records: blogs, blog articles, online-store pages, and public image references.
This tool deliberately does not migrate customers, orders, payments, products, inventory,
apps, domains, theme publication state, or secrets. Theme files/settings require a separate
reviewed theme migration because app/theme scripts must not be copied blindly.
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, os, re, sys, urllib.error, urllib.request
from pathlib import Path

API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-10")
PROFILES = {
    "news": {"name": "VALUTED NEWS", "public_domain": "valutednews.com", "myshopify_domain": "5xd8ae-md.myshopify.com", "blog_handles": ["news", "hidden-egypt-stories"]},
    "solepick": {"name": "SolePick Recipes", "public_domain": "solepick.site", "myshopify_domain": "0mxbjk-cz.myshopify.com", "blog_handles": ["recipes"]},
    "beauty": {"name": "VALUTED BEAUTY", "public_domain": "valutedbeauty.online", "myshopify_domain": "zdnann-ir.myshopify.com", "blog_handles": ["free-beauty-academy", "beauty-trends"]},
}

class MigrationError(RuntimeError): pass

class Shopify:
    def __init__(self, domain: str, client_id: str, client_secret: str):
        self.domain = domain.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", self.domain):
            raise MigrationError("Store domain must be the exact *.myshopify.com domain.")
        if not client_id or not client_secret:
            raise MigrationError("Missing Shopify Client ID/Client Secret environment variables.")
        self.token = self._token(client_id, client_secret)

    def _request(self, url, data=None, headers=None):
        req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise MigrationError(f"Shopify HTTP {exc.code}: {body[:1200]}") from exc

    def _token(self, client_id, client_secret):
        payload = json.dumps({"client_id": client_id, "client_secret": client_secret, "grant_type": "client_credentials"}).encode()
        data = self._request(f"https://{self.domain}/admin/oauth/access_token", payload, {"Content-Type":"application/json"})
        token = data.get("access_token")
        if not token: raise MigrationError("Shopify did not return an access token; check app credentials and app installation.")
        return token

    def gql(self, query, variables=None):
        payload = json.dumps({"query":query,"variables":variables or {}}).encode()
        data = self._request(f"https://{self.domain}/admin/api/{API_VERSION}/graphql.json", payload,
            {"Content-Type":"application/json","X-Shopify-Access-Token":self.token})
        if data.get("errors"): raise MigrationError("GraphQL errors: " + json.dumps(data["errors"])[:1800])
        return data.get("data") or {}

    def shop(self):
        return self.gql("query { shop { name myshopifyDomain primaryDomain { url host } } }")["shop"]

def pages_all(api, field, query, variables=None):
    rows, cursor = [], None
    while True:
        vars_ = dict(variables or {}, first=100, after=cursor)
        result = api.gql(query, vars_)
        conn = result[field]
        rows.extend(conn["nodes"])
        info = conn["pageInfo"]
        if not info["hasNextPage"]: return rows
        cursor = info["endCursor"]

def export_store(api, profile):
    shop = api.shop()
    if profile.get("myshopify_domain") and shop.get("myshopifyDomain") != profile["myshopify_domain"]:
        raise MigrationError(f"Shopify domain lock failed for {profile['name']}: got {shop.get('myshopifyDomain')}.")
    actual_domain = (shop.get("primaryDomain") or {}).get("host", "").lower()
    if profile.get("myshopify_domain") and shop.get("myshopifyDomain") != profile["myshopify_domain"]:
        raise MigrationError(f"Shopify domain lock failed for {profile['name']}: got {shop.get('myshopifyDomain')}.")
    if actual_domain and actual_domain not in (profile["public_domain"], "www." + profile["public_domain"]):
        raise MigrationError(f"Store lock failed: expected {profile['public_domain']}, got {actual_domain}.")
    blogs = pages_all(api, "blogs", "query($first:Int!,$after:String){blogs(first:$first,after:$after){nodes{id title handle commentPolicy} pageInfo{hasNextPage endCursor}}}")
    allowed = set(profile["blog_handles"])
    selected = [b for b in blogs if b["handle"] in allowed]
    if not selected:
        # News may use a custom handle; fail closed rather than exporting another store's blog.
        raise MigrationError("No profile-approved blog handle found. Review the profile mapping before migration.")
    article_query = """query($first:Int!,$after:String,$filter:String!){articles(first:$first,after:$after,query:$filter){nodes{id title handle body summary tags publishedAt isPublished templateSuffix image{url altText} author{name} blog{handle}} pageInfo{hasNextPage endCursor}}}"""
    articles = []
    for blog in selected:
        articles += pages_all(api, "articles", article_query, {"filter": "blog_id:" + blog["id"].split("/")[-1]})
    page_query = """query($first:Int!,$after:String){pages(first:$first,after:$after){nodes{id title handle body publishedAt isPublished templateSuffix} pageInfo{hasNextPage endCursor}}}"""
    pages = pages_all(api, "pages", page_query)
    return {
        "format":"valuted-shopify-migration-v1", "profile":profile, "source":shop,
        "created_at":dt.datetime.now(dt.timezone.utc).isoformat(),
        "blogs":[{k:b.get(k) for k in ("title","handle","commentPolicy")} for b in selected],
        "articles":[{k:a.get(k) for k in ("title","handle","body","summary","tags","publishedAt","isPublished","templateSuffix","image","author","blog")} for a in articles],
        "pages":[{k:p.get(k) for k in ("title","handle","body","publishedAt","isPublished","templateSuffix")} for p in pages],
    }

def existing_handles(api, field, query):
    return {x["handle"] for x in pages_all(api, field, query)}

def restore_archive(api, archive, profile, apply=False):
    if archive.get("format") != "valuted-shopify-migration-v1":
        raise MigrationError("Unsupported or invalid migration archive.")
    if archive.get("profile", {}).get("name") != profile["name"]:
        raise MigrationError("Archive profile mismatch; refusing cross-store restore.")
    target = api.shop()
    src_domain = archive.get("source", {}).get("myshopifyDomain")
    if target.get("myshopifyDomain") == src_domain:
        raise MigrationError("Source and destination are the same Shopify store.")
    blog_query = "query($first:Int!,$after:String){blogs(first:$first,after:$after){nodes{id title handle} pageInfo{hasNextPage endCursor}}}"
    target_blogs = {b["handle"]:b for b in pages_all(api,"blogs",blog_query)}
    plan, blog_ids = [], {}
    for blog in archive["blogs"]:
        if blog["handle"] in target_blogs: blog_ids[blog["handle"]] = target_blogs[blog["handle"]]["id"]
        else: plan.append({"type":"blog","handle":blog["handle"],"action":"create"})
    # Existing pages/articles are skipped by handle. This makes retries idempotent.
    article_query = "query($first:Int!,$after:String){articles(first:$first,after:$after){nodes{handle blog{handle}} pageInfo{hasNextPage endCursor}}}"
    current_articles = {(a["blog"]["handle"],a["handle"]) for a in pages_all(api,"articles",article_query)}
    page_query = "query($first:Int!,$after:String){pages(first:$first,after:$after){nodes{handle} pageInfo{hasNextPage endCursor}}}"
    current_pages = existing_handles(api,"pages",page_query)
    for article in archive["articles"]:
        key=(article.get("blog",{}).get("handle"),article["handle"])
        plan.append({"type":"article","handle":article["handle"],"blog":key[0],"action":"skip-existing" if key in current_articles else "create"})
    for page in archive["pages"]:
        plan.append({"type":"page","handle":page["handle"],"action":"skip-existing" if page["handle"] in current_pages else "create"})
    if not apply:
        return {"dry_run":True,"target":target,"planned":plan,"message":"No destination changes made. Re-run with --apply after reviewing this plan."}
    # Create missing blogs first.
    for blog in archive["blogs"]:
        if blog["handle"] not in target_blogs:
            result=api.gql("mutation($blog:BlogCreateInput!){blogCreate(blog:$blog){blog{id handle} userErrors{field message}}}",
                {"blog":{"title":blog["title"],"handle":blog["handle"],"commentPolicy":blog.get("commentPolicy") }})
            payload=result["blogCreate"]
            if payload["userErrors"]: raise MigrationError("Blog create failed: "+json.dumps(payload["userErrors"]))
            blog_ids[blog["handle"]]=payload["blog"]["id"]
    created=[]
    for article in archive["articles"]:
        handle=article["handle"]; blog_handle=article.get("blog",{}).get("handle")
        if (blog_handle,handle) in current_articles: continue
        image=article.get("image")
        inp={k:article.get(k) for k in ("title","handle","body","summary","tags","isPublished","templateSuffix")}
        inp["publishDate"]=article.get("publishedAt")
        inp["author"]={"name":(article.get("author") or {}).get("name") or "VALUTED NETWORK GROUP"}
        inp["blogId"]=blog_ids[blog_handle]
        if image and image.get("url"): inp["image"]={"url":image["url"],"altText":image.get("altText") or ""}
        result=api.gql("mutation($article:ArticleCreateInput!){articleCreate(article:$article){article{id handle} userErrors{field message}}}",{"article":inp})
        payload=result["articleCreate"]
        if payload["userErrors"]: raise MigrationError("Article create failed for "+handle+": "+json.dumps(payload["userErrors"]))
        created.append({"type":"article","handle":handle,"id":payload["article"]["id"]})
    for page in archive["pages"]:
        if page["handle"] in current_pages: continue
        inp={k:page.get(k) for k in ("title","handle","body","isPublished","templateSuffix")}
        inp["publishDate"]=page.get("publishedAt")
        result=api.gql("mutation($page:PageCreateInput!){pageCreate(page:$page){page{id handle} userErrors{field message}}}",{"page":inp})
        payload=result["pageCreate"]
        if payload["userErrors"]: raise MigrationError("Page create failed for "+page["handle"]+": "+json.dumps(payload["userErrors"]))
        created.append({"type":"page","handle":page["handle"],"id":payload["page"]["id"]})
    return {"dry_run":False,"created":created,"skipped_existing":len(plan)-len(created)}

def verify_destination(api, archive, profile):
    if archive.get("format") != "valuted-shopify-migration-v1" or archive.get("profile", {}).get("name") != profile["name"]:
        raise MigrationError("Archive profile mismatch; refusing cross-store verification.")
    target = api.shop()
    if target.get("myshopifyDomain") == archive.get("source", {}).get("myshopifyDomain"):
        raise MigrationError("Source and destination are the same Shopify store.")
    blog_query = "query($first:Int!,$after:String){blogs(first:$first,after:$after){nodes{id handle} pageInfo{hasNextPage endCursor}}}"
    blogs = pages_all(api, "blogs", blog_query)
    blog_handles = {b["handle"] for b in blogs}
    article_query = "query($first:Int!,$after:String){articles(first:$first,after:$after){nodes{handle blog{handle}} pageInfo{hasNextPage endCursor}}}"
    articles = {(a["blog"]["handle"], a["handle"]) for a in pages_all(api, "articles", article_query)}
    page_query = "query($first:Int!,$after:String){pages(first:$first,after:$after){nodes{handle} pageInfo{hasNextPage endCursor}}}"
    page_handles = existing_handles(api, "pages", page_query)
    expected_blogs = {b["handle"] for b in archive["blogs"]}
    expected_articles = {(a.get("blog", {}).get("handle"), a["handle"]) for a in archive["articles"]}
    expected_pages = {p["handle"] for p in archive["pages"]}
    missing = {
        "blogs": sorted(expected_blogs - blog_handles),
        "articles": sorted([f"{blog}/{handle}" for blog, handle in expected_articles - articles]),
        "pages": sorted(expected_pages - page_handles),
    }
    ok = not any(missing.values())
    return {"status": "verified" if ok else "incomplete", "target": target.get("myshopifyDomain"),
            "expected": {"blogs": len(expected_blogs), "articles": len(expected_articles), "pages": len(expected_pages)},
            "missing": missing}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("operation",choices=["backup","restore","verify"])
    p.add_argument("--profile",choices=PROFILES,required=True)
    p.add_argument("--archive",default="migration-backup.json")
    p.add_argument("--apply",action="store_true",help="Required to create records on destination; restore is dry-run otherwise.")
    args=p.parse_args(); profile=PROFILES[args.profile]
    if args.operation=="backup":
        domain=os.getenv("SHOPIFY_STORE_DOMAIN") or profile.get("myshopify_domain")
        api=Shopify(domain,os.getenv("SHOPIFY_CLIENT_ID") or os.getenv("SHOPIFY_API_KEY"),os.getenv("SHOPIFY_CLIENT_SECRET") or os.getenv("SHOPIFY_API_SECRET"))
        archive=export_store(api,profile); Path(args.archive).write_text(json.dumps(archive,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps({"status":"backup-created","file":args.archive,"blogs":len(archive["blogs"]),"articles":len(archive["articles"]),"pages":len(archive["pages"]),"source":archive["source"].get("myshopifyDomain")},ensure_ascii=False))
    elif args.operation=="restore":
        archive=json.loads(Path(args.archive).read_text(encoding="utf-8"))
        api=Shopify(os.getenv("DEST_SHOPIFY_STORE_DOMAIN"),os.getenv("DEST_SHOPIFY_CLIENT_ID"),os.getenv("DEST_SHOPIFY_CLIENT_SECRET"))
        print(json.dumps(restore_archive(api,archive,profile,args.apply),ensure_ascii=False,indent=2))
    else:
        archive=json.loads(Path(args.archive).read_text(encoding="utf-8"))
        api=Shopify(os.getenv("DEST_SHOPIFY_STORE_DOMAIN"),os.getenv("DEST_SHOPIFY_CLIENT_ID"),os.getenv("DEST_SHOPIFY_CLIENT_SECRET"))
        report=verify_destination(api,archive,profile)
        report["archive_sha256"]=hashlib.sha256(Path(args.archive).read_bytes()).hexdigest()
        print(json.dumps(report,ensure_ascii=False,indent=2))
        if report["status"] != "verified": sys.exit(2)
if __name__=="__main__":
    try: main()
    except Exception as exc:
        print(f"MIGRATION STOPPED: {exc}",file=sys.stderr); sys.exit(1)
