"""Public Wiki acquisition: bounded HTTP, complete article extraction and search."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from html import escape
from html.parser import HTMLParser
import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
import zlib


MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_PAGE_CHARS = 4 * 1024 * 1024
MIN_IMAGE_SIDE = 120  # Smaller pictures are icons and sprites, not maps or diagrams.
MAX_IMAGE_SIDE = 2000
MAX_IMAGE_PIXELS = 80_000_000
HTML_ACCEPT = "text/html,application/xhtml+xml,text/plain;q=0.8"
IMAGE_ACCEPT = "image/png,image/jpeg,image/webp,image/gif,image/*;q=0.8"
USER_AGENT = "GameDevBench-WikiResearch/1.0 (complete-article research)"


class WikiFetchError(ValueError):
    """A fetch failed without yielding a complete usable source."""

    def __init__(self, message: str, status: str = "error"):
        super().__init__(message)
        self.status = status


def _public_ip(value: str) -> bool:
    address = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast and not address.is_reserved


def validate_url(url: str, *, resolve: bool = False) -> tuple[str, list[str]]:
    """Normalize a public URL and optionally resolve its validated IP addresses."""
    if not isinstance(url, str) or not url.strip() or len(url) > 4096:
        raise WikiFetchError("Expected an HTTP(S) public article URL", "blocked")
    if any(ord(char) < 32 or char == "\\" for char in url):
        raise WikiFetchError("URL contains unsupported control characters", "blocked")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"https", "http"} or not parts.hostname:
        raise WikiFetchError("Only public HTTP(S) URLs are allowed", "blocked")
    if parts.username is not None or parts.password is not None:
        raise WikiFetchError("URLs containing credentials are not allowed", "blocked")
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise WikiFetchError("Invalid URL port", "blocked") from exc
    if port not in {None, 80, 443}:
        raise WikiFetchError("Only standard HTTP(S) ports are allowed", "blocked")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")):
        raise WikiFetchError("Local or reserved hosts are not allowed", "blocked")
    addresses: list[str] = []
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host:
            raise WikiFetchError("A public hostname is required", "blocked")
    else:
        if not _public_ip(host):
            raise WikiFetchError("Private, local and reserved IP addresses are not allowed", "blocked")
        addresses = [host]
    if resolve:
        try:
            addresses = list(dict.fromkeys(record[4][0] for record in socket.getaddrinfo(
                host, port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM,
            )))
        except OSError as exc:
            raise WikiFetchError(f"Cannot resolve public Wiki host: {exc}") from exc
        if not addresses or any(not _public_ip(address) for address in addresses):
            raise WikiFetchError("Host resolves to a private, local or reserved address", "blocked")
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    # Percent-encode non-ASCII paths while preserving already escaped article names.
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="%=&?/:@!$'()*+,;~-._")
    return urlunsplit((parts.scheme.lower(), authority, path, query, "")), addresses


@dataclass(frozen=True)
class FetchResult:
    body: bytes
    final_url: str
    content_type: str = "text/html; charset=utf-8"


class _PublicConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, addresses: list[str], secure: bool):
        super().__init__(host, port, timeout=25)
        self.addresses = addresses
        self.secure = secure
        # Keeps ":443" out of the Host header; Fandom's image CDN answers 404 to "host:443".
        self.default_port = 443 if secure else 80

    def connect(self):
        error = None
        for address in self.addresses:
            try:
                connection = socket.create_connection((address, self.port), self.timeout)
                if self.secure:
                    try:
                        connection = ssl.create_default_context().wrap_socket(connection, server_hostname=self.host)
                    except Exception:
                        connection.close()
                        raise
                self.sock = connection
                return
            except OSError as exc:
                error = exc
        raise error or OSError("No public address available")


def fetch_public_url(url: str, *, accept: str = HTML_ACCEPT) -> FetchResult:
    """Download a bounded response, validating/pinning DNS again at every redirect."""
    current = url
    for _ in range(6):
        current, addresses = validate_url(current, resolve=True)
        parts = urlsplit(current)
        connection = _PublicConnection(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                       addresses, parts.scheme == "https")
        try:
            connection.request("GET", urlunsplit(("", "", parts.path, parts.query, "")), headers={
                "User-Agent": USER_AGENT, "Accept": accept,
                "Accept-Encoding": "identity",
            })
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                location = response.getheader("Location")
                if not location:
                    raise WikiFetchError("Wiki redirect has no destination")
                current = urljoin(current, location)
                continue
            if response.status != 200:
                status = "blocked" if response.status in {401, 402, 403, 429, 451} else "error"
                raise WikiFetchError(f"Wiki returned HTTP {response.status}", status)
            length = response.getheader("Content-Length")
            if length and int(length) > MAX_RESPONSE_BYTES:
                raise WikiFetchError("Wiki response exceeds the 8 MiB download limit", "limit")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise WikiFetchError("Wiki response exceeds the 8 MiB download limit", "limit")
            if length and len(body) != int(length):
                raise WikiFetchError("Wiki response ended before the complete article was downloaded")
            encoding = (response.getheader("Content-Encoding") or "identity").lower()
            if encoding in {"gzip", "deflate"}:
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS)
                body = decoder.decompress(body, MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES or decoder.unconsumed_tail:
                    raise WikiFetchError("Decompressed Wiki response exceeds the 8 MiB limit", "limit")
                if not decoder.eof:
                    raise WikiFetchError("Wiki response contains incomplete compressed content")
                if decoder.unused_data:
                    raise WikiFetchError("Wiki response contains multiple compressed streams; complete decoding is unsupported")
            elif encoding != "identity":
                raise WikiFetchError(f"Unsupported Wiki response encoding: {encoding}")
            return FetchResult(body, current, response.getheader("Content-Type") or "text/html")
        except WikiFetchError:
            raise
        except (OSError, http.client.HTTPException, ValueError, zlib.error) as exc:
            raise WikiFetchError(f"Wiki fetch failed: {exc}") from exc
        finally:
            connection.close()
    raise WikiFetchError("Wiki exceeded the redirect limit", "limit")



_MEDIAWIKI_PAGE = re.compile(r"^/wiki/(?P<title>[^?#]+)$")


def _mediawiki_api_article(url: str) -> FetchResult:
    """Read a MediaWiki article through the site's parse API (same host, same page)."""
    parts = urlsplit(url)
    match = _MEDIAWIKI_PAGE.match(parts.path)
    if not match or parts.query:
        raise WikiFetchError("Not a MediaWiki article URL", "error")
    title = unquote(match.group("title"))
    api = urlunsplit((parts.scheme, parts.netloc, "/api.php",
                      "action=parse&prop=text&redirects=1&format=json&formatversion=2&page="
                      + quote(title, safe=""), ""))
    payload = json.loads(fetch_public_url(api).body.decode("utf-8"))
    parsed = payload.get("parse") if isinstance(payload, dict) else None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("text"), str):
        raise WikiFetchError("MediaWiki API returned no article", "error")
    canonical = urlunsplit((parts.scheme, parts.netloc,
                            "/wiki/" + quote(str(parsed.get("title") or title).replace(" ", "_"), safe="/:()'!,-._~"), "", ""))
    text = parsed["text"]
    if 'class="mw-parser-output"' not in text:
        text = f'<div class="mw-parser-output">{text}</div>'
    html = (f"<html><head><title>{escape(str(parsed.get('title') or title))}</title></head>"
            f"<body><main id=\"mw-content-text\">{text}</main></body></html>")
    return FetchResult(html.encode("utf-8"), canonical, "text/html; charset=utf-8")


def fetch_wiki_page(url: str, *, retries: int = 2, backoff_seconds: float = 2.0) -> FetchResult:
    """Fetch an article page; when the HTML page is rate-limited or blocked, retry and
    then fall back to the same wiki's MediaWiki parse API (e.g. Fandom wikis)."""
    error: WikiFetchError | None = None
    for attempt in range(retries + 1):
        try:
            return fetch_public_url(url)
        except WikiFetchError as exc:
            error = exc
            if exc.status != "blocked":
                raise
            if attempt < retries:
                time.sleep(backoff_seconds * (attempt + 1))
    try:
        return _mediawiki_api_article(url)
    except (WikiFetchError, ValueError) as fallback_error:
        raise error from fallback_error


def fetch_wiki_image(url: str) -> FetchResult:
    """Download an image through the same validated, bounded path as articles."""
    return fetch_public_url(url, accept=IMAGE_ACCEPT)


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list = field(default_factory=list)


class _Document(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self.stack = [self.root]
        self.nodes = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


_SKIP_TAGS = {"script", "style", "noscript", "nav", "footer", "form", "button", "svg", "iframe", "canvas"}
_SKIP_CLASSES = {"navbox", "navigation", "mw-editsection", "catlinks", "printfooter", "noprint", "toc",
                 "advertisement", "ad-container", "ads", "wds-global-navigation", "page-footer", "mw-jump-link"}
_BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "h1", "h2", "h3", "h4", "h5", "h6",
               "ul", "ol", "dl", "dt", "dd", "blockquote", "pre", "table", "tr", "caption", "figure"}


def _excluded(node: _Node) -> bool:
    return (node.tag in _SKIP_TAGS or node.attrs.get("role") == "navigation" or
            bool(set(node.attrs.get("class", "").split()) & _SKIP_CLASSES) or
            node.attrs.get("id") in {"toc", "mw-navigation", "footer", "catlinks"})


def _node_text(node, markers: dict[int, str] | None = None) -> str:
    # Iterative traversal tolerates deeply nested, imperfect community HTML.
    # `markers` replaces listed content images (keyed by node identity) with their marker.
    pieces = []
    stack = [(node, False)]
    while stack:
        item, closing = stack.pop()
        if isinstance(item, str):
            pieces.append(re.sub(r"\s+", " ", item))
            continue
        if _excluded(item):
            continue
        if closing:
            if item.tag in _BLOCK_TAGS or item.tag == "li":
                pieces.append("\n")
            elif item.tag in {"td", "th"}:
                pieces.append(" | ")
            continue
        if item.tag in _BLOCK_TAGS or item.tag in {"li", "br", "hr"}:
            pieces.append("\n")
        if item.tag == "li":
            pieces.append("- ")
        if item.tag == "img" and markers and id(item) in markers:
            pieces.append(" " + markers[id(item)] + " ")
        elif item.tag == "img" and item.attrs.get("alt"):
            pieces.append(" " + item.attrs["alt"].strip() + " ")
        stack.append((item, True))
        stack.extend((child, False) for child in reversed(item.children))
    lines = [re.sub(r"[ \t]+", " ", line).strip(" |") for line in "".join(pieces).splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _article_link(base: str, href: str) -> str | None:
    if not href or href.startswith("#"):
        return None
    try:
        target, _ = validate_url(urljoin(base, href))
    except ValueError:
        return None
    parts = urlsplit(target)
    if parts.hostname != urlsplit(base).hostname:
        return None
    query = parse_qs(parts.query)
    if any(key in query for key in {"action", "oldid", "diff", "veaction"}):
        return None
    name = unquote(query.get("title", [parts.path.rsplit("/", 1)[-1]])[0])
    if re.match(r"(?i)(special|file|image|category|help|template|talk|user|mediawiki|portal|module)(?:_talk)?:", name):
        return None
    if re.search(r"(?i)\.(?:png|jpe?g|gif|svg|webp|mp4|mp3|pdf|zip|css|js)$", parts.path):
        return None
    return target if target != base else None


_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_FIGURE_CLASSES = {"thumb", "thumbinner", "gallerybox", "wikia-gallery-item"}
_CAPTION_CLASSES = {"thumbcaption", "gallerytext", "lightbox-caption", "pi-caption"}
_RASTER_NAME = re.compile(r"(?i)\.(?:png|jpe?g|gif|webp)$")
# `<width>px-<name>` repeats the file name, so the match is a real thumbnail of a format served as itself.
_MEDIAWIKI_THUMB = re.compile(r"^(?P<root>.*)/thumb/(?P<file>(?:[0-9a-f]/[0-9a-f]{2}/)?(?P<name>[^/]+))/\d+px-(?P=name)$")
_FANDOM_IMAGE = re.compile(r"^(?P<file>/.+?/images/[0-9a-f]/[0-9a-f]{2}/(?P<name>[^/]+))/revision/latest(?:/.*)?$")


def _full_size_image_url(url: str) -> str:
    """Map a MediaWiki or Fandom thumbnail to its original file; other URLs are kept."""
    parts = urlsplit(url)
    if match := _MEDIAWIKI_THUMB.match(parts.path):
        path = f"{match['root']}/{match['file']}"
    elif (parts.hostname or "").endswith(".wikia.nocookie.net") and (match := _FANDOM_IMAGE.match(parts.path)):
        path = match["file"] + "/revision/latest"
    else:
        return url
    # Originals such as SVG or TIFF cannot be opened later; their rendered thumbnail can.
    return urlunsplit(parts._replace(path=path)) if _RASTER_NAME.search(match["name"]) else url


def _pixels(value: str) -> int | None:
    match = re.fullmatch(r"\s*(\d+)(?:\.\d+)?(?:px)?\s*", value)
    return int(match.group(1)) if match else None


def _image_record(node: _Node, base: str) -> dict | None:
    """Describe a content image; icons, sprites, pixels and unusable URLs give None."""
    for keys in (("width", "height"), ("data-file-width", "data-file-height")):
        sides = [side for key in keys if (side := _pixels(node.attrs.get(key, ""))) is not None]
        if sides and max(sides) < MIN_IMAGE_SIDE:
            return None
    # Lazy-loading pages keep the real address in a data attribute and a placeholder in src.
    source = next((value for key in ("data-src", "data-lazy-src", "data-original", "src")
                   if (value := node.attrs.get(key, "").strip()) and not value.lower().startswith("data:")), "")
    if not source:
        return None
    try:
        thumbnail, _ = validate_url(urljoin(base, source))
    except ValueError:
        return None
    url = _full_size_image_url(thumbnail)
    return {"id": "wiki-img-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:10], "url": url,
            "thumbnail_url": thumbnail, "alt": " ".join(node.attrs.get("alt", "").split())[:300]}


def _file_label(url: str) -> str:
    """Readable file name from an image URL; often the only hint that a picture is a map."""
    name = next((part for part in urlsplit(url).path.split("/")
                 if re.search(r"(?i)\.(?:png|jpe?g|gif|webp|svg|avif|bmp|tiff?)$", part)), "")
    return unquote(name).replace("_", " ")[:160]


def _caption(figure: _Node) -> str:
    stack = [figure]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            continue
        if node.tag == "figcaption" or set(node.attrs.get("class", "").split()) & _CAPTION_CLASSES:
            return " ".join(_node_text(node).split())[:300]
        stack.extend(reversed(node.children))
    return ""


def extract_article(html: str, url: str) -> dict:
    """Keep the complete main article, including tables, lists and mechanics.

    Content images are listed with caption and section, and the text carries an
    `[image <id>: <caption, alt or file name>]` marker where each one appears.
    """
    doc = _Document(html)
    candidates = [node for node in doc.nodes if "mw-parser-output" in node.attrs.get("class", "").split()]
    if not candidates:
        candidates = [node for node in doc.nodes if node.attrs.get("id") in {"mw-content-text", "wiki-content", "page-content"}]
    if not candidates:
        candidates = [node for node in doc.nodes if node.tag in {"main", "article"} or node.attrs.get("role") == "main"]
    if not candidates:
        candidates = [node for node in doc.nodes if node.tag == "body"] or [doc.root]
    # A page can contain a preview or empty parser-output alongside its real body.
    root = max(candidates, key=lambda node: len(_node_text(node)))
    links: dict[str, dict] = {}
    images: dict[str, dict] = {}
    markers: dict[int, str] = {}
    section = ""
    stack = [(root, ())]
    while stack:
        node, figures = stack.pop()
        if isinstance(node, str) or _excluded(node):
            continue
        if node.tag in _HEADINGS:
            section = " ".join(_node_text(node).split())[:300]
        if node.tag == "a" and (target := _article_link(url, node.attrs.get("href", ""))):
            links.setdefault(target, {"url": target, "title": _node_text(node)})
        if node.tag == "img" and (image := _image_record(node, url)):
            caption = next((text for figure in reversed(figures) if (text := _caption(figure))), "")
            image = images.setdefault(image["id"], {**image, "caption": caption, "section": section})
            label = (caption or image["alt"])[:160] or _file_label(image["url"])
            markers[id(node)] = f"[image {image['id']}: {label}]" if label else f"[image {image['id']}]"
        if node.tag == "figure" or set(node.attrs.get("class", "").split()) & _FIGURE_CLASSES:
            figures = (*figures, node)
        stack.extend((child, figures) for child in reversed(node.children))
    content = _node_text(root, markers)
    title_nodes = [node for node in doc.nodes if node.attrs.get("id") == "firstHeading"]
    if not title_nodes:
        title_nodes = [node for node in doc.nodes if node.tag == "h1"] or [node for node in doc.nodes if node.tag == "title"]
    title = _node_text(title_nodes[0]) if title_nodes else unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    if title and content and not content.startswith(title):
        content = f"{title}\n\n{content}"
    return {"title": title, "text": content, "links": list(links.values()), "images": list(images.values())}


def _decode(result: FetchResult) -> str:
    if len(result.body) > MAX_RESPONSE_BYTES:
        raise WikiFetchError("Wiki response exceeds the 8 MiB download limit", "limit")
    content_type = result.content_type.lower()
    if not any(kind in content_type for kind in ("text/html", "application/xhtml+xml", "text/plain")):
        raise WikiFetchError(f"Wiki is not an HTML/text article: {result.content_type}")
    charset = re.search(r"charset=[\"']?([a-zA-Z0-9_-]+)", content_type)
    try:
        return result.body.decode(charset.group(1) if charset else "utf-8", errors="replace")
    except LookupError:
        return result.body.decode("utf-8", errors="replace")


def article_from_response(result: FetchResult) -> dict:
    """Extract a full article or reject empty, blocked and oversized responses."""
    decoded = _decode(result)
    url, _ = validate_url(result.final_url)
    article = (extract_article(decoded, url) if "html" in result.content_type.lower() else
               {"title": unquote(urlsplit(url).path.rsplit("/", 1)[-1]), "text": decoded.strip(),
                "links": [], "images": []})
    content = article["text"]
    if not content:
        raise WikiFetchError("Wiki returned an empty article")
    if any(marker in content[:3000].lower() for marker in (
            "verify you are human", "checking your browser", "just a moment...",
            "enable javascript and cookies to continue")):
        raise WikiFetchError("Wiki returned an anti-bot challenge instead of an article", "blocked")
    if len(content) > MAX_PAGE_CHARS:
        raise WikiFetchError("Extracted article exceeds the 4 MiB character limit; no partial source was saved", "limit")
    return article


def image_from_response(result: FetchResult) -> dict:
    """Decode a fetched image and re-encode it: JPEG stays JPEG, anything else becomes PNG.

    The longer side is reduced to at most 2000 px. Non-image responses, formats
    Pillow cannot open, icon-sized and oversized pictures are rejected.
    """
    if len(result.body) > MAX_RESPONSE_BYTES:
        raise WikiFetchError("Wiki image exceeds the 8 MiB download limit", "limit")
    kind = result.content_type.split(";", 1)[0].strip().lower()
    if not kind.startswith("image/"):
        raise WikiFetchError(f"Wiki image URL did not return an image: {result.content_type}")
    from PIL import Image

    try:
        with Image.open(io.BytesIO(result.body)) as image:
            source_width, source_height = image.size
            if source_width * source_height > MAX_IMAGE_PIXELS:
                raise WikiFetchError("Wiki image exceeds the 80 megapixel limit", "limit")
            if max(source_width, source_height) < MIN_IMAGE_SIDE:
                raise WikiFetchError(f"Wiki image is only {source_width}x{source_height} px: an icon, not a map or diagram")
            jpeg = image.format == "JPEG"
            if jpeg:
                # Decode large photographs at reduced scale instead of at full size.
                image.draft("RGB", (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
                frame = image.convert("RGB")
            else:
                alpha = image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info
                frame = image.convert("RGBA" if alpha else "RGB")
            if max(frame.size) > MAX_IMAGE_SIDE:
                frame.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            if jpeg:
                frame.save(buffer, "JPEG", quality=92)
            else:
                frame.save(buffer, "PNG")
    except WikiFetchError:
        raise
    except Exception as exc:  # Pillow raises many unrelated error types on malformed files.
        raise WikiFetchError(f"Unsupported or unreadable Wiki image ({kind}): {exc}") from exc
    return {"data": buffer.getvalue(), "extension": "jpg" if jpeg else "png", "content_type": kind,
            "width": frame.width, "height": frame.height,
            "source_width": source_width, "source_height": source_height}


def _search_duckduckgo(query: str) -> list[dict]:
    result = fetch_public_url("https://html.duckduckgo.com/html/?q=" + quote(query))
    doc = _Document(_decode(result))
    results = []
    seen = set()
    for node in doc.nodes:
        if node.tag != "a" or "result__a" not in node.attrs.get("class", "").split():
            continue
        target = urljoin(result.final_url, node.attrs.get("href", ""))
        parts = urlsplit(target)
        if parts.hostname and parts.hostname.endswith("duckduckgo.com"):
            target = parse_qs(parts.query).get("uddg", [""])[0]
        try:
            target = validate_url(target)[0]
        except ValueError:
            continue
        if target not in seen:
            seen.add(target)
            results.append({"url": target, "title": _node_text(node)})
    if not results:
        text = _node_text(doc.root).lower()
        if any(marker in text for marker in ("captcha", "unusual traffic", "bots use duckduckgo", "challenge-form")):
            raise WikiFetchError("Public Wiki search was blocked by an anti-bot challenge; use known seed URLs", "blocked")
    return results


class SearchResults(list):
    """List-compatible discovery results with provider diagnostics."""

    def __init__(self, results: list[dict], provider: str, warnings: list[str]):
        super().__init__(results)
        self.provider = provider
        self.warnings = warnings


def _search_bing_rss(query: str) -> list[dict]:
    result = fetch_public_url("https://www.bing.com/search?format=rss&q=" + quote(query))
    if len(result.body) > MAX_RESPONSE_BYTES:
        raise WikiFetchError("Search response exceeds the download limit", "limit")
    try:
        root = ET.fromstring(result.body)
    except ET.ParseError as exc:
        raise WikiFetchError("Bing did not return a usable RSS search response") from exc
    results = []
    seen = set()
    for item in root.findall(".//item"):
        try:
            target = validate_url(item.findtext("link", ""))[0]
        except ValueError:
            continue
        if target not in seen:
            seen.add(target)
            results.append({"url": target, "title": item.findtext("title", "")})
    return results


def search_mediawiki(page_url: str, query: str, *, limit: int = 8) -> list[dict]:
    """Search the wiki that hosts ``page_url`` through its own MediaWiki API: title matches first, then
    full-text matches. Game wikis are mostly MediaWiki (Fandom, wiki.gg, independent sites), and public
    search engines rarely return their mechanics pages. Raises when the site has no such API."""
    parts = urlsplit(validate_url(page_url)[0])
    prefix = parts.path.split("/wiki/", 1)[0] if "/wiki/" in parts.path else ""
    term = quote(query, safe="")
    error: Exception | None = None
    for script in (prefix + "/api.php", prefix + "/w/api.php"):
        results: dict[str, dict] = {}
        answered = False
        for request in (f"action=opensearch&namespace=0&limit={limit}&format=json&search={term}",
                        f"action=query&generator=search&gsrnamespace=0&gsrlimit={limit}&gsrsearch={term}"
                        "&prop=info&inprop=url&format=json&formatversion=2"):
            try:
                payload = json.loads(fetch_public_url(urlunsplit((parts.scheme, parts.netloc, script, request, "")))
                                     .body.decode("utf-8"))
            except (OSError, ValueError) as exc:
                error = exc
                continue
            if isinstance(payload, list) and len(payload) >= 4 and isinstance(payload[1], list):
                found = zip(payload[1], payload[3] if isinstance(payload[3], list) else [])
            elif isinstance(payload, dict) and "error" not in payload:
                pages = (payload.get("query") or {}).get("pages") or []
                pages = pages.values() if isinstance(pages, dict) else pages
                found = ((page.get("title"), page.get("fullurl")) for page in
                         sorted((page for page in pages if isinstance(page, dict)), key=lambda page: page.get("index", 0)))
            else:
                error = WikiFetchError("The wiki's search API refused the query")
                continue
            answered = True
            for title, url in found:
                try:
                    url = validate_url(str(url))[0]
                except ValueError:
                    continue
                results.setdefault(url, {"url": url, "title": str(title or "")})
        if answered:
            return list(results.values())[:limit + 4]
    raise WikiFetchError(f"{parts.hostname} has no MediaWiki search API ({error})", getattr(error, "status", "error"))


def search_wiki_urls(query: str) -> list[dict]:
    """Try public discovery providers; report failed providers and empty results."""
    diagnostics = []
    errors = []
    for name, search in (("duckduckgo", _search_duckduckgo), ("bing_rss", _search_bing_rss)):
        try:
            results = search(query)
        except (OSError, ValueError) as exc:
            diagnostics.append(f"{name}: {exc}")
            errors.append(exc)
        else:
            if results:
                return SearchResults(results, name, diagnostics)
            diagnostics.append(f"{name}: no search results")
    if errors:
        status = "blocked" if all(getattr(error, "status", "error") == "blocked" for error in errors) else "error"
        raise WikiFetchError("No public search provider succeeded. " + "; ".join(diagnostics), status)
    return SearchResults([], "none", diagnostics)
