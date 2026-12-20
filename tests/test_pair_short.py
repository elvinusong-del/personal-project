"""PairShort 전략 테스트 (정답을 아는 가짜 데이터로 확인).

    uv run pytest tests/test_pair_short.py -v

가짜 데이터: 5분봉, SOXL 은 하루 +1%, SOXS 는 하루 -1% 로 매끄럽게 움직임.
펀딩비 8시간마다 +0.01% (숏이 받음). 수수료 0.
"""

from datetime import timedelta
from decimal import Decimal

import pandas as pd
import pytest

from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.common import LogLevel
from nautilus_trader.config import BacktestEngineConfig, LoggerConfig
from nautilus_trader.execution import BestPriceFillModel, MakerTakerFeeModel
from nautilus_trader.model import (
    AccountType, AssetClass, Bar, BarType, Currency, FundingRateUpdate, InstrumentId,
    Money, OmsType, PerpetualContract, Price, Quantity, Symbol, Venue,
)

from quant.strategies.pair_short import PairShort, PairShortConfig

USDT = Currency.from_str("USDT")
NS_MIN = 60 * 1_000_000_000
START = pd.Timestamp("2026-09-15", tz="UTC")      # 데이터 시작
ENTRY = pd.Timestamp("2026-09-16 00:30", tz="UTC")  # 첫 진입 (펀딩 정산 00:00 과 30분 비킴)
DAYS = 12


def make_perp(sym: str) -> PerpetualContract:
    return PerpetualContract(
        instrument_id=InstrumentId.from_str(f"{sym}-USDT-SWAP.OKX"), raw_symbol=Symbol(f"{sym}-USDT-SWAP"),
        underlying=sym, asset_class=AssetClass.EQUITY, quote_currency=USDT, settlement_currency=USDT,
        is_inverse=False, price_precision=2, size_precision=2,
        price_increment=Price.from_str("0.01"), size_increment=Quantity.from_str("0.01"),
        ts_event=0, ts_init=0, margin_init=Decimal(0), margin_maint=Decimal(0),
    )


def make_bars(inst, p0: float, daily: float) -> tuple[BarType, list[Bar]]:
    bt = BarType.from_str(f"{inst.id}-5-MINUTE-LAST-EXTERNAL")
    bars = []
    for i in range(DAYS * 288):
        t = START.value + i * 5 * NS_MIN
        o = p0 * (1 + daily) ** (i / 288)
        c = p0 * (1 + daily) ** ((i + 1) / 288)
        hi, lo = inst.make_price(max(o, c)), inst.make_price(min(o, c))
        bars.append(Bar(bt, inst.make_price(o), hi, lo, inst.make_price(c), inst.make_qty(1_000_000), t, t + 5 * NS_MIN))
    return bt, bars


def make_funding(inst, rate: str) -> list[FundingRateUpdate]:
    out = []
    for h in range(8, DAYS * 24 + 1, 8):
        settle = START.value + h * 60 * NS_MIN
        out.append(FundingRateUpdate(inst.id, Decimal(rate), settle - NS_MIN, settle - NS_MIN, next_funding_ns=settle))
    return out


@pytest.fixture(scope="module")
def run():
    a, b = make_perp("SOXL"), make_perp("SOXS")
    bt_a, bars_a = make_bars(a, 50.0, +0.01)
    bt_b, bars_b = make_bars(b, 40.0, -0.01)
    eng = BacktestEngine(BacktestEngineConfig(logging=LoggerConfig(stdout_level=LogLevel.ERROR)))
    eng.add_venue(
        venue=Venue("OKX"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        starting_balances=[Money(10_000, USDT)], base_currency=USDT, default_leverage=Decimal(1),
        fill_model=BestPriceFillModel(),
        fee_model=MakerTakerFeeModel(maker_rate=Decimal(0), taker_rate=Decimal(0)),
    )
    for inst in (a, b):
        eng.add_instrument(inst)
    eng.add_data(bars_a + bars_b)
    eng.add_data(make_funding(a, "0.0001") + make_funding(b, "0.0001"))
    strat = PairShort(PairShortConfig(
        leg_a=a.id, leg_b=b.id, bar_type_a=bt_a, bar_type_b=bt_b, start_time=ENTRY.to_pydatetime(),
    ))
    eng.add_strategy(strat)
    eng.run()
    fills = eng.generate_order_fills_report()
    acct = eng.generate_account_report(venue=Venue("OKX"))
    yield strat, fills, acct, (bars_a, bars_b)
    eng.dispose()


def test_rebalance_times(run):
    """첫 진입은 09-16 00:30, 그 뒤 정확히 120시간 간격 (0일, 5일, 10일 -> 3회)."""
    strat, *_ = run
    times = [pd.Timestamp(r["ts"], tz="UTC") for r in strat.rebalances]
    assert times == [ENTRY, ENTRY + timedelta(days=5), ENTRY + timedelta(days=10)]


def test_first_entry_is_half_capital_each(run):
    """첫 진입: 자본 10,000 -> 종목당 5,000 USDT 숏."""
    strat, *_ = run
    r = strat.rebalances[0]
    assert r["equity"] == pytest.approx(10_000)
    assert r["SOXL_qty_target"] * r["SOXL_price"] == pytest.approx(-5_000)
    assert r["SOXS_qty_target"] * r["SOXS_price"] == pytest.approx(-5_000)


def test_uses_price_at_rebalance_time(run):
    """리밸런싱 가격 = 그 시각에 끝난 5분봉의 종가 (미래 가격을 쓰지 않음)."""
    strat, _, _, (bars_a, _) = run
    for r in strat.rebalances:
        closed = [b for b in bars_a if b.ts_init <= r["ts"]]
        assert r["SOXL_price"] == pytest.approx(closed[-1].close.as_double())


def test_fills_at_rebalance_price(run):
    """주문은 리밸런싱 시각에, 그 시각 가격으로 체결된다 (BestPriceFillModel)."""
    strat, fills, *_ = run
    assert len(fills) == 2 * len(strat.rebalances)
    for r in strat.rebalances:
        at = fills[pd.to_datetime(fills["ts_last"], utc=True) == pd.Timestamp(r["ts"], tz="UTC")]
        assert len(at) == 2
        for _, f in at.iterrows():
            tag = f["instrument_id"].split("-")[0]
            assert float(f["avg_px"]) == pytest.approx(r[f"{tag}_price"], abs=0.011)


def test_rebalance_restores_equal_notional(run):
    """리밸런싱 뒤 두 종목의 숏 금액이 다시 '자본 ÷ 2' 로 같아진다 (수량 단위 0.01 반올림 오차만 허용)."""
    strat, *_ = run
    for r in strat.rebalances[1:]:
        for tag in ("SOXL", "SOXS"):
            assert abs(r[f"{tag}_qty_target"]) * r[f"{tag}_price"] == pytest.approx(r["target_notional"], abs=1.0)
        # 5일 사이 가격이 움직였으니, 리밸런싱 직전 금액은 목표와 달랐어야 한다 (= 실제로 다시 맞춘 것)
        assert abs(r["SOXL_qty_before"]) * r["SOXL_price"] != pytest.approx(r["target_notional"], abs=1.0)


def test_compounding_equity(run):
    """두 번째 리밸런싱의 목표 금액은 고정 5,000 이 아니라 그 시점 자본 ÷ 2."""
    strat, *_ = run
    r = strat.rebalances[1]
    assert r["target_notional"] == pytest.approx(r["equity"] / 2)
    assert r["equity"] != pytest.approx(10_000, abs=1.0)


def test_funding_is_received(run):
    """펀딩비 +0.01% 를 숏 두 개(각 5,000 USDT)가 8시간마다 받는다 -> 한 번에 약 1.0 USDT."""
    _, _, acct, _ = run
    total = acct["total"].astype(float)
    at_entry = total[total.index <= ENTRY].iloc[-1]                                     # 09-16 00:30 진입 직후
    at_0800 = total[total.index <= ENTRY.normalize() + timedelta(hours=8)].iloc[-1]     # 09-16 08:00 펀딩 직후
    assert at_0800 - at_entry == pytest.approx(2 * 5_000 * 0.0001, rel=0.05)


def test_no_funding_before_entry(run):
    """00:30 진입이라 그 전 00:00 펀딩은 받지 않는다 (진입 직후 잔고 = 시작 자본 그대로, 수수료 0)."""
    _, _, acct, _ = run
    total = acct["total"].astype(float)
    assert total[total.index <= ENTRY].iloc[-1] == pytest.approx(10_000)
