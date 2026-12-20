"""
OKX 주식 무기한 선물 페어 숏 백테스트 (페어 하나씩 따로 실행).

    uv run python backtests/run_pair_short_okx.py --pair SOXL
    uv run python backtests/run_pair_short_okx.py --pair TQQQ
    uv run python backtests/run_pair_short_okx.py --pair SKUU

필요한 데이터: scripts/download_okx_pairs.py 로 catalog 에 넣은 5분봉 + 펀딩비.
결과: results/pair_short_<페어>_<시각>/ 에 Nautilus 기본 리포트 + 이 전략 전용 요약.
"""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd

from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.common import LogLevel
from nautilus_trader.config import BacktestEngineConfig, LoggerConfig
from nautilus_trader.execution import BestPriceFillModel, MakerTakerFeeModel
from nautilus_trader.model import AccountType, BarType, Currency, InstrumentId, Money, OmsType, TraderId, Venue
from nautilus_trader.persistence import ParquetDataCatalog

from quant.data import CATALOG_DIR, RESULTS_DIR
from quant.report import save_results
from quant.strategies.pair_short import PairShort, PairShortConfig

# ============================== 파트 1: 설정 ==============================
PAIRS = {"SOXL": "SOXS", "TQQQ": "SQQQ", "SKUU": "SKDD"}   # 레버리지 롱 상품 -> 짝이 되는 인버스 상품

STARTING_CAPITAL = 10_000                     # USDT, 페어마다
LEG_FRACTION = Decimal("0.5")                 # 종목당 숏 = 자본 x 0.5 (레버리지 1)
FIRST_ENTRY = datetime(2026, 9, 16, 0, 30, tzinfo=timezone.utc)
INTERVAL = timedelta(days=5)                  # 120시간
TAKER_FEE = Decimal("0.0005")                 # OKX Futures - Standard taker 0.05%
SLIPPAGE = Decimal("0.0005")                  # 가정값 0.05% (수수료에 더해서 반영)
BAR_STEP = "5-MINUTE"
# ==========================================================================


# ======================= 파트 2: catalog 에서 데이터 불러오기 =======================
def load_leg(catalog: ParquetDataCatalog, symbol: str):
    """한 종목의 상품 정보 + 5분봉 + 펀딩비를 catalog 에서 꺼낸다."""
    iid = InstrumentId.from_str(f"{symbol}-USDT-SWAP.OKX")
    instrument = catalog.instruments(instrument_ids=[str(iid)])[0]
    bar_type = BarType.from_str(f"{iid}-{BAR_STEP}-LAST-EXTERNAL")
    bars = catalog.query_bars([str(bar_type)])
    funding = catalog.query_funding_rate_updates([str(iid)])
    if not bars or not funding:
        raise SystemExit(f"{iid}: catalog 에 데이터가 없음 -> scripts/download_okx_pairs.py 먼저 실행")
    return instrument, bar_type, bars, funding


# ======================= 파트 3: 엔진·거래소 설정과 실행 =======================
def run_backtest(leg_a: str, leg_b: str):
    catalog = ParquetDataCatalog(str(CATALOG_DIR))
    inst_a, bt_a, bars_a, fund_a = load_leg(catalog, leg_a)
    inst_b, bt_b, bars_b, fund_b = load_leg(catalog, leg_b)
    usdt = Currency.from_str("USDT")

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("BACKTESTER-001"),
        logging=LoggerConfig(stdout_level=LogLevel.ERROR),
    ))
    engine.add_venue(
        venue=Venue("OKX"),
        oms_type=OmsType.NETTING,              # 종목당 포지션 하나 (숏을 늘리고 줄이는 방식)
        account_type=AccountType.MARGIN,       # 숏을 잡으려면 마진 계좌
        starting_balances=[Money(STARTING_CAPITAL, usdt)],
        base_currency=usdt,
        default_leverage=Decimal(1),
        fill_model=BestPriceFillModel(),       # 봉 가격 그대로 체결 (슬리피지는 아래 수수료에 포함)
        fee_model=MakerTakerFeeModel(maker_rate=TAKER_FEE + SLIPPAGE, taker_rate=TAKER_FEE + SLIPPAGE),
        # 지연(latency) 없음: 리밸런싱 시각 가격으로 바로 체결. 실제 체결 비용은 슬리피지 0.05% 가 대신한다.
        # (5분봉이라 1분 지연을 넣으면 다음 봉(5분 뒤) 가격으로 체결돼 노이즈만 커진다)
    )
    for inst in (inst_a, inst_b):
        engine.add_instrument(inst)
    engine.add_data(bars_a + bars_b)
    engine.add_data(fund_a + fund_b)

    strategy = PairShort(PairShortConfig(
        leg_a=inst_a.id, leg_b=inst_b.id, bar_type_a=bt_a, bar_type_b=bt_b,
        start_time=FIRST_ENTRY, interval=INTERVAL, leg_fraction=LEG_FRACTION,
    ))
    engine.add_strategy(strategy)
    engine.run()
    return engine, strategy, (bars_a, bars_b), (fund_a, fund_b)


# ========================= 파트 4: 결과 정리와 저장 =========================
def _closes(bars) -> pd.Series:
    """봉이 끝난 시각(ts_init) 기준 종가."""
    return pd.Series([b.close.as_double() for b in bars],
                     index=pd.to_datetime([b.ts_init for b in bars], utc=True))


def summarize(engine, strategy, bars, funding, leg_a: str, leg_b: str) -> dict:
    fills = engine.generate_order_fills_report()
    fills["ts"] = pd.to_datetime(fills["ts_last"], utc=True)
    fills["sym"] = fills["instrument_id"].str.split("-").str[0]
    fills["signed"] = fills["filled_qty"].astype(float) * fills["side"].map({"BUY": 1, "SELL": -1})
    fills["px"] = fills["avg_px"].astype(float)
    fills["notional"] = fills["filled_qty"].astype(float) * fills["px"]

    # --- 5분마다의 보유 수량과 가격 ---
    price = pd.DataFrame({leg_a: _closes(bars[0]), leg_b: _closes(bars[1])}).ffill()
    qty = pd.DataFrame(0.0, index=price.index, columns=[leg_a, leg_b])
    for sym in (leg_a, leg_b):
        f = fills[fills.sym == sym].groupby("ts")["signed"].sum().cumsum()
        qty[sym] = f.reindex(price.index.union(f.index)).ffill().reindex(price.index).fillna(0.0)

    # --- ① 가격 손익: 봉마다 '직전 수량 x 가격 변화' + 체결가와 봉 종가 차이 보정 ---
    price_pnl = (qty.shift().fillna(0.0) * price.diff().fillna(0.0)).sum(axis=1)
    for r in fills.itertuples():  # 체결가 -> 체결 직후 봉 종가까지의 손익 (위 계산은 봉 종가부터만 셈)
        nxt = price.index[price.index >= r.ts]
        if len(nxt):
            price_pnl[nxt[0]] += r.signed * (price.loc[nxt[0], r.sym] - r.px)

    # --- ② 펀딩비: 정산 시각의 '보유 수량 x 가격 x 펀딩비' (숏 + 양수 펀딩비 = 받음) ---
    fund_pnl = pd.Series(0.0, index=price.index)
    fund_by_leg = {}
    for sym, updates in zip((leg_a, leg_b), funding):
        total = 0.0
        for u in updates:
            t = pd.Timestamp(u.next_funding_ns, tz="UTC")
            if t not in price.index:
                continue
            amt = -qty.loc[t, sym] * price.loc[t, sym] * float(u.rate)
            fund_pnl[t] += amt
            total += amt
        fund_by_leg[sym] = total

    # --- ③ 거래 비용: 거래 금액 x (수수료 0.05% + 슬리피지 0.05%) ---
    cost = fills.groupby("ts")["notional"].sum() * float(TAKER_FEE + SLIPPAGE)
    cost_pnl = pd.Series(0.0, index=price.index)
    for t, c in cost.items():
        nxt = price.index[price.index >= t]
        if len(nxt):
            cost_pnl[nxt[0]] -= c

    equity = STARTING_CAPITAL + (price_pnl + fund_pnl + cost_pnl).cumsum()
    equity = equity[equity.index >= pd.Timestamp(FIRST_ENTRY)]
    components = pd.DataFrame({"가격 손익": price_pnl, "펀딩비": fund_pnl, "수수료+슬리피지": cost_pnl}).cumsum()
    components = components[components.index >= pd.Timestamp(FIRST_ENTRY)]

    # --- 엔진 계좌와 대조: 엔진 잔고 + 미실현 손익 = 우리가 계산한 자본 이어야 한다 ---
    engine_equity = strategy.equity()
    fee_total = float(fills["notional"].sum()) * float(TAKER_FEE)
    slip_total = float(fills["notional"].sum()) * float(SLIPPAGE)
    dd = equity / equity.cummax() - 1
    return {
        "equity": equity,
        "components": components,
        "fills": fills,
        "summary": {
            "페어": f"{leg_a}/{leg_b}",
            "기간": f"{equity.index[0]:%Y-%m-%d %H:%M} ~ {equity.index[-1]:%Y-%m-%d %H:%M} UTC",
            "리밸런싱 횟수": len(strategy.rebalances),
            "시작 자본": STARTING_CAPITAL,
            "최종 자본": round(float(equity.iloc[-1]), 2),
            "수익률 %": round((float(equity.iloc[-1]) / STARTING_CAPITAL - 1) * 100, 2),
            "최대 낙폭 %": round(float(dd.min()) * 100, 2),
            "가격 손익": round(float(price_pnl.sum()), 2),
            f"펀딩비 {leg_a}": round(fund_by_leg[leg_a], 2),
            f"펀딩비 {leg_b}": round(fund_by_leg[leg_b], 2),
            "수수료": round(-fee_total, 2),
            "슬리피지": round(-slip_total, 2),
            "총 거래 금액": round(float(fills["notional"].sum()), 2),
            "엔진 계산 최종 자본 (대조용)": round(engine_equity, 2),
        },
    }


def plot(result: dict, rebalances: pd.DataFrame, path) -> None:
    """자본 곡선(위) + 누적 손익 분해(아래). 축이 다른 두 값이라 그래프를 나눈다."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = "Malgun Gothic"      # 윈도우 한글 글꼴
    plt.rcParams["axes.unicode_minus"] = False
    ink, ink2, grid = "#191919", "#666666", "#e6e6e6"
    colors = {"가격 손익": "#257de0", "펀딩비": "#f47230", "수수료+슬리피지": "#00b894"}

    eq, comp, s = result["equity"], result["components"], result["summary"]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7.5), sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    for ax in (ax1, ax2):
        ax.grid(axis="y", color=grid, linewidth=0.8)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(ink2)
        ax.tick_params(colors=ink2, labelsize=9, length=0)
        for t in rebalances["ts"]:
            ax.axvline(t, color=grid, linewidth=0.8, zorder=0)

    ax1.plot(eq.index, eq.values, color=colors["가격 손익"], linewidth=2)
    ax1.axhline(STARTING_CAPITAL, color=ink2, linewidth=1, linestyle="--")
    ax1.set_title(f"{s['페어']} 페어 숏 — 자본 (USDT)   수익률 {s['수익률 %']:+.1f}%, 최대 낙폭 {s['최대 낙폭 %']:.1f}%",
                  loc="left", color=ink, fontsize=12)
    ax1.annotate(f"{eq.iloc[-1]:,.0f}", (eq.index[-1], eq.iloc[-1]), xytext=(6, 0),
                 textcoords="offset points", va="center", color=ink, fontsize=9)

    for name, col in comp.items():
        ax2.plot(col.index, col.values, color=colors[name], linewidth=2, label=name)
    # 끝 라벨: 값이 가까우면 겹치므로 세로로 최소 간격을 두고 배치
    ends = sorted(((col.iloc[-1], name) for name, col in comp.items()), reverse=True)
    span = max(1.0, float(comp.max().max() - comp.min().min()))
    placed = []
    for v, name in ends:
        y = v if not placed else min(v, placed[-1] - span * 0.07)
        placed.append(y)
        ax2.annotate(f"  {name} {v:+,.0f}", xy=(comp.index[-1], v), xytext=(comp.index[-1], y),
                     textcoords="data", xycoords="data", va="center", color=ink, fontsize=9,
                     ha="left", annotation_clip=False)
    ax2.axhline(0, color=ink2, linewidth=1)
    ax2.set_title("누적 손익 분해 (USDT)   세로 회색 선 = 리밸런싱", loc="left", color=ink, fontsize=11)
    ax2.legend(loc="upper left", frameon=False, fontsize=9, labelcolor=ink)
    fig.tight_layout()
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


README_TEXT = """결과 폴더 읽는 법

[이 전략 전용 - 이것을 기준으로 보세요]
  summary.csv       최종 자본, 수익률, 최대 낙폭, 손익 분해 (가격 / 펀딩비 / 수수료 / 슬리피지)
  pnl.png           자본 곡선(위) + 누적 손익 분해(아래)
  equity_5m.csv     5분마다의 자본 (잔고 + 미실현 손익)
  rebalances.csv    리밸런싱마다 시각, 자본, 가격, 수량
  fills_detail.csv  체결 내역 + 분석용 열 (부호 있는 수량, 거래 금액)

[Nautilus 기본 결과]
  orders.csv / fills.csv / positions.csv / account.csv / stats.csv / tearsheet.html

  주의: tearsheet.html 과 stats.csv 는 '계좌 잔고(확정 손익)' 기준이라
  끝까지 들고 있는 숏의 미실현 손익이 빠져 있다. 수익률·낙폭은 summary.csv 를 볼 것.
  account.csv 의 total 도 같은 이유로 미실현 손익을 포함하지 않는다.
  수수료(commission)에는 슬리피지 0.05% 가 합쳐져 있다 (수수료 0.05% + 슬리피지 0.05%).
"""


def save(result: dict, strategy, engine, leg_a: str) -> None:
    out = RESULTS_DIR / f"pair_short_{leg_a}_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)

    # (1) Nautilus 기본 결과: orders / fills / positions / account / stats.csv + tearsheet.html
    save_results(engine, name=f"pair_short_{leg_a}", currency=Currency.from_str("USDT"), out_dir=out)
    (out / "README.txt").write_text(README_TEXT, encoding="utf-8")

    # (2) 이 전략 전용 결과
    pd.Series(result["summary"]).to_csv(out / "summary.csv", header=["value"])
    result["equity"].rename("equity").to_csv(out / "equity_5m.csv")
    rb = pd.DataFrame(strategy.rebalances)
    rb["ts"] = pd.to_datetime(rb["ts"], utc=True)
    rb.to_csv(out / "rebalances.csv", index=False)
    plot(result, rb, out / "pnl.png")
    result["fills"].to_csv(out / "fills_detail.csv")
    print(pd.Series(result["summary"]).to_string())
    print(f"\nResults saved -> {out}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--pair", required=True, choices=list(PAIRS), help="레버리지 롱 상품 이름")
    leg_a = p.parse_args().pair
    leg_b = PAIRS[leg_a]
    engine, strategy, bars, funding = run_backtest(leg_a, leg_b)
    result = summarize(engine, strategy, bars, funding, leg_a, leg_b)
    save(result, strategy, engine, leg_a)
    engine.dispose()


if __name__ == "__main__":
    main()
