#!/usr/bin/env python3
"""Recursive same-domain mirror crawler for mirror_website repo.
Usage: crawl.py <start_url>[,<start_url>...] <path_prefix>[,<path_prefix>...] <out_site_dir>
Stays on same host+https and under any path_prefix. Rewrites internal links relative.
"""
import sys, os, re, json, hashlib, time, urllib.request, urllib.parse, urllib.error
from html.parser import HTMLParser
from datetime import datetime, timezone

STARTS = sys.argv[1].split(","); PREFIXES = sys.argv[2].split(","); OUT = sys.argv[3]
START = STARTS[0]; PREFIX = PREFIXES[0]
HOST = urllib.parse.urlparse(START).netloc
MAX_PAGES = 500; MAX_BYTES = 100*1024*1024
UA = {"User-Agent": "mirror-website-backup/1.0 (personal backup)"}

def norm(url):
    p = urllib.parse.urlparse(url)
    return urllib.parse.urlunparse((p.scheme, p.netloc, p.path, "", p.query, ""))

def in_scope(url):
    p = urllib.parse.urlparse(url)
    return p.scheme == "https" and p.netloc == HOST and any(p.path.startswith(x) or p.path == x.rstrip("/") for x in PREFIXES)

def local_path(url):
    p = urllib.parse.urlparse(url)
    path = urllib.parse.unquote(p.path)
    if path.endswith("/"):
        path += "index.html"
    elif path in [x.rstrip("/") for x in PREFIXES]:
        path += "/index.html"
    if p.query:
        base, ext = os.path.splitext(path)
        q = re.sub(r"[^A-Za-z0-9]+", "_", p.query)[:60]
        path = f"{base}__q_{q}{ext or '.html'}"
    return path.lstrip("/")

class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.refs = []
    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src", "action") and v:
                self.refs.append(v)

queue = [norm(u) for u in STARTS]; seen = set(queue); manifest = []
external = set(); escaped = set(); failed = []
total = 0
while queue and len(seen) < MAX_PAGES and total < MAX_BYTES:
    url = queue.pop(0)
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read(); ctype = r.headers.get_content_type(); status = r.status
            final = norm(r.geturl())
    except Exception as e:
        failed.append({"url": url, "error": str(e)}); continue
    if any(e["url"] == final for e in manifest):
        continue  # redirect to already-fetched page
    total += len(body)
    lp = local_path(final)
    dest = os.path.join(OUT, lp)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    entry = {"url": final, "file": lp, "status": status, "content_type": ctype,
             "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
             "fetched_at": datetime.now(timezone.utc).isoformat()}
    manifest.append(entry)
    if ctype in ("text/html", "text/css") or lp.endswith((".html", ".css", ".js")):
        text = body.decode("utf-8", "replace")
        refs = []
        if ctype == "text/html" or lp.endswith(".html"):
            parser = Links()
            try: parser.feed(text)
            except Exception: pass
            refs = parser.refs
        refs += re.findall(r'url\(([^)]+)\)', text)
        for ref in refs:
            ref = ref.strip(' "\'')
            if not ref or ref.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                continue
            absu = norm(urllib.parse.urljoin(final, ref))
            p = urllib.parse.urlparse(absu)
            if in_scope(absu):
                if absu not in seen:
                    seen.add(absu); queue.append(absu)
            elif p.netloc == HOST and p.scheme == "https":
                escaped.add(absu)
            else:
                external.add(absu)
        # rewrite in-scope absolute/relative links to relative local paths
        def repl(m):
            attr, q, ref = m.group(1), m.group(2), m.group(3)
            if ref.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                return m.group(0)
            absu = norm(urllib.parse.urljoin(final, ref))
            if not in_scope(absu):
                return m.group(0)
            target = local_path(absu)
            rel = os.path.relpath(target, os.path.dirname(lp) or ".")
            return f"{attr}={q}{rel}{q}"
        text2 = re.sub(r'(href|src)=(["\'])([^"\']+)\2', repl, text)
        body = text2.encode("utf-8")
        entry["bytes_stored"] = len(body)
        entry["sha256_stored"] = hashlib.sha256(body).hexdigest()
    with open(dest, "wb") as f:
        f.write(body)
    time.sleep(0.3)

os.makedirs(OUT, exist_ok=True)
site = {"start_urls": STARTS, "host": HOST, "path_prefixes": PREFIXES,
        "crawled_at": datetime.now(timezone.utc).isoformat(),
        "pages_fetched": len(manifest), "total_bytes_fetched": total,
        "external_links_not_followed": sorted(external),
        "same_host_outside_prefix_not_followed": sorted(escaped),
        "failed": failed, "caps": {"max_pages": MAX_PAGES, "max_bytes": MAX_BYTES},
        "queue_remaining": queue}
# _site.json/_manifest.json at site root (parent of prefix dir handled by caller via OUT layout)
with open(os.path.join(OUT, "_manifest.json"), "w") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=1)
with open(os.path.join(OUT, "_crawl_report.json"), "w") as f:
    json.dump(site, f, ensure_ascii=False, indent=1)
print(json.dumps({k: site[k] for k in ("pages_fetched","total_bytes_fetched")},
                 ensure_ascii=False))
print("external:", len(external), "escaped_prefix:", len(escaped), "failed:", len(failed), "queue_left:", len(queue))
for m in manifest: print(m["status"], m["bytes"], m["url"], "->", m["file"])
for e in sorted(escaped): print("ESCAPED", e)
for e in failed: print("FAILED", e)
