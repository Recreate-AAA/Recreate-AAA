import gzip
import hashlib
import io
import json
import socket
import stat
from types import SimpleNamespace

import pytest

from bench_builder import wiki_research as wiki
from bench_builder import wiki_sources as sources


URL = "https://game.example.org/wiki/Posture"
HTML = """<!doctype html><html><head><title>Posture - Game Wiki</title></head>
<body><nav>Buy products and register</nav><h1 id="firstHeading">Posture</h1>
<div id="mw-content-text"><div class="mw-parser-output">
<p>Posture recovery depends on vitality.</p><h2>Recovery rates</h2>
<table><tr><th>Vitality</th><th>Recovery / sec</th></tr>
<tr><td>100%</td><td>12.5</td></tr><tr><td>25%</td><td>0</td></tr></table>
<ul><li>Deflection stops posture damage.</li><li>Guarding doubles recovery.</li></ul>
<p><a href="/wiki/Deflection#Timing">Deflection</a> has a 0.2 s window.
<a href="/wiki/File:Guard.png">Image</a><a href="/wiki/Special:Search">Search</a>
<a href="/wiki/Posture?action=edit">Edit</a><a href="https://ads.example.net">Ads</a></p>
<aside class="navbox">Unrelated site navigation</aside><script>EVIL_SCRIPT</script>
<p>Final paragraph: bosses regain posture more slowly below 50% vitality.</p>
</div></div><footer>Terms and footer</footer></body></html>"""


@pytest.fixture
def package(tmp_path):
    wiki.prepare_wiki_research(tmp_path, {"enabled": True, "game_name": "Test Game", "seed_urls": [URL]})
    return tmp_path


@pytest.fixture
def service(package):
    calls = []

    def fetch(url):
        calls.append(url)
        return sources.FetchResult(HTML.encode(), URL)

    result = wiki.WikiResearchService(package, fetcher=fetch)
    result.fetch_calls = calls
    return result


def test_default_is_disabled_and_writes_nothing(tmp_path):
    assert wiki.normalize_wiki_options() == {
        "enabled": False, "game_name": "", "game_version": "", "seed_urls": [], "max_pages": 40,
    }
    wiki.prepare_wiki_research(tmp_path, None)
    assert not (tmp_path / "wiki").exists()
    service = wiki.WikiResearchService(tmp_path, fetcher=lambda _: pytest.fail("disabled fetch"),
                                       search_fn=lambda _: pytest.fail("disabled search"))
    assert service.read_wiki_page(URL)["status"] == "disabled"
    assert service.search_wiki("Test Game")["status"] == "disabled"
    assert service.get_wiki_status()["sourceCount"] == 0
    assert wiki.register_wiki_tools(object(), tmp_path) is None
    assert not (tmp_path / "wiki").exists()


@pytest.mark.parametrize("options", [
    {"enabled": "true"}, {"max_pages": 0}, {"max_pages": 101}, {"max_pages": True},
    {"max_pages": 1.5}, {"seed_urls": URL}, {"seed_urls": ["file:///etc/passwd"]},
    {"game_name": None}, {"unknown_option": 1}, [],
    {"max_images": 0}, {"max_images": 101}, {"max_images": True}, {"max_images": 2.5},
])
def test_invalid_options(options):
    with pytest.raises(ValueError):
        wiki.normalize_wiki_options(options)


def test_config_is_bound_and_idempotent(package):
    bound = wiki.prepare_wiki_research(package, {"enabled": True, "game_name": "Test Game", "seed_urls": [URL]})
    assert bound["enabled"] is True
    assert not (package / "wiki" / "manifest.json").exists()
    with pytest.raises(ValueError, match="different wiki options"):
        wiki.prepare_wiki_research(package, {"enabled": True, "game_name": "Another Game"})
    with pytest.raises(ValueError, match="different wiki options"):
        wiki.prepare_wiki_research(package, False)


def test_extract_complete_mediawiki_article_preserves_tables_and_final_paragraph():
    article = sources.extract_article(HTML, URL)
    assert article["title"] == "Posture"
    assert "Vitality | Recovery / sec" in article["text"]
    assert "100% | 12.5" in article["text"]
    assert "25% | 0" in article["text"]
    assert "- Guarding doubles recovery." in article["text"]
    assert "Final paragraph: bosses regain posture" in article["text"]
    for excluded in ("Buy products", "Unrelated site navigation", "EVIL_SCRIPT", "Terms and footer"):
        assert excluded not in article["text"]
    assert article["links"] == [{"url": "https://game.example.org/wiki/Deflection", "title": "Deflection"}]


def test_generic_official_article_and_plaintext_fallback():
    article = sources.extract_article("<nav>Navigation</nav><main><h1>Rules</h1><p>HP = 75.</p><ol><li>Win at 10 points.</li></ol></main>", URL)
    assert article["title"] == "Rules"
    assert "HP = 75." in article["text"]
    assert "Win at 10 points." in article["text"]
    assert "Navigation" not in article["text"]


def test_pagination_tracks_actual_reads_and_immutable_snapshot(service, package):
    result = service.read_wiki_page(URL, max_chars=37)
    assert result["status"] == "ok"
    assert result["read_complete"] is False
    assert result["source"]["read_ranges"] == [[0, 37]]
    chunks = [result["text"]]
    snapshot = package / result["source"]["path"]
    original = snapshot.read_bytes()
    retrieved_at = result["source"]["retrieved_at"]
    while result["next_offset"] is not None:
        result = service.read_wiki_page(URL, offset=result["next_offset"], max_chars=37)
        chunks.append(result["text"])
    assert "".join(chunks) == original.decode()
    assert result["read_complete"] is True
    assert result["source"]["sha256"] == hashlib.sha256(original).hexdigest()
    assert result["source"]["retrieved_at"] == retrieved_at
    assert result["source"]["read_ranges"] == [[0, len(original.decode())]]
    assert snapshot.read_bytes() == original
    assert service.fetch_calls == [URL]
    manifest = json.loads((package / "wiki" / "manifest.json").read_text())
    assert manifest["version"] == 1
    assert manifest["sources"][0]["read_complete"] is True
    status = service.get_wiki_status()
    assert status["sourceCount"] == status["readCompleteCount"] == 1
    assert status["unread_sources"] == []
    assert status["unread_links"] == ["https://game.example.org/wiki/Deflection"]


def test_skipping_to_end_does_not_mark_complete_and_resume_survives_restart(service, package):
    first = service.read_wiki_page(URL, max_chars=10)
    last = service.read_wiki_page(URL, offset=first["total_chars"] - 10, max_chars=10)
    assert last["next_offset"] is None
    assert last["read_complete"] is False
    assert last["unread_ranges"] == [[10, first["total_chars"] - 10]]
    resumed = wiki.WikiResearchService(package, fetcher=lambda _: pytest.fail("must reuse snapshot"))
    middle = resumed.read_wiki_page(URL, offset=10, max_chars=first["total_chars"] - 20)
    assert middle["read_complete"] is True
    assert resumed.get_wiki_status()["readCompleteCount"] == 1


def test_snapshot_tampering_is_not_citable(service, package):
    source = service.read_wiki_page(URL)["source"]
    (package / source["path"]).write_text("Changed claim", encoding="utf-8")
    result = service.read_wiki_page(URL)
    assert result["status"] == "error"
    assert "digest" in result["error"]
    assert service.get_wiki_status()["failures"][-1] == result


def test_page_limit_keeps_existing_snapshots_readable(tmp_path):
    wiki.prepare_wiki_research(tmp_path, {"enabled": True, "max_pages": 1})
    service = wiki.WikiResearchService(tmp_path, fetcher=lambda url: sources.FetchResult(HTML.encode(), url))
    assert service.read_wiki_page(URL, max_chars=10)["status"] == "ok"
    assert service.read_wiki_page("https://game.example.org/wiki/Other")["status"] == "limit"
    assert service.read_wiki_page(URL, offset=10)["read_complete"] is True
    assert service.get_wiki_status()["sourceCount"] == 1


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/wiki", "http://10.1.2.3/wiki", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/wiki", "http://[::ffff:127.0.0.1]/wiki", "http://localhost/wiki", "http://host.local/wiki",
    "file:///etc/passwd", "https://user:password@game.example.org/wiki", "https://game.example.org:9000/wiki",
    "http://internal/wiki", "https://game.example.org/\nwiki", "https://game.example.org\\@127.0.0.1/wiki",
])
def test_private_or_unsupported_urls_never_reach_fetch(package, url):
    service = wiki.WikiResearchService(package, fetcher=lambda _: pytest.fail("unsafe URL fetched"))
    result = service.read_wiki_page(url)
    assert result["status"] == "blocked"
    assert service.get_wiki_status()["sourceCount"] == 0


def test_public_hostname_resolving_private_is_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(sources.WikiFetchError, match="resolves to a private"):
        sources.fetch_public_url(URL)


def test_redirect_to_private_address_is_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    calls = []

    class Response:
        status = 302

        def getheader(self, key):
            return "http://127.0.0.1/private" if key == "Location" else None

    class Connection:
        def __init__(self, host, port, addresses, secure):
            calls.append((host, addresses))

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(sources, "_PublicConnection", Connection)
    with pytest.raises(sources.WikiFetchError, match="Private, local"):
        sources.fetch_public_url(URL)
    assert calls == [("game.example.org", ["93.184.216.34"])]


def test_oversized_or_blocked_fetch_does_not_save_partial_source(package, monkeypatch):
    monkeypatch.setattr(sources, "MAX_RESPONSE_BYTES", 10)
    service = wiki.WikiResearchService(package, fetcher=lambda _: sources.FetchResult(HTML.encode(), URL))
    assert service.read_wiki_page(URL)["status"] == "limit"
    assert service.get_wiki_status()["sourceCount"] == 0
    assert not (package / "wiki" / "pages").exists()


def test_challenge_page_is_recorded_as_blocked(package):
    service = wiki.WikiResearchService(package, fetcher=lambda _: sources.FetchResult(b"<main><h1>Just a moment...</h1>Verify you are human</main>", URL))
    result = service.read_wiki_page(URL)
    assert result["status"] == "blocked"
    assert service.get_wiki_status()["sourceCount"] == 0
    assert service.get_wiki_status()["failures"] == [result]


def test_search_is_replaceable_and_does_not_count_as_reading(package):
    service = wiki.WikiResearchService(package, search_fn=lambda query: [
        {"url": URL, "title": "Posture"}, {"url": "http://localhost/private", "title": "Invalid"},
    ])
    result = service.search_wiki("Test Game mechanics")
    assert result["status"] == "ok"
    assert result["query"] == "Test Game mechanics wiki"
    assert result["results"] == [{"url": URL, "title": "Posture"}]
    status = service.get_wiki_status()
    assert status["sourceCount"] == 0
    assert status["unread_links"] == [URL]


def test_search_reports_empty_and_blocked_results_honestly(package):
    service = wiki.WikiResearchService(package, search_fn=lambda _: [])
    assert service.search_wiki("Missing Game")["status"] == "no_results"

    def blocked(_):
        raise sources.WikiFetchError("Search challenge", "blocked")

    service.search_fn = blocked
    result = service.search_wiki("Blocked Game")
    assert result["status"] == "blocked"
    assert result["results"] == []
    assert service.get_wiki_status()["counts"]["failures"] == 2


def test_duckduckgo_discovery_parses_redirect_links(monkeypatch):
    html = '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fgame.example.org%2Fwiki%2FPosture">Posture Wiki</a>'
    monkeypatch.setattr(sources, "fetch_public_url", lambda _: sources.FetchResult(html.encode(), "https://html.duckduckgo.com/html/"))
    assert sources.search_wiki_urls("game wiki") == [{"url": URL, "title": "Posture Wiki"}]


def test_optional_tools_register_only_when_enabled(package):
    class Server:
        def __init__(self):
            self.tools = {}

        def tool(self, name):
            return lambda function: self.tools.setdefault(name, function)

    server = Server()
    service = wiki.register_wiki_tools(server, package)
    assert set(server.tools) == {"search_wiki", "read_wiki_page", "read_wiki_image", "get_wiki_status"}
    assert server.tools["get_wiki_status"]()["enabled"] is True
    assert service is not None


def test_two_service_instances_preserve_manifest_updates(package):
    def fetch(url):
        return sources.FetchResult(HTML.encode(), url)

    first = wiki.WikiResearchService(package, fetcher=fetch)
    second = wiki.WikiResearchService(package, fetcher=fetch)
    first.read_wiki_page(URL, max_chars=10)
    second.read_wiki_page(URL, offset=10, max_chars=10)
    second.read_wiki_page("https://game.example.org/wiki/Deflection")
    status = first.get_wiki_status()
    assert len(status["sources"]) == 2
    assert status["sources"][0]["read_ranges"] == [[0, 20]]


def test_redirect_alias_is_cached_across_paginated_reads_and_page_limit(tmp_path):
    wiki.prepare_wiki_research(tmp_path, {"enabled": True, "max_pages": 1})
    calls = []
    alias = "https://game.example.org/wiki/Old_Name"

    def fetch(url):
        calls.append(url)
        return sources.FetchResult(HTML.encode(), URL)

    service = wiki.WikiResearchService(tmp_path, fetcher=fetch)
    assert service.read_wiki_page(alias, max_chars=20)["status"] == "ok"
    assert service.read_wiki_page(alias, offset=20)["read_complete"] is True
    assert service.read_wiki_page(URL)["status"] == "ok"
    assert calls == [alias]
    assert service.get_wiki_status()["limitReached"] is True


def test_second_redirect_alias_shares_snapshot_and_is_cached(package):
    calls = []
    alias = "https://game.example.org/wiki/Old_Name"

    def fetch(url):
        calls.append(url)
        return sources.FetchResult(HTML.encode(), URL)

    service = wiki.WikiResearchService(package, fetcher=fetch)
    service.read_wiki_page(URL)
    service.read_wiki_page(alias, max_chars=20)
    service.read_wiki_page(alias, offset=20)
    assert calls == [URL, alias]
    assert service.get_wiki_status()["sourceCount"] == 1


def test_icon_alt_labels_keep_numeric_mechanics_meaning():
    article = sources.extract_article('<nav><img alt="Site logo"></nav><main><h1>Stats</h1><p><img alt="Health"> 100 / <img alt="Damage"> 15.5</p></main>', URL)
    assert "Health 100 / Damage 15.5" in article["text"]
    assert "Site logo" not in article["text"]


def test_empty_article_is_not_mistaken_for_its_title(package):
    service = wiki.WikiResearchService(package, fetcher=lambda _: sources.FetchResult(
        b'<h1 id="firstHeading">Empty page</h1><div class="mw-parser-output"></div>', URL,
    ))
    assert service.read_wiki_page(URL)["status"] == "error"
    assert service.get_wiki_status()["sourceCount"] == 0


def test_reparse_point_in_wiki_path_is_rejected_before_writing(tmp_path, monkeypatch):
    from pathlib import Path
    forbidden = tmp_path / "wiki"
    forbidden.mkdir()
    original = Path.lstat

    def lstat(path, *args, **kwargs):
        if path == forbidden:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="symlinks or junctions"):
        wiki.prepare_wiki_research(tmp_path, True)
    assert not (forbidden / "config.json").exists()


def test_symlink_snapshot_directory_is_rejected_before_writing(package, monkeypatch):
    from pathlib import Path
    service = wiki.WikiResearchService(package, fetcher=lambda _: sources.FetchResult(HTML.encode(), URL))
    forbidden = package / "wiki" / "pages"
    original = Path.lstat

    def lstat(path, *args, **kwargs):
        if path == forbidden:
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    result = service.read_wiki_page(URL)
    assert result["status"] == "error"
    assert "symlinks or junctions" in result["error"]
    assert service.get_wiki_status()["sourceCount"] == 0


def test_search_falls_back_to_bing_rss_and_preserves_diagnostics(package, monkeypatch):
    rss = f'<rss><channel><item><title>Posture - Wiki</title><link>{URL}</link></item></channel></rss>'

    def fetch(url):
        if "duckduckgo" in url:
            raise sources.WikiFetchError("HTTP 202 challenge", "blocked")
        return sources.FetchResult(rss.encode(), url, "text/xml; charset=utf-8")

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    result = wiki.WikiResearchService(package).search_wiki("Test Game")
    assert result["status"] == "ok"
    assert result["results"] == [{"url": URL, "title": "Posture - Wiki"}]
    assert result["provider"] == "bing_rss"
    assert "HTTP 202" in result["warnings"][0]


def test_search_all_failed_providers_are_reported(package, monkeypatch):
    def fetch(url):
        raise sources.WikiFetchError("blocked " + urlsplit_host(url), "blocked")

    def urlsplit_host(url):
        from urllib.parse import urlsplit
        return urlsplit(url).hostname

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    result = wiki.WikiResearchService(package).search_wiki("Test Game")
    assert result["status"] == "blocked"
    assert "duckduckgo" in result["error"]
    assert "bing_rss" in result["error"]


@pytest.mark.parametrize("length, body, status, encoding, message", [
    (99999999, b"", 200, "identity", "download limit"),
    (100, b"partial", 200, "identity", "complete article"),
    (0, b"", 403, "identity", "HTTP 403"),
    (None, gzip.compress(b"<main>Mechanics: ") + gzip.compress(b"Cost is 50.</main>"),
     200, "gzip", "multiple compressed streams"),
])
def test_fetch_rejects_incomplete_large_and_blocked_responses(monkeypatch, length, body, status, encoding, message):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])

    class Response:
        def getheader(self, key):
            if key == "Content-Length":
                return str(len(body) if length is None else length)
            if key == "Content-Encoding":
                return encoding
            return None

        def read(self, count):
            return body

    response = Response()
    response.status = status

    class Connection:
        def __init__(self, *args):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return response

        def close(self):
            pass

    monkeypatch.setattr(sources, "_PublicConnection", Connection)
    with pytest.raises(sources.WikiFetchError, match=message):
        sources.fetch_public_url(URL)


def test_blocked_mediawiki_page_falls_back_to_the_parse_api(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        if "/api.php" in url:
            body = json.dumps({"parse": {"title": "The Rescue", "text":
                '<div class="mw-parser-output"><p>The Rescue is a Main Job.</p>'
                '<a href="/wiki/Jackie_Welles">Jackie</a></div>'}}).encode()
            return sources.FetchResult(body, url, "application/json; charset=utf-8")
        raise sources.WikiFetchError("Wiki returned HTTP 403", "blocked")

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    result = sources.fetch_wiki_page("https://cyberpunk.fandom.com/wiki/The_Rescue", retries=1, backoff_seconds=0)

    assert calls[:2] == ["https://cyberpunk.fandom.com/wiki/The_Rescue"] * 2
    assert "action=parse" in calls[2] and "page=The_Rescue" in calls[2]
    assert result.final_url == "https://cyberpunk.fandom.com/wiki/The_Rescue"
    article = sources.article_from_response(result)
    assert "Main Job" in article["text"]


def test_non_blocked_wiki_errors_do_not_use_the_api_fallback(monkeypatch):
    def fetch(url):
        raise sources.WikiFetchError("Wiki returned HTTP 404", "error")

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    with pytest.raises(sources.WikiFetchError, match="404"):
        sources.fetch_wiki_page("https://cyberpunk.fandom.com/wiki/Missing", retries=0)


LEVEL_URL = "https://game.example.org/wiki/Level_1"
MAP_THUMBNAIL = "https://static.example.org/images/thumb/a/ab/Level_1_map.png/300px-Level_1_map.png"
MAP_ORIGINAL = "https://static.example.org/images/a/ab/Level_1_map.png"
VAULT_ORIGINAL = "https://static.wikia.nocookie.net/game/images/c/cd/Vault.jpg/revision/latest?cb=20240101"
PLAN_URL = "https://game.example.org/images/Switch_plan.png"
LEVEL_HTML = """<html><body><nav><img src="/logo.png" width="300" height="200" alt="Site logo"></nav>
<h1 id="firstHeading">Level 1</h1><div class="mw-parser-output">
<p>The opening stage holds <img src="/images/coin.png" width="20" height="20" alt="Coin"> 30 coins.</p>
<h2>Layout<span class="mw-editsection">[edit]</span></h2>
<figure><a href="/wiki/File:Level_1_map.png"><img src="//static.example.org/images/thumb/a/ab/Level_1_map.png/300px-Level_1_map.png"
 width="300" height="180" data-file-width="2400" data-file-height="1440" alt="Map"></a>
<figcaption>Full map of Level 1</figcaption></figure>
<p>The exit is in the north-east corner.</p>
<h2>Gallery</h2>
<ul class="gallery"><li class="gallerybox"><div class="thumb"><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw="
 data-src="https://static.wikia.nocookie.net/game/images/c/cd/Vault.jpg/revision/latest/scale-to-width-down/185?cb=20240101"
 width="185" height="104" alt="Vault"></div><div class="gallerytext">Vault floor plan</div></li></ul>
<p><img src="/images/Switch_plan.png" alt="Switch wiring plan"></p>
<img src="https://tracker.example.net/pixel.gif" width="1" height="1" alt="">
<img src="/images/Badge.png" width="400" height="300" data-file-width="64" data-file-height="48" alt="Upscaled badge">
<img src="data:image/png;base64,AAAA" width="400" height="300" alt="Inline data">
<img src="http://127.0.0.1/private-map.png" width="400" height="300" alt="Private host">
</div></body></html>"""


def _picture(width, height, kind="PNG"):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (40, 90, 160)).save(buffer, kind)
    return buffer.getvalue()


def _image_service(package_dir, responses):
    """Serve LEVEL_HTML as the page and `responses` (URL -> FetchResult or error) as images."""
    calls = []

    def fetch_image(url):
        calls.append(url)
        result = responses.get(url, sources.WikiFetchError("Wiki returned HTTP 404"))
        if isinstance(result, Exception):
            raise result
        return result

    service = wiki.WikiResearchService(package_dir, fetcher=lambda _: sources.FetchResult(LEVEL_HTML.encode(), LEVEL_URL),
                                       image_fetcher=fetch_image)
    service.image_calls = calls
    service.image_ids = service.read_wiki_page(LEVEL_URL)["source"]["image_ids"]
    return service


def test_article_lists_content_images_and_marks_them_in_the_text():
    article = sources.extract_article(LEVEL_HTML, LEVEL_URL)
    level_map, vault, plan = article["images"]
    assert level_map == {"id": level_map["id"], "url": MAP_ORIGINAL, "thumbnail_url": MAP_THUMBNAIL,
                         "alt": "Map", "caption": "Full map of Level 1", "section": "Layout"}
    assert (vault["url"], vault["caption"], vault["alt"], vault["section"]) == (
        VAULT_ORIGINAL, "Vault floor plan", "Vault", "Gallery")
    assert vault["thumbnail_url"].endswith("/revision/latest/scale-to-width-down/185?cb=20240101")
    assert (plan["url"], plan["thumbnail_url"], plan["caption"]) == (PLAN_URL, PLAN_URL, "")
    assert all(image["id"].startswith("wiki-img-") for image in article["images"])
    assert len({image["id"] for image in article["images"]}) == 3
    text = article["text"]
    marker = f"[image {level_map['id']}: Full map of Level 1]"
    assert text.index("Layout") < text.index(marker) < text.index("The exit is in the north-east corner.")
    assert f"[image {vault['id']}: Vault floor plan]" in text
    assert f"[image {plan['id']}: Switch wiring plan]" in text
    # Icons keep their alt text inline and are not listed; chrome and unusable sources are dropped.
    assert "Coin 30 coins" in text
    assert text.count("[image ") == 3
    assert "Site logo" not in text
    assert not any("127.0.0.1" in image["url"] or "tracker" in image["url"] for image in article["images"])


@pytest.mark.parametrize("attributes, expected", [
    ('src="/w/images/thumb/3/3f/Map.jpeg/640px-Map.jpeg" width="640"', "https://game.example.org/w/images/3/3f/Map.jpeg"),
    ('src="/images/thumb/Village_plan.png/250px-Village_plan.png?ef410" width="250"',
     "https://game.example.org/images/Village_plan.png?ef410"),
    # An SVG or TIFF original cannot be opened, so its rendered thumbnail is kept.
    ('src="/w/images/thumb/3/3f/Map.svg/640px-Map.svg.png" width="640"',
     "https://game.example.org/w/images/thumb/3/3f/Map.svg/640px-Map.svg.png"),
    ('src="/w/images/thumb/3/3f/Scan.tif/lossy-page1-640px-Scan.tif.jpg" width="640"',
     "https://game.example.org/w/images/thumb/3/3f/Scan.tif/lossy-page1-640px-Scan.tif.jpg"),
    ('src="https://static.wikia.nocookie.net/game/images/c/cd/Hub.svg/revision/latest/scale-to-width-down/300?cb=7" width="300"',
     "https://static.wikia.nocookie.net/game/images/c/cd/Hub.svg/revision/latest/scale-to-width-down/300?cb=7"),
    ('src="placeholder.gif" data-lazy-src="/maps/world.webp" height="500"', "https://game.example.org/maps/world.webp"),
    ('src="data:image/gif;base64,AA" data-original="//cdn.example.org/a/thumb/photo.png" width="130px"',
     "https://cdn.example.org/a/thumb/photo.png"),
    ('src="https://static.wikia.nocookie.net/game/images/c/cd/Hub.png/revision/latest?cb=7" width="900"',
     "https://static.wikia.nocookie.net/game/images/c/cd/Hub.png/revision/latest?cb=7"),
])
def test_lazy_load_and_thumbnail_urls_resolve_to_the_best_safe_address(attributes, expected):
    article = sources.extract_article(f"<main><h1>Maps</h1><p>World.</p><img {attributes}></main>", LEVEL_URL)
    assert [image["url"] for image in article["images"]] == [expected]
    # Without caption or alt text the file name is the label.
    name = next(part for part in expected.split("?")[0].split("/") if "." in part and "example" not in part and "wikia" not in part)
    assert f"[image {article['images'][0]['id']}: {name.replace('_', ' ')}]" in article["text"]


@pytest.mark.parametrize("attributes", [
    'src="/icon.png" width="119" height="64"', 'src="/icon.png" height="32"',
    'src="/sprite.png" width="800" height="600" data-file-width="100" data-file-height="100"',
    'src="data:image/png;base64,AAAA" width="800" height="600"', 'width="800" height="600"',
    'src="ftp://game.example.org/map.png" width="800"', 'src="http://10.0.0.5/map.png" width="800"',
])
def test_icons_and_unusable_image_sources_are_not_listed(attributes):
    article = sources.extract_article(f'<main><h1>Maps</h1><p>World.</p><img {attributes} alt="Glyph"></main>', LEVEL_URL)
    assert article["images"] == []
    assert "[image" not in article["text"] and "Glyph" in article["text"]


def test_image_download_is_saved_downscaled_and_recorded(package):
    service = _image_service(package, {MAP_ORIGINAL: sources.FetchResult(_picture(2400, 1440), MAP_ORIGINAL, "image/png")})
    map_id = service.image_ids[0]
    result = service.read_wiki_image(map_id)
    assert result == {"status": "ok", "image_id": map_id, "path": f"wiki/images/{map_id}.png",
                      "width": 2000, "height": 1200, "source_width": 2400, "source_height": 1440,
                      "caption": "Full map of Level 1", "alt": "Map", "section": "Layout",
                      "page_id": service.get_wiki_status()["sources"][0]["id"], "page_url": LEVEL_URL,
                      "note": result["note"]}
    from PIL import Image

    saved = package / result["path"]
    with Image.open(saved) as image:
        assert (image.format, image.size) == ("PNG", (2000, 1200))
    record = json.loads((package / "wiki" / "manifest.json").read_text())["images"][0]
    assert record["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
    assert record["bytes"] == saved.stat().st_size
    assert (record["width"], record["height"], record["content_type"]) == (2000, 1200, "image/png")
    assert record["final_url"] == MAP_ORIGINAL and record["page_url"] == LEVEL_URL
    # A saved image is returned again without another download, and tampering is detected.
    assert service.read_wiki_image(map_id) == result
    assert service.image_calls == [MAP_ORIGINAL]
    saved.write_bytes(b"replaced")
    assert "digest" in service.read_wiki_image(map_id)["error"]


def test_jpeg_stays_jpeg_and_thumbnail_is_used_when_the_original_fails(package):
    thumbnail = ("https://static.wikia.nocookie.net/game/images/c/cd/Vault.jpg/revision/latest/"
                 "scale-to-width-down/185?cb=20240101")
    service = _image_service(package, {
        VAULT_ORIGINAL: sources.WikiFetchError("Wiki response exceeds the 8 MiB download limit", "limit"),
        thumbnail: sources.FetchResult(_picture(185, 104, "JPEG"), thumbnail, "image/jpeg; charset=binary"),
    })
    result = service.read_wiki_image(service.image_ids[1])
    assert result["status"] == "ok" and result["path"].endswith(".jpg")
    assert (result["width"], result["height"]) == (185, 104)
    assert service.image_calls == [VAULT_ORIGINAL, thumbnail]
    assert service.get_wiki_status()["failures"] == []


def test_image_limit_is_separate_from_the_page_limit(tmp_path):
    assert "max_images" not in wiki.normalize_wiki_options({"enabled": True})
    assert wiki.prepare_wiki_research(tmp_path, {"enabled": True, "max_images": 1})["max_images"] == 1
    service = _image_service(tmp_path, {
        MAP_ORIGINAL: sources.FetchResult(_picture(600, 400), MAP_ORIGINAL, "image/png"),
        PLAN_URL: sources.FetchResult(_picture(600, 400), PLAN_URL, "image/png"),
    })
    first = service.read_wiki_image(service.image_ids[0])
    assert first["status"] == "ok"
    blocked = service.read_wiki_image(service.image_ids[2])
    assert blocked["status"] == "limit" and "image limit (1)" in blocked["error"]
    assert service.read_wiki_image(service.image_ids[0]) == first
    assert service.image_calls == [MAP_ORIGINAL]
    status = service.get_wiki_status()
    assert status["image_counts"] == {"listed": 3, "downloaded": 1, "failed": 1, "limit": 1}
    assert status["limitReached"] is False


@pytest.mark.parametrize("response, status, message", [
    (sources.FetchResult(b"<html>Not found</html>", PLAN_URL, "text/html"), "error", "did not return an image"),
    (sources.FetchResult(b"<svg xmlns='http://www.w3.org/2000/svg'/>", PLAN_URL, "image/svg+xml"), "error", "Unsupported"),
    (sources.FetchResult(b"not a picture", PLAN_URL, "image/png"), "error", "Unsupported"),
    (sources.FetchResult(_picture(64, 48), PLAN_URL, "image/png"), "error", "an icon"),
    (sources.FetchResult(_picture(600, 400), "http://127.0.0.1/map.png", "image/png"), "blocked", "Private, local"),
    (sources.WikiFetchError("Wiki returned HTTP 403", "blocked"), "blocked", "HTTP 403"),
])
def test_rejected_images_are_recorded_as_failed_attempts(package, response, status, message):
    service = _image_service(package, {PLAN_URL: response})
    plan_id = service.image_ids[2]
    result = service.read_wiki_image(plan_id)
    assert result["status"] == status and message in result["error"]
    assert (result["url"], result["image_id"]) == (PLAN_URL, plan_id)
    assert service.get_wiki_status()["failures"] == [result]
    assert not (package / "wiki" / "images").exists()
    assert "path" not in json.loads((package / "wiki" / "manifest.json").read_text())["images"][2]


def test_unknown_image_id_and_disabled_research_do_not_fetch(package, tmp_path_factory):
    service = _image_service(package, {})
    result = service.read_wiki_image("wiki-img-missing")
    assert result["status"] == "error" and "Unknown image_id" in result["error"]
    assert service.image_calls == []
    disabled = wiki.WikiResearchService(tmp_path_factory.mktemp("disabled"),
                                        image_fetcher=lambda _: pytest.fail("disabled fetch"))
    assert disabled.read_wiki_image("wiki-img-missing") == {"status": "disabled"}
    assert disabled.get_wiki_status()["image_counts"] == {"listed": 0, "downloaded": 0, "failed": 0, "limit": 20}


def test_status_counts_listed_downloaded_and_failed_images(package):
    service = _image_service(package, {MAP_ORIGINAL: sources.FetchResult(_picture(600, 400), MAP_ORIGINAL, "image/png")})
    assert service.get_wiki_status()["image_counts"] == {"listed": 3, "downloaded": 0, "failed": 0, "limit": 20}
    service.read_wiki_image(service.image_ids[0])
    service.read_wiki_image(service.image_ids[2])
    status = service.get_wiki_status()
    assert status["image_counts"] == {"listed": 3, "downloaded": 1, "failed": 1, "limit": 20}
    assert [image["id"] for image in status["downloaded_images"]] == [service.image_ids[0]]
    assert status["counts"]["failures"] == 1
    # A later successful download clears the image from the failed count but keeps the attempt history.
    service.image_fetcher = lambda url: sources.FetchResult(_picture(600, 400), url, "image/png")
    assert service.read_wiki_image(service.image_ids[2])["status"] == "ok"
    status = service.get_wiki_status()
    assert status["image_counts"] == {"listed": 3, "downloaded": 2, "failed": 0, "limit": 20}
    assert status["counts"]["failures"] == 1


def test_image_shared_by_two_pages_is_listed_once(package):
    service = _image_service(package, {})
    other = "https://game.example.org/wiki/World_map"
    service.fetcher = lambda _: sources.FetchResult(
        b'<main><h1>World map</h1><p>Overview.</p><img src="/images/Switch_plan.png" width="640"></main>', other)
    assert service.read_wiki_page(other)["source"]["image_ids"] == [service.image_ids[2]]
    images = service.get_wiki_status()
    assert images["image_counts"]["listed"] == 3
    assert json.loads((package / "wiki" / "manifest.json").read_text())["images"][2]["page_url"] == LEVEL_URL


def test_image_fetch_uses_the_public_fetch_path_with_an_image_accept_header(monkeypatch):
    seen = {}

    def fetch(url, *, accept):
        seen.update(url=url, accept=accept)
        return sources.FetchResult(b"", url, "image/png")

    monkeypatch.setattr(sources, "fetch_public_url", fetch)
    sources.fetch_wiki_image(PLAN_URL)
    assert seen["url"] == PLAN_URL and seen["accept"].startswith("image/")


def test_https_requests_send_a_host_header_without_the_default_port():
    # Fandom's image CDN answers 404 to "Host: static.wikia.nocookie.net:443".
    connection = sources._PublicConnection("static.example.org", 443, ["93.184.216.34"], True)
    sent = []
    connection.send = sent.append
    connection.request("GET", "/images/Map.png")
    assert b"Host: static.example.org\r\n" in sent[0]
