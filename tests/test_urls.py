"""Only http(s) URLs may be opened. A file: or ftp: URL in config must be refused,
because urllib would happily read a local file and send it as a "model reply"."""
import pytest

import cq_access as acc
import cq_core as core


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://host/x", "host:8080"])
def test_model_url_must_be_http(monkeypatch, url):
    monkeypatch.setenv("JSAI_X3_URL", url)
    with pytest.raises(core.ProviderError):
        core.Provider("x3")


def test_model_url_http_is_fine(monkeypatch):
    monkeypatch.setenv("JSAI_X3_URL", "http://127.0.0.1:8080/v1")
    assert core.Provider("x3").endpoint == "http://127.0.0.1:8080/v1/chat/completions"


def test_access_certs_url_must_be_http(monkeypatch):
    monkeypatch.setenv("CERT_QUIZ_ACCESS_CERTS_URL", "file:///etc/passwd")
    with pytest.raises(acc.AccessError):
        acc.AccessVerifier("team", "aud")
