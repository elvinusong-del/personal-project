"""
데이터 유틸: Instrument 정의, CSV -> Bar 변환, Parquet catalog 저장.

CSV 형식: timestamp, open, high, low, close, volume
  - timestamp 는 bar OPEN 시각 (UTC). ts_init 은 bar CLOSE 시각으로 보정한다 (look-ahead 방지).
"""

from pathlib import Path

import pandas as pd

from nautilus_trader.model import (
    Bar,
    BarType,
    Currency,
    Equity,
    InstrumentId,
    Price,
    Quantity,
    Symbol,
)
from nautilus_trader.persistence import ParquetDataCatalog

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
CATALOG_DIR = PROJECT_ROOT / "catalog"
RESULTS_DIR = PROJECT_ROOT / "results"

_NS = 1_000_000_000
_STEP_NS = {"SECOND": _NS, "MINUTE": 60 * _NS, "HOUR": 3600 * _NS, "DAY": 86400 * _NS}


def make_equity(instrument_id: str, currency: str = "USD", price_precision: int = 2) -> Equity:
    """주식/ETF instrument. 예: make_equity("SPY.ARCX")"""
    iid = InstrumentId.from_str(instrument_id)
    return Equity(
        instrument_id=iid,
        raw_symbol=Symbol(iid.symbol.value),
        currency=Currency.from_str(currency),
        price_precision=price_precision,
        price_increment=Price(10**-price_precision, price_precision),
        lot_size=Quantity.from_int(1),
        ts_event=0,
        ts_init=0,
    )


def bar_interval_ns(bar_type: BarType) -> int:
    spec = bar_type.spec
    agg = str(spec.aggregation).split(".")[-1]
    return spec.step * _STEP_NS[agg]


def load_bars(path: str | Path, instrument: Equity, bar_type: BarType) -> list[Bar]:
    """원본 OHLCV 파일(.csv 또는 .parquet) -> Nautilus Bar 리스트."""
    path = Path(path)
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    if "timestamp" not in df.columns:  # parquet 은 timestamp 가 index 인 경우가 많다
        df = df.reset_index().rename(columns={df.index.name or "index": "timestamp"})
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp")

    interval = bar_interval_ns(bar_type)
    bars = []
    for r in df.itertuples(index=False):
        ts_open = int(r.timestamp.value)
        bars.append(
            Bar(
                bar_type=bar_type,
                open=instrument.make_price(r.open),
                high=instrument.make_price(r.high),
                low=instrument.make_price(r.low),
                close=instrument.make_price(r.close),
                volume=Quantity.from_int(int(r.volume)),
                ts_event=ts_open,
                ts_init=ts_open + interval,  # bar close time
            )
        )
    return bars


def write_to_catalog(instrument: Equity, bars: list[Bar], path: Path = CATALOG_DIR) -> ParquetDataCatalog:
    catalog = ParquetDataCatalog(str(path))
    catalog.write_instruments([instrument])
    catalog.write_bars(bars)
    return catalog


load_csv_bars = load_bars  # 하위 호환
