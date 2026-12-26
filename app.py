#!/usr/bin/env python3
import re, sys, os, json, html as _html, argparse, time
from urllib.parse import urljoin, urldefrag, urlparse, quote_plus
from collections import OrderedDict
import httpx

try:
    from selectolax.lexbor import LexborHTMLParser as HTMLParser
    HAS_SELECTOLAX = True
except Exception:
    HAS_SELECTOLAX = False

try:
    from curl_cffi.requests import Session as CurlSession
    HAS_CURL = True
except ImportError:
    HAS_CURL = False

SITE_BASE = "https://go.india4movies.cloud"

CLOUD_HOSTS = {
    "drive.google.com", "mega.nz", "mediafire.com", "pixeldrain.com",
    "multicloudlinks.com", "new3.multicloudlinks.com", "multi2download.store",
    "r2.cloudflarestorage.com", "hubcloud.cc", "gdtot.com", "filecrypt.cc"
}

DOWNLOAD_TEXT_HINTS = re.compile(r"(download|watch|stream|cloud|drive|mega|mediafire|gofile|pixeldrain|hubcloud|gdtot|filecrypt|shrink|link|720p|480p|1080p|2160p|4k|web-?hdrip|x264|x265|hevc|aac|dd5\.1|ac3)", re.IGNORECASE)
MEDIA_EXT = re.compile(r"\.(mp4|mkv|webm|mov|m4v|avi|m3u8|mpd|ts)(?:\?.*)?$", re.IGNORECASE)
URL_RE = re.compile(r"""https?://[^\s"'<>\\]+""", re.IGNORECASE)
_INTERNAL_HOSTS = {"new3.multicloudlinks.com", "multicloudlinks.com"}

def _headers():
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
    }

def fetch_html(url, timeout=20.0):
    headers = _headers()
    if HAS_CURL:
        try:
            with CurlSession() as s:
                r = s.get(url, headers=headers, timeout=timeout, allow_redirects=True, impersonate="chrome124")
                r.raise_for_status()
                return r.text
        except Exception:
            pass
    with httpx.Client(headers=headers, timeout=timeout, follow_redirects=True) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.text

def fetch_no_redirect(url, timeout=8.0):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    with httpx.Client(headers=headers, timeout=timeout, follow_redirects=False) as c:
        with c.stream("GET", url) as r:
            status = r.status_code
            location = r.headers.get("location", "")
            if 300 <= status < 400:
                return status, location
            for _ in r.iter_bytes(chunk_size=4096):
                break
            return status, location

def _is_cloud(host):
    host = host.lower().lstrip("www.")
    return any(host == c or host.endswith("." + c) for c in CLOUD_HOSTS)

def _safe_urljoin(base, href):
    href = (href or "").strip()
    if not href or href.startswith(("javascript:", "mailto:", "tel:", "#")):
        return None
    try:
        absu, _ = urldefrag(urljoin(base, href))
        return absu if urlparse(absu).scheme in ("http", "https") else None
    except:
        return None

def search_movies(query, timeout=15.0):
    url = f"{SITE_BASE}/?s={quote_plus(query)}"
    try:
        html = fetch_html(url, timeout)
    except:
        return []
    results, seen = [], set()
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for art in tree.css("article, .post, .posts-wrapper .post"):
            a = art.css_first("h1.entry-title a") or art.css_first("h2.entry-title a") or art.css_first("a")
            if not a: continue
            href = a.attributes.get("href", "")
            title = _html.unescape(a.text(separator=" ").strip())
            img_node = art.css_first("img")
            image = img_node.attributes.get("src", "") if img_node else ""
            u = _safe_urljoin(SITE_BASE, href)
            if u and title and u not in seen:
                seen.add(u)
                results.append({"title": title, "url": u, "image": image})
    return results[:30]

def extract_cloud_links(html, base_url):
    results = OrderedDict()
    def add(url, text="", source=""):
        if not url: return
        host = urlparse(url).netloc.lower()
        entry = results.get(url)
        if not entry:
            entry = {"url": url, "host": host, "text": text.strip(), "sources": []}
            results[url] = entry
        if source not in entry["sources"]:
            entry["sources"].append(source)

    anchors, media = [], []
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for a in tree.css("a[href]"):
            anchors.append((a.attributes.get("href",""), _html.unescape(a.text(separator=" ").strip()), a.attributes.get("class","")))
        for sel in ("iframe[src]","source[src]","video[src]"):
            for n in tree.css(sel): media.append(n.attributes.get("src",""))
    for href, text, cls in anchors:
        absu = _safe_urljoin(base_url, href)
        if not absu: continue
        host = urlparse(absu).netloc.lower()
        if _is_cloud(host) or MEDIA_EXT.search(absu) or "mp-btn" in cls or "premium-btn" in cls or ("download" in text.lower() or "watch" in text.lower()):
            add(absu, text)
    for src in media:
        absu = _safe_urljoin(base_url, src)
        if absu and _is_cloud(urlparse(absu).netloc.lower()): add(absu)
    return results

_STREAM_RE = re.compile(r'const\s+(streamSrc1|streamSrc2|dbStreamSrc|prepareSrc)\s*=\s*["\']([^"\']+)["\']')
def extract_streams(html):
    return {k:v for k,v in _STREAM_RE.findall(html)}

def probe_direct(primary):
    try:
        status, loc = fetch_no_redirect(primary)
        if 300 <= status < 400 and loc: return loc, "redirect"
    except: pass
    return None, None

def resolve_stream(url):
    res = {"link": url, "sources": {}, "primary": None, "direct": None}
    try: page = fetch_html(url)
    except Exception as e: return res
    srcs = extract_streams(page)
    if srcs:
        res["sources"] = srcs
        res["primary"] = srcs.get("streamSrc1") or srcs.get("dbStreamSrc")
        if res["primary"]:
            res["direct"], _ = probe_direct(res["primary"])
    else:
        links = extract_cloud_links(page, url)
        cands = list(links.values())
        clean = [v["url"] for v in cands if v["host"] not in _INTERNAL_HOSTS]
        res["sources"] = {f"alt_{i}": u for i,u in enumerate(clean,1)}
        primary = next((u for u in clean if "dr1.multi2download" in u), clean[0] if clean else None)
        res["primary"] = primary
        if primary: res["direct"], _ = probe_direct(primary)
    return res

def extract_movie_metadata(html, base_url):
    meta = {"url": base_url, "title": None, "year": None, "plot": None, "poster": None}
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for s in tree.css('script[type="application/ld+json"]'):
            try:
                blob = json.loads(s.text() or "{}")
                items = blob if isinstance(blob, list) else blob.get("@graph",[blob])
                for it in items:
                    if not isinstance(it, dict): continue
                    if "Movie" in str(it.get("@type")):
                        meta["title"] = meta["title"] or it.get("name")
                        meta["year"] = meta["year"] or (it.get("datePublished") or "")[:4]
                        meta["plot"] = meta["plot"] or it.get("description")
                        img = it.get("image")
                        if isinstance(img, dict): meta["poster"] = meta["poster"] or img.get("url")
            except: pass
    return meta

def run_server(port, host):
    from flask import Flask, request, jsonify, Response
    app = Flask(__name__)

    @app.route("/health")
    def health(): return "ok", 200

    @app.route("/api/search")
    def api_search():
        q = request.args.get("q","").strip()
        if not q: return jsonify({"error":"missing q"}),400
        return jsonify({"results": search_movies(q)})

    @app.route("/api/scan")
    def api_scan():
        url = request.args.get("url","").strip()
        if not url: return jsonify({"error":"missing url"}),400
        try: html = fetch_html(url)
        except Exception as e: return jsonify({"error": str(e)}),502
        meta = extract_movie_metadata(html, url)
        links = extract_cloud_links(html, url)
        out = []
        for e in links.values():
            r = resolve_stream(e["url"])
            out.append({"url": e["url"], "text": e["text"], "stream": r})
        return jsonify({"metadata": meta, "links": out})

    print(f"Starting Koyeb API on {host}:{port}")
    app.run(host=host, port=port, threaded=True)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    args = ap.parse_args()
    if args.serve: run_server(args.port, args.host)
