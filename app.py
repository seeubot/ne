#!/usr/bin/env python3
"""
app.py — unified movie scraper + web UI + PC VLC launcher.

Supports:
  • india4movies.cloud  → multicloudlinks → R2 signed URL
  • mkvcinemas4.net     → filesdl → mkvcloud → /m.php → R2 signed URL

Endpoints:
  /health
  /                     web UI
  /api/search?q=...     merged search across providers (relevance-ranked)
  /api/scan?url=...     auto-routes to the right provider
  /api/vlc?url=&title=  launch VLC on the PC that hosts this server
"""

import re, sys, os, json, html as _html, argparse
import subprocess, shutil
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
    from curl_cffi import requests as cc_requests
    HAS_CURL = True
except ImportError:
    HAS_CURL = False
    cc_requests = None

# ---------------------------------------------------------------------------
SITE_BASE = "https://go.india4movies.cloud"

CLOUD_HOSTS = {
    "drive.google.com", "mega.nz", "mediafire.com", "pixeldrain.com",
    "multicloudlinks.com", "new3.multicloudlinks.com", "multi2download.store",
    "r2.cloudflarestorage.com", "hubcloud.cc", "gdtot.com", "filecrypt.cc",
    "gofile.io", "streamtape.com", "doodstream.com", "vidoza.net",
    "upstream.to", "mixdrop.co", "filemoon.sx", "voe.sx",
    "r2.dev", "mkvcloud.net",
}

DOWNLOAD_TEXT_HINTS = re.compile(
    r"(download|watch|stream|cloud|drive|mega|mediafire|gofile|pixeldrain|"
    r"hubcloud|gdtot|filecrypt|shrink|link|720p|480p|1080p|2160p|4k|"
    r"web-?hdrip|x264|x265|hevc|aac|dd5\.1|ac3)",
    re.IGNORECASE,
)
MEDIA_EXT = re.compile(r"\.(mp4|mkv|webm|mov|m4v|avi|m3u8|mpd|ts)(?:\?.*)?$", re.IGNORECASE)
URL_RE = re.compile(r"""https?://[^\s"'<>\\]+""", re.IGNORECASE)
_INTERNAL_HOSTS = {"new3.multicloudlinks.com", "multicloudlinks.com"}


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
def _headers():
    return {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
    }


def fetch_html(url, timeout=20.0, max_bytes=None):
    headers = _headers()
    if max_bytes is not None:
        with httpx.Client(headers=headers, timeout=timeout,
                          follow_redirects=True, http2=True,
                          trust_env=False) as c:
            with c.stream("GET", url) as r:
                r.raise_for_status()
                buf = bytearray()
                for chunk in r.iter_bytes(chunk_size=8192):
                    buf.extend(chunk)
                    if len(buf) >= max_bytes:
                        break
                return buf.decode("utf-8", errors="replace")
    if HAS_CURL:
        try:
            with CurlSession() as s:
                r = s.get(url, headers=headers, timeout=timeout,
                          allow_redirects=True, impersonate="chrome124")
                r.raise_for_status()
                return r.text
        except Exception:
            pass
    with httpx.Client(headers=headers, timeout=timeout,
                      follow_redirects=True, http2=True,
                      trust_env=False) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.text


def fetch_no_redirect(url, timeout=8.0):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    with httpx.Client(headers=headers, timeout=timeout,
                      follow_redirects=False, http2=True,
                      trust_env=False) as c:
        with c.stream("GET", url) as r:
            status = r.status_code
            location = r.headers.get("location", "")
            if 300 <= status < 400:
                return status, location
            for _ in r.iter_bytes(chunk_size=4096):
                break
            return status, location


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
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
    except Exception:
        return None


# ===========================================================================
# PROVIDER 1 — india4movies.cloud
# ===========================================================================
def search_india4movies(query, timeout=15.0):
    url = f"{SITE_BASE}/?s={quote_plus(query)}"
    try:
        html = fetch_html(url, timeout)
    except Exception:
        return []
    results, seen = [], set()
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for art in tree.css("article, .post, .posts-wrapper .post"):
            a = (art.css_first("h1.entry-title a") or
                 art.css_first("h2.entry-title a") or art.css_first("a"))
            if not a:
                continue
            href = a.attributes.get("href", "")
            title = _html.unescape(a.text(separator=" ").strip())
            img_node = art.css_first("img")
            image = img_node.attributes.get("src", "") if img_node else ""
            u = _safe_urljoin(SITE_BASE, href)
            if u and title and u not in seen:
                seen.add(u)
                results.append({"title": title, "url": u, "image": image,
                                "provider": "india4movies"})
    return results[:30]


def extract_india4movies_links(html, base_url):
    results = OrderedDict()

    def add(url, text="", source=""):
        if not url:
            return
        host = urlparse(url).netloc.lower()
        entry = results.get(url)
        if not entry:
            entry = {"url": url, "host": host, "text": text.strip(), "sources": []}
            results[url] = entry
        if source and source not in entry["sources"]:
            entry["sources"].append(source)

    anchors, media = [], []
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for a in tree.css("a[href]"):
            anchors.append((
                a.attributes.get("href", ""),
                _html.unescape(a.text(separator=" ").strip() if hasattr(a, "text") else ""),
                a.attributes.get("class", "") or "",
            ))
        for sel in ("iframe[src]", "source[src]", "video[src]"):
            for n in tree.css(sel):
                media.append(n.attributes.get("src", ""))

    for href, text, cls in anchors:
        absu = _safe_urljoin(base_url, href)
        if not absu:
            continue
        host = urlparse(absu).netloc.lower()
        if (_is_cloud(host) or MEDIA_EXT.search(absu) or
                "mp-btn" in cls or "premium-btn" in cls or
                "download" in text.lower() or "watch" in text.lower()):
            add(absu, text)

    for src in media:
        absu = _safe_urljoin(base_url, src)
        if absu and _is_cloud(urlparse(absu).netloc.lower()):
            add(absu)
    return results


_STREAM_RE = re.compile(
    r'const\s+(streamSrc1|streamSrc2|dbStreamSrc|prepareSrc)\s*=\s*["\']([^"\']+)["\']'
)


def extract_india4movies_streams(html):
    return {k: v for k, v in _STREAM_RE.findall(html)}


def _probe_direct_india4movies(primary, timeout=8.0):
    if "multi2download.store/d/" in primary:
        prepared = primary.replace("action=watch", "action=prepare")
        try:
            status, loc = fetch_no_redirect(prepared, timeout=timeout)
            if 300 <= status < 400 and loc:
                return loc, "redirect:prepare"
        except Exception:
            pass
    try:
        status, loc = fetch_no_redirect(primary, timeout=timeout)
        if 300 <= status < 400 and loc:
            return loc, "redirect"
    except Exception:
        pass
    return None, None


def resolve_india4movies_stream(url):
    res = {"link": url, "sources": {}, "primary": None, "direct": None}
    try:
        page = fetch_html(url)
    except Exception:
        return res

    srcs = extract_india4movies_streams(page)
    if srcs:
        res["sources"] = srcs
        res["primary"] = (srcs.get("streamSrc1") or srcs.get("dbStreamSrc") or
                          srcs.get("prepareSrc") or srcs.get("streamSrc2"))
        if res["primary"]:
            res["direct"], _ = _probe_direct_india4movies(res["primary"])
        return res

    links = extract_india4movies_links(page, url)
    cands = list(links.values())
    clean = [v["url"] for v in cands if v["host"] not in _INTERNAL_HOSTS]
    res["sources"] = {f"alt_{i}": u for i, u in enumerate(clean, 1)}

    prioritized = []
    for u in clean:
        if "multi2download.store/d/" in u:
            prioritized.append(u)
    for u in clean:
        if "multi2download.store" in u and u not in prioritized:
            prioritized.append(u)
    for u in clean:
        if u not in prioritized:
            prioritized.append(u)

    for cand in prioritized:
        direct, via = _probe_direct_india4movies(cand)
        if direct:
            res["primary"] = cand
            res["direct"] = direct
            return res
        if res["primary"] is None:
            res["primary"] = cand
    return res


def extract_metadata(html, base_url):
    meta = {"url": base_url, "title": None, "year": None, "language": None,
            "plot": None, "poster": None}
    if HAS_SELECTOLAX:
        tree = HTMLParser(html)
        for s in tree.css('script[type="application/ld+json"]'):
            try:
                blob = json.loads(s.text() or "{}")
                items = blob if isinstance(blob, list) else blob.get("@graph", [blob])
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    if "Movie" in str(it.get("@type")):
                        meta["title"] = meta["title"] or it.get("name")
                        meta["year"] = meta["year"] or (it.get("datePublished") or "")[:4]
                        meta["plot"] = meta["plot"] or it.get("description")
                        img = it.get("image")
                        if isinstance(img, dict):
                            meta["poster"] = meta["poster"] or img.get("url")
                        elif img:
                            meta["poster"] = meta["poster"] or img
            except Exception:
                pass
    return meta


# ===========================================================================
# PROVIDER 2 — MKVCinemas
# ===========================================================================
def _get_cc(url, referer=None, follow=False, timeout=20):
    if not HAS_CURL:
        raise RuntimeError("curl_cffi not installed")
    headers = {}
    if referer:
        headers["Referer"] = referer
    return cc_requests.get(url, headers=headers, impersonate="chrome124",
                           timeout=timeout, allow_redirects=follow)


def search_mkvcinemas(query, timeout=20.0):
    """Query mkvcinemas4.net WordPress search."""
    url = f"https://mkvcinemas4.net/?s={quote_plus(query)}"
    try:
        r = _get_cc(url, follow=True, timeout=timeout)
    except Exception:
        return []
    if r.status_code != 200 or not HAS_SELECTOLAX:
        return []
    results, seen = [], set()
    tree = HTMLParser(r.text)
    for art in tree.css("article, .post"):
        a = (art.css_first("h1.entry-title a") or
             art.css_first("h2.entry-title a") or
             art.css_first("a"))
        if not a:
            continue
        href = a.attributes.get("href", "")
        title = _html.unescape(a.text(separator=" ").strip())
        img = art.css_first("img")
        image = img.attributes.get("src", "") if img else ""
        u = _safe_urljoin("https://mkvcinemas4.net/", href)
        if u and title and u not in seen:
            seen.add(u)
            results.append({"title": title, "url": u, "image": image,
                            "provider": "mkvcinemas"})
    return results[:30]


def extract_filesdl_url(post_html, post_url):
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\']', post_html, re.I):
        href = m.group(1)
        if "filesdl." in href and "/view/" in href:
            return urljoin(post_url, href)
    return None


def parse_filesdl_anchors(filesdl_html):
    anchor_re = re.compile(
        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
    rows = []
    for m in anchor_re.finditer(filesdl_html):
        href = m.group(1)
        text = _html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
        text = re.sub(r"\s+", " ", text).strip().upper()
        if any(k in text for k in ("HUBCLOUD", "GDFLIX", "VCLOUD")):
            rows.append({"label": text, "url": href})

    groups = []
    for i in range(0, len(rows), 3):
        trio = rows[i:i + 3]
        if len(trio) < 3:
            break
        groups.append({"mirrors": trio})
    return groups


def parse_mkvcloud_servers(mkvcloud_html, base_url="https://mkvcloud.net/"):
    servers = []
    for m in re.finditer(
        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>.*?SERVER\s*(\d)',
        mkvcloud_html, re.I | re.S):
        servers.append({"label": f"SERVER {m.group(2)}",
                        "url": urljoin(base_url, m.group(1))})
    if not servers:
        for m in re.finditer(r'href=["\'](/m\d*\.php\?id=[^"\']+)["\']',
                             mkvcloud_html):
            servers.append({"label": "SERVER", "url": urljoin(base_url, m.group(1))})
    return servers


def resolve_mkv_server(m_url, referer=None):
    try:
        r = _get_cc(m_url, referer=referer, follow=False)
        loc = r.headers.get("location", "")
        if 300 <= r.status_code < 400 and loc:
            return loc
        m = re.search(r'href=["\'](https?://[^"\']+\.(?:mkv|mp4)[^"\']*)["\']',
                      r.text, re.I)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def quality_from_filename(url):
    name = url.rsplit("/", 1)[-1]
    name = re.sub(r"^\d+_", "", name).replace("(", "").replace(")", "").replace("_", " ")
    res = re.search(r"(2160p|1080p|720p|480p)", name, re.I)
    codec = "HEVC" if re.search(r"(hevc|x265)", name, re.I) else ""
    q = (res.group(1).lower() if res else "?")
    if codec:
        q += " " + codec
    return q


def scan_mkvcinemas(post_url):
    r = _get_cc(post_url, follow=True)
    filesdl_url = extract_filesdl_url(r.text, post_url)
    if not filesdl_url:
        return {"post": post_url, "qualities": [], "error": "no filesdl link"}

    r2 = _get_cc(filesdl_url, referer=post_url, follow=True)
    if r2.status_code != 200:
        return {"post": post_url, "filesdl": filesdl_url,
                "qualities": [], "error": f"filesdl HTTP {r2.status_code}"}

    groups = parse_filesdl_anchors(r2.text)
    final = []
    for g in groups:
        resolved = []
        for mirror in g["mirrors"]:
            url = mirror["url"]
            if "mkvcloud.net" not in url:
                continue
            try:
                mv = _get_cc(url, referer=filesdl_url, follow=True)
                if mv.status_code != 200:
                    continue
                for s in parse_mkvcloud_servers(mv.text):
                    direct = resolve_mkv_server(s["url"],
                                                referer="https://mkvcloud.net/")
                    if direct:
                        resolved.append({"server": s["label"],
                                         "direct": direct,
                                         "via": s["url"]})
                        break
            except Exception:
                continue
        if resolved:
            q = quality_from_filename(resolved[0]["direct"])
        else:
            q = "2160p"
        final.append({"quality": q, "streams": resolved})

    return {"post": post_url, "filesdl": filesdl_url, "qualities": final}


# ===========================================================================
# PC VLC launcher
# ===========================================================================
def _find_vlc():
    for p in (r"C:\Program Files\VideoLAN\VLC\vlc.exe",
              r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
              "/usr/bin/vlc", "/usr/local/bin/vlc",
              "/Applications/VLC.app/Contents/MacOS/VLC"):
        if os.path.isfile(p):
            return p
    return shutil.which("vlc")


def launch_vlc(url, title=""):
    vlc = _find_vlc()
    if not vlc:
        return False, "VLC not found on the server host"
    args = [vlc, "--no-video-title-show", url]
    if title:
        args = [vlc, f"--meta-title={title}", "--no-video-title-show", url]
    try:
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(args, creationflags=flags,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL)
        return True, "VLC launched"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


# ===========================================================================
# Provider dispatch + relevance-ranked search
# ===========================================================================
def detect_provider(url):
    host = urlparse(url).netloc.lower()
    if "india4movies" in host:
        return "india4movies"
    if "mkvcinemas" in host:
        return "mkvcinemas"
    return None


def scan_url(url):
    provider = detect_provider(url)

    if provider == "mkvcinemas":
        data = scan_mkvcinemas(url)
        links = []
        for q in data.get("qualities", []):
            for s in q.get("streams", []):
                links.append({
                    "url": s["via"],
                    "text": f"{q['quality']} · {s['server']}",
                    "stream": {"primary": s["via"], "direct": s["direct"]},
                })
        try:
            r = _get_cc(url, follow=True)
            meta = extract_metadata(r.text, url)
        except Exception:
            meta = {"url": url}
        return {"metadata": meta, "links": links}

    html = fetch_html(url)
    meta = extract_metadata(html, url)
    links = []
    for e in extract_india4movies_links(html, url).values():
        r = resolve_india4movies_stream(e["url"])
        links.append({"url": e["url"], "text": e["text"], "stream": r})
    return {"metadata": meta, "links": links}


def _relevance(title, query):
    """Higher is better. Prefers exact phrase / word-boundary match."""
    t = title.lower()
    q = query.lower().strip()
    if not q:
        return 0
    score = 0
    if q in t:
        score += 100
        if t.startswith(q):
            score += 50
    for word in q.split():
        if word in t:
            score += 15
    return score


def search_all(query):
    """Search all providers, then interleave by relevance."""
    all_results = []
    for r in search_india4movies(query):
        r["provider"] = "india4movies"
        r["_score"] = _relevance(r.get("title", ""), query)
        all_results.append(r)
    for r in search_mkvcinemas(query):
        r["_score"] = _relevance(r.get("title", ""), query)
        all_results.append(r)

    # stable sort by score desc, then by provider interleave for ties
    all_results.sort(key=lambda x: (-x["_score"],
                                    0 if x.get("provider") == "india4movies" else 1))
    for r in all_results:
        r.pop("_score", None)
    return all_results[:50]


# ===========================================================================
# Web UI
# ===========================================================================
INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Movie Scraper + Player</title>
<style>
  :root { --bg:#0d0d0d; --surface:#1a1a1a; --border:#2a2a2a; --text:#f0f0f0;
          --muted:#a0a0a0; --accent:#f97316; --green:#22c55e; --blue:#3b82f6;
          --purple:#8b5cf6; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;
         background:var(--bg); color:var(--text); min-height:100vh; padding:16px;
         display:flex; justify-content:center; }
  .app { width:100%; max-width:1100px; display:flex; flex-direction:column; gap:20px; }
  header { display:flex; align-items:center; gap:12px; padding-bottom:8px;
           border-bottom:1px solid var(--border); }
  header h1 { font-size:20px; font-weight:700; color:var(--accent); }
  .search-row { display:flex; gap:8px; flex-wrap:wrap; }
  .search-row input { flex:1 1 240px; min-width:0; padding:12px 16px;
    border-radius:10px; border:1px solid var(--border); background:#000;
    color:var(--text); font-size:15px; outline:none; }
  .btn { padding:12px 22px; border:0; border-radius:10px; background:var(--accent);
         color:#fff; font-weight:600; font-size:15px; cursor:pointer; }
  .btn:disabled { opacity:.5; cursor:wait; }
  .msg { color:var(--muted); font-size:13px; min-height:18px; display:flex;
         align-items:center; gap:8px; }
  .msg.err { color:#f87171; } .msg.ok { color:var(--green); }
  .spinner { width:14px; height:14px; border:2px solid #444; border-top-color:var(--accent);
             border-radius:50%; animation:spin .8s linear infinite; }
  @keyframes spin { to { transform:rotate(360deg); } }
  .player-box { width:100%; aspect-ratio:16/9; background:#000;
                border-radius:10px; overflow:hidden; }
  .artplayer-app { width:100%; height:100%; }
  .results-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(130px,1fr));
                  gap:12px; }
  .result-card { background:var(--surface); border-radius:10px; overflow:hidden;
                 cursor:pointer; display:flex; flex-direction:column; position:relative; }
  .result-card img { width:100%; aspect-ratio:2/3; object-fit:cover; background:#000; }
  .result-card .title { padding:8px 10px; font-size:12px; line-height:1.3; }
  .result-card .badge { position:absolute; top:6px; left:6px; font-size:10px;
                        font-weight:700; padding:2px 6px; border-radius:4px;
                        background:rgba(0,0,0,.75); color:#fff; }
  .badge.i4m { color:#f97316; }
  .badge.mkv { color:#8b5cf6; }
  .meta-card { background:var(--surface); border-radius:10px; padding:14px;
               display:flex; gap:12px; flex-wrap:wrap; }
  .meta-card img { width:100px; height:150px; object-fit:cover; border-radius:6px; }
  .meta-text { flex:1; min-width:200px; }
  .meta-title { font-size:17px; font-weight:700; margin-bottom:6px; }
  .meta-sub { color:var(--muted); font-size:13px; line-height:1.5; }
  .link-list { list-style:none; display:flex; flex-direction:column; gap:10px; }
  .link-row { background:var(--surface); border-radius:10px; padding:12px 14px;
              display:flex; flex-wrap:wrap; align-items:center; gap:10px; }
  .link-row .info { flex:1 1 200px; min-width:0; }
  .link-row .label { font-weight:600; font-size:14px; word-break:break-word; }
  .link-row .direct { font-family:ui-monospace,monospace; font-size:11px;
                      color:var(--green); word-break:break-all; margin-top:4px; }
  .link-row .actions { display:flex; gap:6px; flex-wrap:wrap; }
  .btn-sm { padding:8px 14px; border:0; border-radius:8px; font-size:12px;
            font-weight:700; cursor:pointer; text-decoration:none;
            display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
  .btn-web { background:var(--green); color:#000; }
  .btn-ns  { background:var(--blue);  color:#fff; }
  .btn-pc  { background:var(--purple); color:#fff; }
  .empty { color:var(--muted); text-align:center; padding:40px 20px; }
</style>
</head>
<body>
<div class="app">
  <header><h1>🎬 Movie Scraper + Player</h1></header>
  <div class="search-row">
    <input id="q" type="text" placeholder="Search movie… (e.g. Aakasamlo Oka Tara)"
           onkeydown="if(event.key==='Enter') doSearch()">
    <button id="searchBtn" class="btn" onclick="doSearch()">Search</button>
  </div>
  <div class="msg" id="msg"></div>
  <div class="player-box"><div class="artplayer-app" id="player"></div></div>
  <div id="results"></div>
  <div id="detail"></div>
</div>

<script src="https://cdn.jsdelivr.net/npm/artplayer/dist/artplayer.js"></script>
<script>
let art = null;
function initPlayer(url, title) {
  if (art) { art.destroy(false); art = null; }
  art = new Artplayer({
    container:'#player', url:url, title:title||'', theme:'#f97316',
    volume:1.0, autoplay:false, pip:true, setting:true, fullscreen:true,
    fullscreenWeb:true, hotkey:true, playbackRate:true, aspectRatio:true,
    miniProgressBar:true, moreVideoAttr:{preload:'metadata'},
  });
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
}
function setMsg(text, isError, isSpinner) {
  const el = document.getElementById('msg');
  if (isSpinner) el.innerHTML = '<span class="spinner"></span> ' + escapeHtml(text);
  else el.textContent = text;
  el.className = 'msg' + (isError ? ' err' : ' ok');
}
async function doSearch() {
  const q = document.getElementById('q').value.trim();
  if (!q) return;
  document.getElementById('searchBtn').disabled = true;
  setMsg('Searching…', false, true);
  document.getElementById('results').innerHTML = '';
  document.getElementById('detail').innerHTML = '';
  try {
    const r = await fetch('/api/search?q=' + encodeURIComponent(q));
    const data = await r.json();
    if (!data.results || !data.results.length) { setMsg('No results.', true); return; }
    let html = '<div class="results-grid">';
    data.results.forEach((res, i) => {
      const badgeClass = res.provider === 'mkvcinemas' ? 'mkv' : 'i4m';
      const badgeLabel = res.provider === 'mkvcinemas' ? 'MKV' : 'I4M';
      html += `<div class="result-card" onclick="openResult(${i})">
        <span class="badge ${badgeClass}">${badgeLabel}</span>
        <img src="${escapeHtml(res.image || '')}" loading="lazy">
        <div class="title">${escapeHtml(res.title)}</div>
      </div>`;
    });
    html += '</div>';
    document.getElementById('results').innerHTML = html;
    window._searchResults = data.results;
    setMsg(data.results.length + ' results — click one');
  } catch (e) { setMsg('Error: ' + e.message, true); }
  finally { document.getElementById('searchBtn').disabled = false; }
}
async function openResult(idx) {
  const res = window._searchResults[idx];
  setMsg('Scanning & resolving links…', false, true);
  document.getElementById('detail').innerHTML =
    `<div class="meta-card"><img src="${escapeHtml(res.image||'')}">
       <div class="meta-text"><div class="meta-title">${escapeHtml(res.title)}</div>
       <div class="meta-sub">${escapeHtml(res.url)}</div></div></div>`;
  try {
    const r = await fetch('/api/scan?url=' + encodeURIComponent(res.url));
    const data = await r.json();
    if (data.error) throw new Error(data.error);
    let html = '';
    if (data.metadata) {
      const m = data.metadata;
      html += `<div class="meta-card">${m.poster?`<img src="${escapeHtml(m.poster)}">`:''}
        <div class="meta-text"><div class="meta-title">${escapeHtml(m.title||res.title)}</div>
        <div class="meta-sub">${[m.year&&'Year: '+m.year, m.language&&'Language: '+m.language].filter(Boolean).join(' • ')}</div>
        </div></div>`;
    }
    if (data.links && data.links.length) {
      html += '<ul class="link-list">';
      data.links.forEach((l, i) => {
        const s = l.stream || {};
        const direct = s.direct || '';
        const primary = s.primary || '';
        const playable = direct || primary;
        const scheme = playable.startsWith('https') ? 'https' : 'http';
        const intentHref = `intent://${playable.replace(/^https?:\/\//,'')}#Intent;scheme=${scheme};package=com.genuine.leone;end`;
        html += `<li class="link-row">
          <div class="info"><div class="label">${escapeHtml(l.text||l.url)}</div>
            ${direct?`<div class="direct">▶ ${escapeHtml(direct)}</div>`:''}
          </div>
          <div class="actions">
            ${playable?`<button class="btn-sm btn-web" onclick="playLink(${i})">▶ Web</button>`:''}
            ${playable?`<a class="btn-sm btn-ns" href="${escapeHtml(intentHref)}" target="_blank">▶ NS</a>`:''}
            ${playable?`<button class="btn-sm btn-pc" onclick="playOnPc(${i})">🖥️ PC</button>`:''}
          </div></li>`;
      });
      html += '</ul>';
      window._links = data.links;
      window._meta = data.metadata;
    } else {
      html += '<div class="empty">No download links found.</div>';
    }
    document.getElementById('detail').innerHTML = html;
    setMsg('✓ ' + data.links.length + ' links — click ▶ Web, ▶ NS, or 🖥️ PC');
  } catch (e) { setMsg('Error: ' + e.message, true); }
}
function playLink(idx) {
  const l = window._links[idx];
  const s = l.stream || {};
  const url = s.direct || s.primary;
  if (!url) return;
  initPlayer(url, (window._meta && window._meta.title) || l.text || '');
  document.querySelector('.player-box').scrollIntoView({behavior:'smooth'});
}
function playOnPc(idx) {
  const l = window._links[idx];
  const s = l.stream || {};
  const url = s.direct || s.primary;
  if (!url) return;
  const title = (window._meta && window._meta.title) || l.text || '';
  setMsg('Launching VLC on the server PC…', false, true);
  fetch('/api/vlc?url=' + encodeURIComponent(url) +
        '&title=' + encodeURIComponent(title))
    .then(r => r.json())
    .then(d => {
      if (d.ok) setMsg('✓ VLC launched on PC — check your taskbar');
      else setMsg('VLC failed: ' + d.message, true);
    })
    .catch(e => setMsg('Request failed: ' + e.message, true));
}
</script>
</body>
</html>
"""


# ===========================================================================
# Flask server
# ===========================================================================
def run_server(port, host):
    from flask import Flask, request, jsonify, Response
    app = Flask(__name__)

    @app.route("/health")
    def health():
        return "ok", 200

    @app.route("/")
    def index():
        return Response(INDEX_HTML, mimetype="text/html")

    @app.route("/api/search")
    def api_search():
        q = request.args.get("q", "").strip()
        if not q:
            return jsonify({"error": "missing q"}), 400
        return jsonify({"results": search_all(q)})

    @app.route("/api/scan")
    def api_scan():
        url = request.args.get("url", "").strip()
        if not url:
            return jsonify({"error": "missing url"}), 400
        try:
            data = scan_url(url)
        except Exception as e:
            return jsonify({"error": str(e)}), 502
        return jsonify(data)

    @app.route("/api/vlc")
    def api_vlc():
        url = request.args.get("url", "").strip()
        title = request.args.get("title", "").strip()
        if not url:
            return jsonify({"ok": False, "error": "missing url"}), 400
        if not url.lower().startswith(("http://", "https://")):
            return jsonify({"ok": False, "error": "url must be http(s)"}), 400
        ok, msg = launch_vlc(url, title)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 500)

    print(f"Starting server on {host}:{port}")
    app.run(host=host, port=port, threaded=True)


# ===========================================================================
# CLI
# ===========================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.serve:
        run_server(args.port, args.host)
        return

    if not args.url:
        ap.error("url required unless --serve")

    data = scan_url(args.url)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return

    print("=" * 78)
    print("METADATA")
    for k, v in data.get("metadata", {}).items():
        print(f"  {k:10s}: {v}")
    print("=" * 78)
    print(f"LINKS ({len(data.get('links', []))})")
    for i, l in enumerate(data.get("links", []), 1):
        print(f"\n[{i:02d}] {l.get('text','')}")
        print(f"     page   : {l['url']}")
        s = l.get("stream") or {}
        if s.get("direct"):
            print(f"     direct : {s['direct']}")
        elif s.get("primary"):
            print(f"     primary: {s['primary']}")


if __name__ == "__main__":
    main()
