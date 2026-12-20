"""Step 3-B: OKX 주식 무기한 선물 6종의 상품 정의 + 5분봉 + 펀딩비 이력 -> Nautilus catalog.

    uv run python scripts/download_okx_pairs.py

- 상품 정의: Nautilus OKX adapter (공개 데이터라 API key 불필요, placeholder 사용)
- 5분봉: Nautilus OKX adapter `request_bars` (ts_event = 봉 시작, ts_init = 봉 끝, 미래 정보 방지)
  adapter 는 봉 약 5만 개까지만 돌려준다 -> 1분봉이면 35일치뿐, 5분봉이면 약 170일치라 충분
- 펀딩비: OKX 공개 REST `funding-rate-history` (최근 약 3개월만 제공)
  -> FundingRateUpdate(rate=realizedRate, next_funding_ns=fundingTime)
     엔진은 next_funding_ns 시각에 펀딩비를 계좌에 정산한다 (Step 2 실험으로 확인).
- 원본 펀딩비는 data/raw/okx_funding/<symbol>.csv 에도 남긴다 (확인용).
"""

import asyncio
import inspect
import json
import time
import urllib.request
from decimal import Decimal

import pandas as pd

from nautilus_trader.adapters import okx
from nautilus_trader.model import BarType, FundingRateUpdate
from nautilus_trader.persistence import ParquetDataCatalog

from quant.data import CATALOG_DIR, RAW_DIR

SYMBOLS = ["SOXL", "SOXS", "TQQQ", "SQQQ", "SKUU", "SKDD"]
START = "2026-09-15"  # 첫 진입(2026-09-16 00:00 UTC) 하루 전부터
NS_MIN = 60 * 1_000_000_000
BAR_MIN = 5  # 봉 길이(분)
FUNDING_DIR = RAW_DIR / "okx_funding"


async def _await(x):
    return await x if inspect.isawaitable(x) else x


def _get(url: str) -> list:
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            body = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
            if body.get("code") == "0":
                return body["data"]
        except Exception:
            pass
        time.sleep(1 + attempt)
    raise RuntimeError(f"OKX request failed: {url}")


def fetch_funding(inst: str) -> pd.DataFrame:
    """OKX 공개 API 를 거슬러 올라가며 펀딩비 이력 전체를 받는다."""
    rows, after = [], ""
    while True:
        url = f"https://www.okx.com/api/v5/public/funding-rate-history?instId={inst}&limit=100"
        if after:
            url += f"&after={after}"
        data = _get(url)
        if not data:
            break
        rows += data
        after = data[-1]["fundingTime"]
        time.sleep(0.15)
    df = pd.DataFrame(rows)
    df["fundingTime"] = df["fundingTime"].astype("int64")
    return df.sort_values("fundingTime").drop_duplicates("fundingTime").reset_index(drop=True)


def to_funding_updates(df: pd.DataFrame, instrument_id) -> list[FundingRateUpdate]:
    out = []
    for r in df.itertuples(index=False):
        rate = r.realizedRate if r.realizedRate not in ("", None) else r.fundingRate
        settle = int(r.fundingTime) * 1_000_000  # OKX 는 밀리초(ms), Nautilus 는 나노초(ns)
        published = settle - NS_MIN  # 정산 1분 전에 '확정 펀딩비'가 알려진 것으로 둔다
        out.append(FundingRateUpdate(instrument_id, Decimal(rate), published, published, next_funding_ns=settle))
    return out


async def main() -> None:
    client = okx.OKXHttpClient(api_key="public", api_secret="public", api_passphrase="public")
    result = await _await(client.request_instruments(okx.OKXInstrumentType.SWAP))
    instruments = result[0] if isinstance(result, tuple) else result
    client.cache_instruments(instruments)
    by_id = {str(i.id): i for i in instruments}

    catalog = ParquetDataCatalog(str(CATALOG_DIR))
    FUNDING_DIR.mkdir(parents=True, exist_ok=True)
    t0 = pd.Timestamp(START, tz="UTC")
    t1 = pd.Timestamp.now(tz="UTC").floor("min")

    for sym in SYMBOLS:
        iid = f"{sym}-USDT-SWAP.OKX"
        inst = by_id.get(iid)
        if inst is None:
            raise SystemExit(f"{iid} not found in OKX SWAP instruments")
        catalog.write_instruments([inst])

        bar_type = BarType.from_str(f"{iid}-{BAR_MIN}-MINUTE-LAST-EXTERNAL")
        bars = await _await(client.request_bars(bar_type, start=t0, end=t1))
        bars = [b for b in bars if t0.value <= b.ts_event and b.ts_init <= t1.value]  # 기간 밖 / 미완성 봉 제외
        catalog.write_bars(bars)

        fdf = fetch_funding(f"{sym}-USDT-SWAP")
        fdf.to_csv(FUNDING_DIR / f"{sym}.csv", index=False)
        funding = to_funding_updates(fdf, inst.id)
        catalog.write_funding_rate_updates(funding)

        print(f"{iid:22s} {type(inst).__name__:18s} bars={len(bars):7,d} "
              f"({pd.Timestamp(bars[0].ts_event, tz='UTC'):%m-%d %H:%M} ~ {pd.Timestamp(bars[-1].ts_event, tz='UTC'):%m-%d %H:%M})  "
              f"funding={len(funding)} ({pd.Timestamp(fdf.fundingTime.iloc[0], unit='ms', tz='UTC'):%m-%d %H:%M} ~ "
              f"{pd.Timestamp(fdf.fundingTime.iloc[-1], unit='ms', tz='UTC'):%m-%d %H:%M})")

    print(f"saved -> {CATALOG_DIR}")


if __name__ == "__main__":
    asyncio.run(main())
