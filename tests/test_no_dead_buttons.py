"""The page must not call API routes the server no longer has (a dead button looks broken)."""
from pathlib import Path


def test_page_does_not_call_removed_test_alert_route():
    html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "/api/alerts/test" not in html
