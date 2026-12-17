"""Track AN: print identity, server print date, share QR code."""

import datetime
import re

import pytest

import monitor
import print_identity
import ingest_account
import recurring
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {"name": "amount", "type": "number", "required": True,
         "min": 0},
    ],
}
DIRTY = "order_id,amount\n1,10\n2,-5\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(
        ingest_account, "ingest_limiter", recurring.KeyRateLimiter())
    monkeypatch.setattr(
        ingest_account, "account_ingest_limiter",
        recurring.KeyRateLimiter(limit=120))


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register",
                data={"username": "owner", "password": "password123"})
    return client


@pytest.fixture
def shared(app, client, db):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(db, user["id"], "orders", CONTRACT)
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), DIRTY, "dirty.csv")
    page = client.post(
        f"/runs/{run_id}/share", data={"expires_days": "7"}
    ).get_data(as_text=True)
    url = re.search(r'value="(http[^"]+/share/[^"]+)"', page).group(1)
    path = url.split("localhost", 1)[1]
    return run_id, path


def test_verification_code_deterministic_and_specific():
    code = print_identity.verification_code(42, 87.5)
    assert code == print_identity.verification_code(42, 87.5)
    assert re.fullmatch(r"DW-[A-Z2-7]{4}-[A-Z2-7]{4}", code)
    assert code != print_identity.verification_code(43, 87.5)
    assert code != print_identity.verification_code(42, 87.6)
    # Score formatting is canonical: 87.50 is the same run score.
    assert code == print_identity.verification_code(42, 87.50)
    # Every printed identity field is bound into the code.
    bound = print_identity.verification_code(
        42, 87.5, "orders", 1, "2026-12-13T00:00:00")
    assert bound != print_identity.verification_code(
        42, 87.5, "payroll", 1, "2026-12-13T00:00:00")
    assert bound != print_identity.verification_code(
        42, 87.5, "orders", 2, "2026-12-13T00:00:00")
    assert bound != print_identity.verification_code(
        42, 87.5, "orders", 1, "2026-12-14T00:00:00")


def _extract_payload(matrix):
    """Decode the byte-mode payload back out of a QR matrix.

    Reads the format information for the mask, unmasks the data
    modules in zigzag order, and parses the first segment. This
    is the inverse of the encoder's placement, so a placement or
    masking bug shows up as a payload mismatch.
    """
    size = len(matrix)
    version = (size - 17) // 4
    coords = [(0, 8), (1, 8), (2, 8), (3, 8), (4, 8), (5, 8),
              (7, 8), (8, 8), (8, 7), (8, 5), (8, 4), (8, 3),
              (8, 2), (8, 1), (8, 0)]
    fmt = 0
    for i, (row, col) in enumerate(coords):
        if matrix[row][col]:
            fmt |= 1 << i
    mask = ((fmt ^ 0x5412) >> 10) & 7
    function = print_identity._base_matrix(version)
    bits = []
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (col, col - 1):
                if function[row][c] is None:
                    dark = matrix[row][c]
                    if print_identity._MASKS[mask](row, c):
                        dark = not dark
                    bits.append(1 if dark else 0)
        upward = not upward
        col -= 2
    # De-interleave: data blocks first, in block order.
    _ec, groups = print_identity._BLOCKS_M[version]
    codewords = []
    for i in range(0, len(bits) // 8 * 8, 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        codewords.append(byte)
    sizes = []
    for count, size_each in groups:
        sizes.extend([size_each] * count)
    interleaved = codewords[:sum(sizes)]
    blocks = [[] for _ in sizes]
    pos = 0
    for i in range(max(sizes)):
        for b, size_each in enumerate(sizes):
            if i < size_each:
                blocks[b].append(interleaved[pos])
                pos += 1
    data = [byte for block in blocks for byte in block]
    stream = []
    for byte in data:
        for i in range(7, -1, -1):
            stream.append((byte >> i) & 1)
    assert stream[:4] == [0, 1, 0, 0]  # byte mode
    count_bits = 8 if version <= 9 else 16
    length = 0
    for bit in stream[4:4 + count_bits]:
        length = (length << 1) | bit
    payload = bytearray()
    start = 4 + count_bits
    for i in range(length):
        byte = 0
        for bit in stream[start + i * 8:start + i * 8 + 8]:
            byte = (byte << 1) | bit
        payload.append(byte)
    return bytes(payload)


@pytest.mark.parametrize("text", [
    "A",
    "https://datawatch.40.160.149.104.nip.io/share/"
    "abcDEF123-_xyzABC456defGHI789jklMNOpqr",
    "x" * 107,   # first version with version information
    "y" * 213,   # largest payload at level M, version 10
])
def test_qr_payload_round_trips(text):
    matrix = print_identity.qr_matrix(text)
    assert _extract_payload(matrix) == text.encode()


def test_qr_structure_and_limits():
    matrix = print_identity.qr_matrix("https://example.com/share/x")
    size = len(matrix)
    assert size % 4 == 1 and 21 <= size <= 57
    # Finder pattern corners and the dark module.
    assert matrix[0][0] and matrix[0][6] and matrix[6][0]
    assert not matrix[1][1] and matrix[3][3]
    assert matrix[size - 8][8]
    svg = print_identity.qr_svg(
        "https://example.com/share/x", "QR code for this share link")
    assert 'class="qr-code"' in svg and 'role="img"' in svg
    assert "QR code for this share link" in svg
    with pytest.raises(ValueError):
        print_identity.qr_matrix("z" * 214)


def test_server_rendered_print_date(app):
    page = app.test_client().get("/").get_data(as_text=True)
    today = datetime.datetime.now(datetime.timezone.utc)
    expected = today.strftime("Printed %Y-%m-%d UTC")
    assert f'class="print-date sr-only" aria-hidden="true">' \
        f"{expected}</span>" in page


def test_run_page_identity_block(client, db, shared):
    run_id, _path = shared
    run = store.get_run(db, run_id)
    page = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert 'class="print-identity"' in page
    assert "<dt>Dataset</dt><dd>orders</dd>" in page
    assert f"<dt>Run</dt><dd>#{run_id}" in page
    assert "<dt>Contract</dt><dd>v1</dd>" in page
    code = print_identity.verification_code(
        run_id, run["score"], "orders",
        run.get("contract_version_no"), run["created_at"])
    assert f"<code>{code}</code>" in page
    assert "matching aid" in page


def test_share_page_identity_qr_and_expiry(app, db, shared):
    run_id, path = shared
    run = store.get_run(db, run_id)
    link = store.list_share_links(db, run_id)[0]
    page = app.test_client().get(path).get_data(as_text=True)
    assert 'class="print-identity"' in page
    assert "<dt>Dataset</dt><dd>orders</dd>" in page
    code = print_identity.verification_code(
        run_id, run["score"], "orders",
        run.get("contract_version_no"), run["created_at"])
    assert f"<code>{code}</code>" in page
    # Share URL and expiry sit together in the identity block,
    # and the QR figure prints with its expiry caption.
    assert "Share link:" in page and path in page
    expiry = link["expires_at"][:16].replace("T", " ")
    assert page.count(expiry) >= 2
    assert 'class="share-qr"' in page
    assert 'class="qr-code"' in page
    assert "Scan to open this share link" in page
    # The print date is on the share page too, server-rendered.
    today = datetime.datetime.now(datetime.timezone.utc)
    assert today.strftime("Printed %Y-%m-%d UTC") in page


def test_share_url_ignores_spoofed_host(app, shared):
    _run_id, path = shared
    page = app.test_client().get(
        path, headers={"Host": "evil.example"}).get_data(as_text=True)
    assert "evil.example" not in page
    assert "https://datawatch.40.160.149.104.nip.io" + path in page
