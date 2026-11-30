from pathlib import Path

from bench_builder.webgame_static_runtime import direct_webgame_index


def _install_three_stub(root: Path) -> None:
    module = root / "node_modules" / "three" / "build" / "three.module.js"
    module.parent.mkdir(parents=True)
    module.write_text("export const Scene = class {};", encoding="utf-8")


def test_direct_webgame_leaves_existing_static_page_unchanged(tmp_path: Path) -> None:
    original = b"<!doctype html><main>old game</main>"
    (tmp_path / "index.html").write_bytes(original)

    assert direct_webgame_index(tmp_path) == original


def test_direct_webgame_injects_three_import_map_without_writing_candidate(
    tmp_path: Path,
) -> None:
    original = b"<!doctype html><html><head></head><body></body></html>"
    index = tmp_path / "index.html"
    index.write_bytes(original)
    _install_three_stub(tmp_path)

    served = direct_webgame_index(tmp_path).decode("utf-8")

    assert '"three":"/node_modules/three/build/three.module.js"' in served
    assert '"three/addons/":"/node_modules/three/examples/jsm/"' in served
    assert served.index('type="importmap"') < served.index("</head>")
    assert index.read_bytes() == original


def test_direct_webgame_preserves_candidate_owned_import_map(tmp_path: Path) -> None:
    original = (
        b'<html><head><script type="importmap">'
        b'{"imports":{"three":"./vendor/three.js"}}'
        b"</script></head></html>"
    )
    (tmp_path / "index.html").write_bytes(original)
    _install_three_stub(tmp_path)

    assert direct_webgame_index(tmp_path) == original
