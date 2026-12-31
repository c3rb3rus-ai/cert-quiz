"""obolus/serve.py serves only its allow-listed folders."""

import importlib.util
from pathlib import Path

SERVE = Path(__file__).resolve().parent.parent / "obolus" / "serve.py"
spec = importlib.util.spec_from_file_location("obolus_serve", SERVE)
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)


def test_app_files_resolve():
    assert serve.resolve("/").name == "index.html"
    assert serve.resolve("/engine/skillmap.mjs").name == "skillmap.mjs"
    assert serve.resolve("/content/linux.json").name == "linux.json"
    assert serve.resolve("/vendor/xterm.js").name == "xterm.js"


def test_nothing_outside_the_allow_list_is_served():
    for path in (
        "/../cq_core.py",
        "/engine/../../cq_core.py",
        "/content/../../.git/config",
        "/vendor/../../tests/conftest.py",
        "/serve.py",
        "/engine/skillmap.test.mjs",
        "/nope.html",
    ):
        assert serve.resolve(path) is None, path


def test_csp_blocks_other_origins_and_inline_script():
    assert "default-src 'none'" in serve.CSP
    assert "script-src 'self' 'wasm-unsafe-eval';" in serve.CSP
    assert "unsafe-inline" not in serve.CSP.split("style-src")[0]
