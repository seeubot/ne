#!/usr/bin/env python3
"""
app.py — complete movie scraper API + built-in web UI + web player + NS Player intent button.
"""

import re, sys, os, json, html as _html, argparse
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
    "r2.cloudflarestorage.com", "hubcloud.cc", "gdtot.com", "filecrypt.cc",
    "gofile.io", "streamtape.com", "doodstream.com", "vidoza.net",
    "upstream.to", "mixdrop.co", "filemoon.sx", "voe.sx",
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


def _headers():
    return {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
    }


def fetch_html(url, timeout=20.0):
    headers = _headers()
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
                      follow_redirects=True, http2=True) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.text


def fetch_no_redirect(url, timeout=8.0):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    with httpx.Client(headers=headers, timeout=timeout,
                      follow_redirects=False, http2=True) as c:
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
    except Exception:
        return None


def search_movies(query, timeout=15.0):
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
                results.append({"title": title, "url": u, "image": image})
    return results[:30]


def extract_cloud_links(html, base_url):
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


def extract_streams(html):
    return {k: v for k, v in _STREAM_RE.findall(html)}


def _as_https_prepare(url):
    """Turn .../d/<id>?...&action=watch into .../d/<id>?...&action=prepare."""
    if "action=watch" in url:
        return url.replace("action=watch", "action=prepare")
    if "action=" not in url:
        sep = "&" if "?" in url else "?"
        return url + sep + "action=prepare"
    return url


def probe_direct(primary, timeout=8.0):
    """
    Try, in order:
      1) prepare URL (action=prepare) — returns JSON or 302 to R2
      2) watch URL (as given) with format=json
      3) plain 302 Location from the base URL
    Returns (direct_url_or_None, via).
    """
    candidates = []

    # If it's a multi2download /d/ link, try prepare first
    if "multi2download.store/d/" in primary:
        candidates.append((_as_https_prepare(primary), "prepare"))
    candidates.append((primary, "base"))

    for url, label in candidates:
        # 2a) 302 redirect Location
        try:
            status, loc = fetch_no_redirect(url, timeout=timeout)
            if 300 <= status < 400 and loc:
                return loc, f"redirect:{label}"
        except Exception:
            pass

        # 2b) JSON body with {"url": "..."} after format=json
        try:
            sep = "&" if "?" in url else "?"
            j = fetch_html(url + sep + "format=json", timeout=timeout)
            try:
                data = json.loads(j)
                if isinstance(data, dict) and data.get("url"):
                    return data["url"], f"json:{label}"
            except Exception:
                # sometimes prepare returns plain text with a URL
                m = re.search(r'https?://[^\s"\']+r2\.cloudflarestorage\.com[^\s"\']+', j)
                if m:
                    return m.group(0), f"jsontext:{label}"
        except Exception:
            pass

    return None, None


def resolve_stream(url):
    """
    Always try to leave res["primary"] set if ANY plausible link exists.
    For /view/ pages, merge all dr1 + alt URLs and probe them.
    """
    res = {"link": url, "sources": {}, "primary": None, "direct": None}
    try:
        page = fetch_html(url)
    except Exception:
        return res

    srcs = extract_streams(page)
    if srcs:
        res["sources"] = srcs
        # prefer prepare, then watch, then the rest
        for key in ("prepareSrc", "streamSrc1", "dbStreamSrc", "streamSrc2"):
            if key in srcs:
                res["primary"] = srcs[key]
                break
        if res["primary"]:
            res["direct"], _ = probe_direct(res["primary"])
        return res

    links = extract_cloud_links(page, url)
    cands = list(links.values())
    clean = [v["url"] for v in cands if v["host"] not in _INTERNAL_HOSTS]
    res["sources"] = {f"alt_{i}": u for i, u in enumerate(clean, 1)}

    # Build a priority list of candidates:
    #   1) dr1.multi2download.store /d/ links (prepare-capable redirector)
    #   2) any other multi2download mirror (pixeldra, reqinstant, etc.)
    #   3) the rest of the clean list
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
        direct, via = probe_direct(cand)
        if direct:
            res["primary"] = cand
            res["direct"] = direct
            return res
        # Even if probe failed, keep this as the primary so the user can
        # still open it (NS Player handles the 302 redirect itself).
        if res["primary"] is None:
            res["primary"] = cand

    return res


def extract_movie_metadata(html, base_url):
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


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Movie Scraper + Player</title>
<link href="https://cdn.jsdelivr.net/npm/artplayer/dist/artplayer.css" rel="stylesheet" />
<style>
  body { font-family: system-ui, sans-serif; background:#111; color:#eee; margin:0; padding:20px; }
  .wrap { max-width: 1000px; margin: 0 auto; }
  h1 { font-size: 20px; margin: 0 0 16px; color:#f97316; }
  .row { display: flex; gap: 8px; margin-bottom: 16px; }
  input[type=text] { flex: 1; padding: 10px; border-radius: 6px; border: 1px solid #333;
                     background: #000; color: #eee; font-size: 14px; }
  button { padding: 10px 18px; border: 0; border-radius: 6px; background: #f97316;
           color: #fff; font-weight: 600; cursor: pointer; font-size: 14px; }
  button:disabled { opacity: .5; cursor: wait; }
  .msg { color:#fbbf24; font-size:13px; margin-bottom:12px; min-height:18px; }
  .player-wrap { aspect-ratio: 16/9; background: #000; border-radius: 10px;
                 overflow: hidden; margin-bottom: 20px; position: relative; }
  .artplayer-app { width: 100%; height: 100%; }
  .meta { background:#1a1a1a; padding:14px; border-radius:8px; margin-bottom:16px; display:flex; gap:14px; }
  .meta img { width: 100px; border-radius:6px; }
  .meta .title { font-size:18px; font-weight:700; color:#fff; margin-bottom:6px; }
  .meta .sub { color:#aaa; font-size:13px; }
  .links { list-style:none; padding:0; margin:0; }
  .link { background:#1a1a1a; padding:12px; border-radius:8px; margin-bottom:8px; display:flex; align-items:center; gap:10px; }
  .link .label { flex: 1; }
  .link .url { font-family: ui-monospace, monospace; font-size:11px; color:#888; word-break: break-all; margin-top:4px; }
  .link .actions { display: flex; gap: 6px; }
  .link .play { background:#22c55e; color:#000; padding:6px 12px; border-radius:5px; font-size:12px; font-weight:700; cursor:pointer; border:0; }
  .link .ns { background:#3b82f6; color:#fff; padding:6px 12px; border-radius:5px; font-size:12px; font-weight:700; cursor:pointer; border:0; text-decoration:none; display:inline-block; }
  .spinner { display:inline-block; width:16px; height:16px; border:2px solid #555; border-top-color:#f97316; border-radius:50%; animation:spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .err { color:#f87171; }
  .res-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; margin-top: 10px; }
  .res-card { background:#1a1a1a; border-radius:8px; overflow:hidden; cursor:pointer; }
  .res-card img { width:100%; aspect-ratio:2/3; object-fit:cover; background:#000; }
  .res-card .t { padding:8px; font-size:12px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>🎬 Movie Scraper + Player</h1>
  <div class="row">
    <input id="q" type="text" placeholder="Search movie… (e.g. Aakasamlo Oka Tara)" onkeydown="if(event.key==='Enter') doSearch()">
    <button id="searchBtn" onclick="doSearch()">Search</button>
  </div>
  <div class="msg" id="msg"></div>
  <div id="results"></div>

  <div class="player-wrap" style="margin-top:20px;">
    <div class="artplayer-app" id="player"></div>
  </div>
  <div id="detail"></div>
</div>

<script src="https://cdn.jsdelivr.net/npm/artplayer/dist/artplayer.js"></script>
<script>
let art = null;
function initPlayer(url, title) {
  if (art) { art.destroy(false); art = null; }
  art = new Artplayer({
    container: '#player', url: url, title: title || '', theme: '#f97316',
    volume: 1.0, autoplay: false, pip: true, setting: true, fullscreen: true,
    fullscreenWeb: true, hotkey: true, playbackRate: true, aspectRatio: true,
    miniProgressBar: true, moreVideoAttr: { preload: 'metadata' },
  });
  art.on('error', () => {
    document.getElementById('msg').innerHTML =
      '<span class="err">Player error — URL may be expired. Re-scan.</span>';
  });
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
}
function showMsg(html) { document.getElementById('msg').innerHTML = html; }

async function doSearch() {
  const q = document.getElementById('q').value.trim();
  if (!q) return;
  document.getElementById('searchBtn').disabled = true;
  showMsg('<span class="spinner"></span> Searching…');
  document.getElementById('results').innerHTML = '';
  document.getElementById('detail').innerHTML = '';
  try {
    const r = await fetch('/api/search?q=' + encodeURIComponent(q));
    const data = await r.json();
    if (!data.results || !data.results.length) { showMsg('No results.'); return; }
    let html = '<div class="res-grid">';
    data.results.forEach((res, i) => {
      html += `<div class="res-card" onclick="openResult(${i})">
        <img src="${escapeHtml(res.image || '')}" />
        <div class="t">${escapeHtml(res.title)}</div>
      </div>`;
    });
    html += '</div>';
    document.getElementById('results').innerHTML = html;
    window._searchResults = data.results;
    showMsg(data.results.length + ' results — click one');
  } catch (e) { showMsg('<span class="err">Error: ' + escapeHtml(e.message) + '</span>'); }
  finally { document.getElementById('searchBtn').disabled = false; }
}

async function openResult(idx) {
  const res = window._searchResults[idx];
  showMsg('<span class="spinner"></span> Scanning & resolving links…');
  document.getElementById('detail').innerHTML =
    `<div class="meta"><img src="${escapeHtml(res.image || '')}" /><div><div class="title">${escapeHtml(res.title)}</div><div class="sub">${escapeHtml(res.url)}</div></div></div>`;
  try {
    const r = await fetch('/api/scan?url=' + encodeURIComponent(res.url));
    const data = await r.json();
    if (data.error) throw new Error(data.error);
    let html = '';
    if (data.metadata) {
      const m = data.metadata;
      html += `<div class="meta">${m.poster ? `<img src="${escapeHtml(m.poster)}"/>` : ''}
        <div><div class="title">${escapeHtml(m.title || res.title)}</div>
        <div class="sub">${[m.year && 'Year: '+m.year, m.language && 'Lang: '+m.language].filter(Boolean).join(' • ')}</div></div></div>`;
    }
    if (data.links && data.links.length) {
      html += '<ul class="links">';
      data.links.forEach((l, i) => {
        const s = l.stream || {};
        const direct = s.direct || '';
        const primary = s.primary || '';
        const playable = direct || primary;
        const scheme = playable.startsWith('https') ? 'https' : 'http';
        const intentHref = `intent://${playable.replace(/^https?:\/\//, '')}#Intent;scheme=${scheme};package=com.genuine.leone;end`;
        html += `<li class="link">
          <div class="label"><strong>${escapeHtml(l.text || l.url)}</strong>
            ${direct ? `<div class="url" style="color:#22c55e">▶ ${escapeHtml(direct)}</div>` : ''}
          </div>
          <div class="actions">
            ${playable ? `<button class="play" onclick="playLink(${i})">▶ Web</button>` : ''}
            ${playable ? `<a class="ns" href="${escapeHtml(intentHref)}" target="_blank">▶ NS</a>` : ''}
          </div></li>`;
      });
      html += '</ul>';
      window._links = data.links;
      window._meta = data.metadata;
    } else { html += '<div class="err">No download links found.</div>'; }
    document.getElementById('detail').innerHTML = html;
    showMsg('✓ ' + data.links.length + ' links — click ▶ Web or ▶ NS');
  } catch (e) { showMsg('<span class="err">Error: ' + escapeHtml(e.message) + '</span>'); }
}

function playLink(idx) {
  const l = window._links[idx];
  const s = l.stream || {};
  const url = s.direct || s.primary;
  if (!url) return;
  initPlayer(url, (window._meta && window._meta.title) || l.text || '');
  document.querySelector('.player-wrap').scrollIntoView({ behavior: 'smooth' });
}
</script>
</body>
</html>
"""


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
        return jsonify({"results": search_movies(q)})

    @app.route("/api/scan")
    def api_scan():
        url = request.args.get("url", "").strip()
        if not url:
            return jsonify({"error": "missing url"}), 400
        try:
            html = fetch_html(url)
        except Exception as e:
            return jsonify({"error": str(e)}), 502
        meta = extract_movie_metadata(html, url)
        links = extract_cloud_links(html, url)
        out = []
        for e in links.values():
            r = resolve_stream(e["url"])
            out.append({"url": e["url"], "text": e["text"], "stream": r})
        return jsonify({"metadata": meta, "links": out})

    print(f"Starting API+UI on {host}:{port}")
    app.run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    args = ap.parse_args()
    if args.serve:
        run_server(args.port, args.host)
