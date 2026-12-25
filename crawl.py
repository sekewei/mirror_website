#!/usr/bin/env python3
"""Recursive same-domain mirror crawler for mirror_website repo.

Manual:  crawl.py <start_url>[,<start_url>...] <path_prefix>[,<path_prefix>...] <out_site_dir>
CI:      crawl.py --all [repo_root]
         Reads sites/*/_site.json (start_urls + path_prefixes), recrawls each
         site into memory, compares stored-content hashes with the existing
         mirror, and writes files ONLY when content actually changed
         (fetched-at timestamps alone never cause a write, so an unchanged
         site leaves git diff empty). Same-domain only; external links are
         kept as-is and never followed. Internal links rewritten relative.
"""
import sys, os, re, json, hashlib, time, urllib.request, urllib.parse
from html.parser import HTMLParser
from datetime import datetime, timezone

MAX_PAGES = 500
MAX_BYTES = 100 * 1024 * 1024
UA = {"User-Agent": "mirror-website-backup/1.0 (personal backup)"}


def decode_text(body, header_charset=None):
    """Decode page bytes using declared charset (header, then <meta> sniff),
    falling back to UTF-8 then Big5/CP950. Stored mirror is always UTF-8,
    so charset declarations are rewritten to utf-8 to match the bytes."""
    candidates = []
    if header_charset:
        candidates.append(header_charset)
    m = re.search(rb'charset\s*=\s*["\']?\s*([A-Za-z0-9._-]+)', body[:4096], re.I)
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "cp950"]
    seen = set()
    for enc in candidates:
        enc = enc.strip().lower()
        if enc in ("big5", "big-5", "cn-big5", "x-x-big5"):
            enc = "cp950"  # superset of Big5 as used in Taiwan
        if not enc or enc in seen:
            continue
        seen.add(enc)
        try:
            text = body.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        text = body.decode("utf-8", "replace")
    # Rewrite charset declarations inside <meta ...> tags and CSS @charset.
    def fix_meta(mm):
        def repl(cm):
            return cm.group(0) if cm.group(2).lower() in ("utf-8", "utf8") \
                else cm.group(1) + "utf-8"
        return re.sub(r'(charset\s*=\s*["\']?\s*)([A-Za-z0-9._-]+)',
                      repl, mm.group(0), flags=re.I)
    text = re.sub(r'<meta\b[^>]*>', fix_meta, text, flags=re.I)
    text = re.sub(r'(@charset\s+["\'])[A-Za-z0-9._-]+(["\'])',
                  r'\g<1>utf-8\g<2>', text, flags=re.I)
    return text


def norm(url):
    p = urllib.parse.urlparse(url)
    return urllib.parse.urlunparse((p.scheme, p.netloc, p.path, "", p.query, ""))


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src", "action") and v:
                self.refs.append(v)


def crawl(starts, prefixes):
    """Return (files, manifest, report). files: {local_path: stored_bytes}."""
    host = urllib.parse.urlparse(starts[0]).netloc

    def in_scope(url):
        p = urllib.parse.urlparse(url)
        return (p.scheme == "https" and p.netloc == host and
                any(p.path.startswith(x) or p.path == x.rstrip("/") for x in prefixes))

    def local_path(url):
        p = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(p.path)
        if path.endswith("/"):
            path += "index.html"
        elif path in [x.rstrip("/") for x in prefixes]:
            path += "/index.html"
        if p.query:
            base, ext = os.path.splitext(path)
            q = re.sub(r"[^A-Za-z0-9]+", "_", p.query)[:60]
            path = f"{base}__q_{q}{ext or '.html'}"
        return path.lstrip("/")

    queue = [norm(u) for u in starts]
    seen = set(queue)
    manifest, files = [], {}
    external, escaped, failed = set(), set(), []
    total = 0
    while queue and len(seen) < MAX_PAGES and total < MAX_BYTES:
        url = queue.pop(0)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
                ctype = r.headers.get_content_type()
                charset = r.headers.get_content_charset()
                status = r.status
                final = norm(r.geturl())
        except Exception as e:
            failed.append({"url": url, "error": str(e)})
            continue
        if any(e["url"] == final for e in manifest):
            continue  # redirect to already-fetched page
        total += len(body)
        lp = local_path(final)
        entry = {"url": final, "file": lp, "status": status, "content_type": ctype,
                 "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                 "fetched_at": datetime.now(timezone.utc).isoformat()}
        manifest.append(entry)
        if ctype.startswith("text/") or lp.endswith((".html", ".css", ".js", ".txt")):
            text = decode_text(body, charset)
            refs = []
            if ctype == "text/html" or lp.endswith(".html"):
                parser = Links()
                try:
                    parser.feed(text)
                except Exception:
                    pass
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
                        seen.add(absu)
                        queue.append(absu)
                elif p.netloc == host and p.scheme == "https":
                    escaped.add(absu)
                else:
                    external.add(absu)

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
        files[lp] = body
        time.sleep(0.3)

    report = {"start_urls": starts, "host": host, "path_prefixes": prefixes,
              "crawled_at": datetime.now(timezone.utc).isoformat(),
              "pages_fetched": len(manifest), "total_bytes_fetched": total,
              "external_links_not_followed": sorted(external),
              "same_host_outside_prefix_not_followed": sorted(escaped),
              "failed": failed,
              "caps": {"max_pages": MAX_PAGES, "max_bytes": MAX_BYTES},
              "queue_remaining": queue}
    return files, manifest, report


def stored_hash(entry):
    return entry.get("sha256_stored", entry.get("sha256"))


def taipei_date(iso):
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromisoformat(iso).astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
    except Exception:
        return iso[:10]


# Hand-written README/index content lives in these templates so weekly
# regeneration cannot wash it out. Edit here, not in README.md/index.html.
# Per-site hand notes (keyed by host); sites without an entry get defaults.
SITE_NOTES = {
    "lingpu.im.tku.edu.tw": {
        "readme": "抓 /share/ 與 /course26/（含 ds 課程頁 8 頁、os/ccna/aws 等子目錄）；"
                  "staticmap 在範圍外未抓，外站連結保留原 href。",
        "index_prefix": {"/course26/": "，含 ds 課程頁"},
    },
}

README_TEMPLATE = """# mirror_website

https://sekewei.github.io/mirror_website/

網站備份。遞迴撈取指定網站（只抓同網域，外連不跟），依三層結構存放，GitHub Pages 可點選子頁面。

## 結構

- `index.html` — 總索引：備份的網站清單
- `sites/<網域>/` — 一個網站一個資料夾，照原網站路徑放，站內連結改相對路徑
  - `_site.json` — 起始 URL、抓取設定
  - `_manifest.json` — 每頁 URL、檔案路徑、抓取時間、內容雜湊
- `pages/` — 單頁清單備份（散的 URL，一頁一個資料夾）

## 版本

用 git 歷史當版本：repo 裡永遠是最新版。每週六上午（Asia/Taipei）GitHub Actions 自動重抓（`crawl.py --all`，讀 `sites/*/_site.json`），內容有變更才 commit 並重新部署 Pages；沒變更不 commit。

## 已備份網站

<!-- sites:start -->
{site_lines}
<!-- sites:end -->
"""

INDEX_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head><meta charset="utf-8"><title>網站備份索引</title></head>
<body>
<h1>網站備份索引</h1>
<ul id="sites">
{rows}
</ul>
{totals}
</body>
</html>
"""


def load_sites(root):
    sites = []
    sites_dir = os.path.join(root, "sites")
    for host in sorted(os.listdir(sites_dir)):
        sj = os.path.join(sites_dir, host, "_site.json")
        if os.path.isfile(sj):
            sites.append((host, json.load(open(sj))))
    return sites


def regenerate_index(root):
    """Deterministic root index.html: INDEX_TEMPLATE + per-site rows."""
    rows, totals = [], []
    for host, site in load_sites(root):
        date = taipei_date(site.get("crawled_at", ""))
        notes = SITE_NOTES.get(host, {}).get("index_prefix", {})
        for prefix in site.get("path_prefixes", []):
            start = next((u for u in site.get("start_urls", [])
                          if urllib.parse.urlparse(u).path.rstrip("/") == prefix.rstrip("/")), "")
            rows.append(f'<li><a href="sites/{host}{prefix}">{host}{prefix}</a>'
                        f' — 備份日期 {date}{notes.get(prefix, "")}；原站 {start}</li>')
        totals.append(f"<p>{host} 共 {site.get('pages_fetched', 0)} 頁，"
                      f"{site.get('total_bytes_fetched', 0):,} bytes。</p>")
    return INDEX_TEMPLATE.format(rows="\n".join(rows), totals="\n".join(totals))


def regenerate_readme(root):
    """Deterministic README.md: README_TEMPLATE + auto site list."""
    lines = []
    for host, site in load_sites(root):
        note = SITE_NOTES.get(host, {}).get("readme")
        if not note:
            prefixes = "、".join(site.get("path_prefixes", []))
            note = f"抓 {prefixes}；外站連結保留原 href。"
        lines.append(f"- {host} — {taipei_date(site.get('crawled_at', ''))}，"
                     f"{site.get('pages_fetched', 0)} 頁，"
                     f"{site.get('total_bytes_fetched', 0):,} bytes。{note}")
    return README_TEMPLATE.format(site_lines="\n".join(lines))


def update_readme(root):
    """Rewrite README.md from template when it differs."""
    path = os.path.join(root, "README.md")
    new = regenerate_readme(root)
    if not os.path.isfile(path) or open(path).read() != new:
        open(path, "w").write(new)


def recrawl_all(root):
    sites_dir = os.path.join(root, "sites")
    any_changed = False
    errors = []
    for host in sorted(os.listdir(sites_dir)):
        site_dir = os.path.join(sites_dir, host)
        sj = os.path.join(site_dir, "_site.json")
        if not os.path.isfile(sj):
            continue
        old_site = json.load(open(sj))
        starts, prefixes = old_site["start_urls"], old_site["path_prefixes"]
        files, manifest, report = crawl(starts, prefixes)

        old_manifest = []
        mj = os.path.join(site_dir, "_manifest.json")
        if os.path.isfile(mj):
            old_manifest = json.load(open(mj))
        old_by_file = {e["file"]: e for e in old_manifest}

        # Safety: start page failed or nothing fetched -> keep old mirror.
        failed_urls = {f["url"] for f in report["failed"]}
        if not manifest or any(norm(u) in failed_urls for u in starts):
            print(f"ERROR {host}: start page failed or empty crawl; mirror kept")
            errors.append(host)
            continue

        # A page that used to work but failed this time (transient): keep the
        # old file/entry, do not count it as a change or deletion.
        new_files = {e["file"] for e in manifest}
        for e in old_manifest:
            if e["file"] not in new_files and norm(e["url"]) in failed_urls:
                manifest.append(e)
                new_files.add(e["file"])
        manifest.sort(key=lambda e: e["file"])
        # Preserve fetched_at for unchanged entries to keep diffs minimal.
        for e in manifest:
            old = old_by_file.get(e["file"])
            if old and stored_hash(old) == stored_hash(e):
                e["fetched_at"] = old.get("fetched_at", e["fetched_at"])

        changed = []
        for lp, body in files.items():
            dest = os.path.join(site_dir, lp)
            if not os.path.isfile(dest) or open(dest, "rb").read() != body:
                changed.append(lp)
        removed = [f for f in old_by_file if f not in new_files]
        meta_changed = (
            report["external_links_not_followed"] != old_site.get("external_links_not_followed") or
            report["same_host_outside_prefix_not_followed"] != old_site.get("same_host_outside_prefix_not_followed") or
            sorted(f["url"] for f in report["failed"]) != sorted(f["url"] for f in old_site.get("failed", [])))

        if not changed and not removed and not meta_changed:
            print(f"UNCHANGED {host}: {len(manifest)} pages, no writes")
            continue

        any_changed = True
        for lp in changed:
            dest = os.path.join(site_dir, lp)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(files[lp])
        for lp in removed:
            dest = os.path.join(site_dir, lp)
            if os.path.isfile(dest):
                os.remove(dest)
        with open(mj, "w") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
            f.write("\n")
        new_site = dict(old_site)
        new_site.update(report)
        with open(sj, "w") as f:
            json.dump(new_site, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"CHANGED {host}: {len(changed)} file(s) updated, "
              f"{len(removed)} removed, {len(manifest)} pages total")
        for lp in changed:
            print(f"  updated sites/{host}/{lp}")
        for lp in removed:
            print(f"  removed sites/{host}/{lp}")

    if any_changed:
        index_path = os.path.join(root, "index.html")
        new_index = regenerate_index(root)
        if not os.path.isfile(index_path) or open(index_path).read() != new_index:
            open(index_path, "w").write(new_index)
        update_readme(root)
    print("RESULT:", "changed" if any_changed else "unchanged")
    return 1 if errors else 0


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--all":
        root = sys.argv[2] if len(sys.argv) > 2 else "."
        sys.exit(recrawl_all(root))
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    starts, prefixes, out = sys.argv[1].split(","), sys.argv[2].split(","), sys.argv[3]
    files, manifest, report = crawl(starts, prefixes)
    for lp, body in files.items():
        dest = os.path.join(out, lp)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(body)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "_manifest.json"), "w") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out, "_crawl_report.json"), "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: report[k] for k in ("pages_fetched", "total_bytes_fetched")},
                     ensure_ascii=False))
    print("external:", len(report["external_links_not_followed"]),
          "escaped_prefix:", len(report["same_host_outside_prefix_not_followed"]),
          "failed:", len(report["failed"]), "queue_left:", len(report["queue_remaining"]))
    for m in manifest:
        print(m["status"], m["bytes"], m["url"], "->", m["file"])


if __name__ == "__main__":
    main()
