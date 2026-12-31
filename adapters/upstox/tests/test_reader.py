"""The Upstox reader: read only, exact numbers, the token goes to one address and nowhere else.
Built from the documented answers. No test uses the network."""

from __future__ import annotations

import base64
import gzip
import io
import json
import tracemalloc
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_adapter_upstox import Refused, Unavailable, UpstoxReader, check

pytestmark = [pytest.mark.req("V3-14.03", "V3-15.01"), pytest.mark.at("AT-03")]


def _token(**claims: Any) -> str:
    """Shaped like Upstox's, with nothing of a real one."""
    made = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"not-a-real-header.{made}.not-a-real-signature"


def _ending(**after: int) -> str:
    return _token(exp=int((datetime.now(UTC) + timedelta(**after)).timestamp()))


TOKEN = _ending(days=365)
NOW = datetime(2026, 12, 31, 6, tzinfo=UTC)
RELIANCE, HDFC = check.COMPANIES[:2]


def _ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 18, 29, 59, tzinfo=UTC).timestamp() * 1000)


def _future(exchange: str, number: int, isin: str, expiry: int) -> dict[str, Any]:
    return {
        "segment": f"{exchange}_FO", "instrument_type": "FUT", "expiry": expiry,
        "instrument_key": f"{exchange}_FO|{number}", "underlying_key": f"{exchange}_EQ|{isin}",
    }  # fmt: skip


LISTS: dict[str, list[Any]] = {
    "NSE": [
        *({"segment": "NSE_EQ", "instrument_type": "EQ", "isin": i, "instrument_key": f"NSE_EQ|{i}"} for i in (RELIANCE, HDFC, "INE000000000")),
        _future("NSE", 1, RELIANCE, _ms(2026, 12, 29)),  # has ended
        _future("NSE", 2, RELIANCE, _ms(2027, 2, 23)),
        _future("NSE", 3, RELIANCE, _ms(2027, 1, 27)),
        {"segment": "NSE_FO", "instrument_type": "CE", "instrument_key": "NSE_FO|9"}, "odd", {},
    ],
    "BSE": [{"segment": "BSE_EQ", "instrument_type": "A", "isin": RELIANCE, "instrument_key": f"BSE_EQ|{RELIANCE}"}],
}  # fmt: skip


def _quote(key: str, bid: str = "2500.05", ask: str = "2500.10") -> str:
    return (
        f'{{"instrument_token":"{key}","timestamp":"2026-12-31T11:29:50.099+05:30","last_price":2500.0499999999997,'
        f'"depth":{{"buy":[{{"quantity":75,"price":{bid},"orders":3}}],"sell":[{{"quantity":10,"price":{ask},"orders":1}}]}}}}'
    )  # fmt: skip


class Upstox:
    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.status = 200
        self.quotes: str | None = None
        self.list_body: bytes | None = None
        self.list_status = 200
        self.list_headers: dict[str, str] = {}
        self.reader = UpstoxReader(TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(self._answer)))  # fmt: skip

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if request.url.host == "assets.upstox.com":
            rows = LISTS[request.url.path.rsplit("/", 1)[1].removesuffix(".json.gz")]
            return httpx.Response(self.list_status, headers=self.list_headers, content=self.list_body or gzip.compress(json.dumps(rows).encode()))  # fmt: skip
        keys = request.url.params["instrument_key"].split(",")
        body = self.quotes or '{{"status":"success","data":{{{}}}}}'.format(",".join(f'"x{n}":{_quote(k)}' for n, k in enumerate(keys)))  # fmt: skip
        return httpx.Response(self.status, content=body.encode())


@pytest.fixture
def upstox() -> Upstox:
    return Upstox()


async def test_it_only_reads_and_the_token_goes_to_the_quotes_alone(upstox: Upstox) -> None:
    await check.report(upstox.reader, clock=lambda: NOW)
    assert [(r.method, r.url.host) for r in upstox.asked] == [
        ("GET", "assets.upstox.com"), ("GET", "assets.upstox.com"), ("GET", "api.upstox.com"),
    ]  # fmt: skip
    assert upstox.asked[2].url.path == "/v2/market-quote/quotes"
    assert upstox.asked[2].headers["authorization"] == f"Bearer {TOKEN}"
    assert not any("authorization" in r.headers for r in upstox.asked[:2])
    assert not any(TOKEN in str(r.url) for r in upstox.asked)
    assert TOKEN not in repr(upstox.reader)


async def test_prices_are_exact_and_an_empty_side_is_empty(upstox: Upstox) -> None:
    empty = _quote("B", bid="0", ask="0")
    upstox.quotes = f'{{"data":{{"a":{_quote("A")},"b":{empty},"c":{_quote("NOT-ASKED")},"d":7,"e":{{"instrument_token":"E"}}}}}}'
    found = await upstox.reader.quotes(["A", "B", "E"])
    assert set(found) == {"A", "B", "E"}
    assert (found["A"].bid, found["A"].bid_size, found["A"].ask) == (Decimal("2500.05"), 75, Decimal("2500.10"))  # fmt: skip
    assert found["A"].as_of == datetime(2026, 12, 31, 5, 59, 50, 99000, tzinfo=UTC)
    assert found["B"].bid is found["B"].ask is found["B"].bid_size is None
    assert found["E"].as_of is None


async def test_the_report_says_what_was_read_and_no_price(upstox: Upstox) -> None:
    result = await check.report(upstox.reader, clock=lambda: NOW)
    asked = upstox.asked[2].url.params["instrument_key"].split(",")
    assert set(asked) == {f"NSE_EQ|{RELIANCE}", f"NSE_EQ|{HDFC}", f"BSE_EQ|{RELIANCE}", "NSE_FO|3"}
    assert result["NSE shares"] == {"asked_for": 2, "answered": 2, "with_bid_and_ask": 2, "oldest_seconds": 9}  # fmt: skip
    assert result["NSE futures"]["answered"] == 1 and result["BSE futures"]["asked_for"] == 0
    assert "2500" not in json.dumps(result)


@pytest.mark.parametrize(("status", "error"), [(401, Refused), (403, Unavailable), (429, Unavailable), (500, Unavailable), (302, Unavailable)])  # fmt: skip
async def test_a_bad_answer_is_an_error_without_its_content(upstox: Upstox, status: int, error: type[Exception]) -> None:  # fmt: skip
    upstox.status, upstox.quotes = status, f'{{"why":"{TOKEN}"}}'
    with pytest.raises(error) as raised:
        await upstox.reader.quotes(["A"])
    assert str(raised.value) == f"status {status}"


@pytest.mark.parametrize("body", [b"plain", gzip.compress(b"[]")[:-9], gzip.compress(b"{}"), gzip.compress(b"no"), gzip.compress(b"[{},]"), gzip.compress(b"[{}] {}"), gzip.compress(b"[{} {}]"), gzip.compress(b"[NaN]"), gzip.compress(b"[\xff]"), gzip.compress(b"[\"" + b"x" * 3_000_000)])  # fmt: skip
async def test_a_broken_list_is_refused(upstox: Upstox, body: bytes) -> None:
    upstox.list_body = body
    with pytest.raises(Unavailable):
        await upstox.reader.listed("NSE")


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_public_list_does_not_blame_the_token(upstox: Upstox, status: int) -> None:
    upstox.list_status = status
    with pytest.raises(Unavailable) as raised:
        await upstox.reader.listed("NSE")
    assert not isinstance(raised.value, Refused)


async def test_a_list_reads_the_same_when_the_server_declares_its_gzip(upstox: Upstox) -> None:
    plain = await upstox.reader.listed("NSE")
    upstox.list_headers = {"content-encoding": "gzip"}
    assert await upstox.reader.listed("NSE") == plain and len(plain) == 6


async def test_a_list_of_every_option_stays_small_in_memory(upstox: Upstox) -> None:
    """100,000 rows took 282 MB as objects, in a container of 384 MB that also runs the live
    data service. Read one at a time they need a few."""
    share = f'{{"segment":"NSE_EQ","instrument_type":"EQ","isin":"{RELIANCE}","instrument_key":"NSE_EQ|é%d"}}'
    option = '{"segment":"NSE_FO","instrument_type":"CE","instrument_key":"NSE_FO|%d","strike_price":2500.5,"name":"' + "x" * 300 + '"}'  # fmt: skip
    rows = (share % n if n % 1000 == 0 else option % n for n in range(100_000))
    upstox.list_body = gzip.compress(("[" + ",\n".join(rows) + "]").encode(), 1)
    tracemalloc.start()
    try:
        found = await upstox.reader.listed("NSE")
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert [i.key for i in found] == [f"NSE_EQ|é{n}" for n in range(0, 100_000, 1000)]
    assert most < 16 * 1024 * 1024


async def test_a_list_that_unpacks_to_too_much_is_refused(
    upstox: Upstox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("aadhi_adapter_upstox.reader._MOST_UNPACKED", 1_000_000)
    upstox.list_body = gzip.compress(b"[" + b" " * 2_000_000 + b"]")
    with pytest.raises(Unavailable, match="too large"):
        await upstox.reader.listed("NSE")


@pytest.mark.parametrize(
    ("typed", "outcome", "code"),
    [("", None, 2), ("two words, no token here", None, 2), (_ending(hours=20), None, 2), (_ending(days=6), None, 2), (_ending(days=-1), None, 2), (_token(sub="x"), None, 2), (_token(exp="soon"), None, 2), (_token(exp=10**30), None, 2), ("x" * 40, None, 2),
     (TOKEN, Refused("status 401"), 3), (TOKEN, Unavailable("status 500"), 1), (TOKEN, {"token": "accepted"}, 0)],
)  # fmt: skip
def test_the_command_says_how_it_ended_and_never_the_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], typed: str, outcome: Any, code: int,
) -> None:  # fmt: skip
    async def answered(reader: UpstoxReader, **_: Any) -> Any:
        assert outcome is not None, "Upstox is not asked"
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(check, "report", answered)
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{typed}\n"))
    assert check.main() == code
    printed = capsys.readouterr()
    said = json.loads(printed.out)
    assert said["token"] and (not typed or typed not in printed.out + printed.err)
    if code == 0:
        assert (
            date.fromisoformat(said["token_ends_on"])
            > (datetime.now(UTC) + timedelta(days=360)).date()
        )
