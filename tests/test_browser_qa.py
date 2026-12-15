"""Track S browser QA regressions.

Found by rendered-page inspection at desktop and 375px widths:
email/search inputs missed the shared input styling, API docs code
blocks overflowed narrow screens, the bad-score color was below AA
contrast on panels, and several tap targets were under 44px.
"""

import io
import re
from pathlib import Path

import pytest

from app import create_app

CSS = Path("static/style.css").read_text()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def _rule(selector):
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, f"missing CSS rule for {selector}"
    return match.group(1)


def _contrast(foreground, background):
    def luminance(hex_color):
        channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        channels = [
            c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    high = max(luminance(foreground), luminance(background))
    low = min(luminance(foreground), luminance(background))
    return (high + 0.05) / (low + 0.05)


def test_email_and_search_inputs_share_text_input_styling():
    # Every input type used in templates must be covered by the shared
    # 16px / 44px rule, or it renders unstyled and zooms on iOS focus.
    used = set()
    for template in Path("templates").glob("*.html"):
        used.update(re.findall(r'type="([a-z]+)"', template.read_text()))
    styled = set(re.findall(r'input\[type="([a-z]+)"\]', CSS))
    assert {"email", "search", "text", "password", "file", "number"} <= styled
    assert used - styled <= {"hidden", "submit", "button", "checkbox", "radio"}


def test_code_blocks_scroll_instead_of_overflowing():
    rule = _rule("pre")
    assert "overflow-x: auto" in rule
    assert "max-width: 100%" in rule


def test_long_table_values_wrap():
    assert "overflow-wrap: anywhere" in _rule(".table td")


def test_score_bad_meets_aa_on_panel_and_body():
    # Colors are palette tokens now; resolve --fail-text from :root.
    assert "color: var(--fail-text)" in _rule(".score-bad")
    color = re.search(r"--fail-text: (#[0-9a-f]{6});", CSS).group(1)
    assert _contrast(color, "#26303d") >= 4.5
    assert _contrast(color, "#171e28") >= 4.5


def test_small_buttons_and_footer_links_are_tap_sized():
    assert "min-height: 44px" in _rule(".btn-small")
    # Track AP rendered proof measured 0.625rem at 41px tall.
    assert "padding: 0.75rem 0.25rem" in _rule(".foot a")
    assert "min-height: 44px" in _rule(".settings-form label.inline")


def test_public_pages_render_with_one_h1(client):
    for path in ["/", "/check", "/api-docs", "/changelog", "/privacy", "/terms"]:
        body = client.get(path).get_data(as_text=True)
        assert len(re.findall(r"<h1[ >]", body)) == 1, path
        assert 'name="viewport"' in body, path


def test_checker_csv_and_xlsx_flows(client):
    dirty = b"order_id,amount\n1,10\n2,-5\n"
    resp = client.post(
        "/check",
        data={"file": (io.BytesIO(dirty), "dirty.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    for kind in ["clean", "bad", "violations"]:
        assert f'data-download="{kind}"' in body

    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["order_id", "amount"])
    sheet.append([1, 10])
    sheet.append([2, -3])
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    resp = client.post(
        "/check",
        data={"file": (buffer, "dirty.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200


def test_signup_sample_share_logged_out_flow(app, client):
    client.post(
        "/register", data={"username": "qa_flow", "password": "password123", "accept_beta": "1", "accept_limits": "1"}
    )
    resp = client.post("/datasets/sample")
    assert resp.status_code == 302
    run_path = resp.headers["Location"]
    assert client.get(run_path).status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/digest").status_code == 200
    assert client.get("/account").status_code == 200

    resp = client.post(run_path + "/share", data={"expires_days": "7"})
    assert resp.status_code == 200
    match = re.search(r"/share/([A-Za-z0-9_-]+)", resp.get_data(as_text=True))
    assert match
    anonymous = app.test_client()
    share = anonymous.get("/share/" + match.group(1))
    assert share.status_code == 200
    downloads = re.findall(
        r'href="(/share/[^"]+)"', share.get_data(as_text=True)
    )
    assert downloads
    for download in downloads:
        assert anonymous.get(download).status_code == 200
