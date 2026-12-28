"""The Net Period Surplus box has one source: /api/status (this month, after loan interest)."""
from pathlib import Path


def test_only_the_status_loader_fills_the_surplus_box():
    page = (Path(__file__).resolve().parent.parent / "frontend/index.html").read_text(encoding="utf-8")
    assert page.count("getElementById('hud-surplus')") == 1
    loader = page.split("async function loadStatusHUD()")[1].split("async function ")[0]
    assert "getElementById('hud-surplus')" in loader


def test_income_tab_names_both_surpluses():
    page = (Path(__file__).resolve().parent.parent / "frontend/index.html").read_text(encoding="utf-8")
    for label in ("Loan interest this month", "Net Period Surplus (after loan interest)", "Surplus to date (before loan interest)"):
        assert page.count(label) == 1
