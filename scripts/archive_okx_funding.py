"""OKX 펀딩비 이력을 data/raw/okx_funding/<종목>.csv 에 누적 저장한다.

    uv run python scripts/archive_okx_funding.py

- OKX 공개 REST `funding-rate-history` 는 최근 약 3개월만 돌려준다.
  -> 기존 CSV 를 지우지 않고, 새로 받은 행만 더한다 (같은 정산 시각은 새로 받은 값으로 갱신).
  -> 3개월보다 오래된 이력도 CSV 에 계속 남는다. 페이퍼 트레이딩 기간을 나중에 백테스트할 때 쓴다.
- 서버에서는 하루 한 번 자동으로 실행한다 (systemd timer, 페이퍼 트레이딩 계획서 4단계).
- catalog 에는 쓰지 않는다. 기존 백테스트 데이터를 바꾸지 않기 위해서다.
  catalog 에 넣는 것은 scripts/download_okx_pairs.py 가 한다.
"""

import json
import time
import urllib.request

import pandas as pd

from quant.data import RAW_DIR

SYMBOLS = ["SOXL", "SOXS", "TQQQ", "SQQQ", "SKUU", "SKDD"]
FUNDING_DIR = RAW_DIR / "okx_funding"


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
    """OKX 공개 API 를 거슬러 올라가며 받을 수 있는 펀딩비 이력 전체(약 3개월)를 받는다."""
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


def merge_funding_archive(sym: str, new: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """기존 CSV + 새로 받은 이력. 같은 fundingTime 은 새 값으로. (합친 표, 새로 늘어난 행 수)"""
    path = FUNDING_DIR / f"{sym}.csv"
    if path.exists():
        old = pd.read_csv(path, dtype=str)
        old["fundingTime"] = old["fundingTime"].astype("int64")
    else:
        old = new.iloc[0:0]
    merged = (pd.concat([old, new.astype({c: str for c in new.columns if c != "fundingTime"})])
              .drop_duplicates("fundingTime", keep="last")
              .sort_values("fundingTime")
              .reset_index(drop=True))
    return merged, len(merged) - len(old)


def archive(sym: str) -> pd.DataFrame:
    FUNDING_DIR.mkdir(parents=True, exist_ok=True)
    merged, added = merge_funding_archive(sym, fetch_funding(f"{sym}-USDT-SWAP"))
    merged.to_csv(FUNDING_DIR / f"{sym}.csv", index=False)
    t = pd.to_datetime(merged["fundingTime"], unit="ms", utc=True)
    print(f"{sym:5s} rows={len(merged):4d} (+{added})  {t.min():%Y-%m-%d %H:%M} ~ {t.max():%Y-%m-%d %H:%M} UTC")
    return merged


def main() -> None:
    for sym in SYMBOLS:
        archive(sym)
    print(f"saved -> {FUNDING_DIR}")


if __name__ == "__main__":
    main()
