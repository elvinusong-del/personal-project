"""
OKX 주식 무기한 선물 페어 숏 페이퍼 트레이딩 (페어 하나 = 프로세스 하나).

    uv run python live/paper_pair_short_okx.py --pair SOXL      # 종료: Ctrl+C
    uv run python live/paper_pair_short_okx.py --pair TQQQ
    uv run python live/paper_pair_short_okx.py --pair SKUU

- 시세: OKX 실시간 (5분봉 + 호가 + 펀딩비). 공개 데이터라 API key 불필요.
- 체결: Nautilus Sandbox 시뮬레이션. 실제 주문은 나가지 않는다.
  봉이 아니라 호가로 체결한다 -> 숏 진입은 bid, 되사기는 ask. 슬리피지 가정 없이 실제 스프레드가 비용이 된다.
- 전략: 백테스트와 같은 PairShort. 설정(비율, 간격, 수수료)도 backtests/run_pair_short_okx.py 값을 그대로 쓴다.
  실행하자마자 첫 5분봉에서 진입하고(start_time=None), 그 뒤 5일마다 리밸런싱한다.
- Sandbox 는 펀딩비를 정산하지 않는다 (v2.0.0rc11 소스 확인).
  -> OKX 실시간 펀딩비를 받아 정산 시각마다 직접 계산하고, 리밸런싱 자본에도 더한다.
- Sandbox 는 재시작하면 포지션이 사라진다 -> 실행할 때마다 새 결과 폴더에서 처음부터 시작한다.

결과: results/paper_pair_short_<페어>_<시작시각>/ (실행 중에 계속 기록, 프로세스가 죽어도 남는다)
    run_info.json             실행 설정, 첫 진입 기준 시각 (3단계 비교 백테스트가 읽는다)
    equity_5m.csv             5분마다 자본 = 잔고 + 미실현 손익 + 누적 펀딩비
    rebalances.csv            리밸런싱마다 시각, 자본, 가격, 수량, 그때의 bid/ask
    fills.csv                 체결 내역 + 체결 순간의 bid/ask, mid 대비 비용
    funding_live.csv          OKX 에서 받은 실시간 펀딩비 (값이나 정산 시각이 바뀔 때만)
    funding_settlements.csv   정산 시각마다 직접 계산한 펀딩비
    *.log                     Nautilus 로그

Jupyter 에서 실행하지 말 것.
"""

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import nautilus_trader
from nautilus_trader.adapters import okx
from nautilus_trader.adapters import sandbox as sb
from nautilus_trader.common import Environment, LogLevel
from nautilus_trader.config import FileWriterConfig, LoggerConfig
from nautilus_trader.execution import MakerTakerFeeModel
from nautilus_trader.live import LiveNode
from nautilus_trader.model import (
    AccountType, Bar, BarType, Currency, FundingRateUpdate, InstrumentId, Money, OmsType, QuoteTick,
    TraderId, Venue,
)

from quant.data import RESULTS_DIR
from quant.strategies.pair_short import PairShort, PairShortConfig

# 백테스트 설정을 그대로 가져온다 (값을 두 군데에 따로 적지 않기 위해)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backtests"))
from run_pair_short_okx import BAR_STEP, INTERVAL, LEG_FRACTION, PAIRS, STARTING_CAPITAL, TAKER_FEE  # noqa: E402

USDT = Currency.from_str("USDT")


# ======================= 파트 1: 실행 중 CSV 기록 도우미 =======================
class CsvLog:
    """한 줄씩 바로 파일에 쓴다 (프로세스가 갑자기 죽어도 그때까지의 기록은 남는다)."""

    def __init__(self, path: Path):
        self.path = path

    def write(self, row: dict) -> None:
        new = not self.path.exists()
        with self.path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)


def iso(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).isoformat()


# ================== 파트 2: 실시간용 전략 (PairShort + 펀딩비 + 기록) ==================
class PaperPairShort(PairShort):
    """백테스트 PairShort 를 그대로 쓰고, 실시간에만 필요한 것을 더한다.

    1) 호가 구독 -> Sandbox 가 호가로 체결하게 한다 (bid/ask 기록도 남김)
    2) 펀딩비 구독 + 정산 시각마다 직접 계산 (Sandbox 는 정산하지 않음)
    3) 자본 = 엔진 계산(잔고 + 미실현) + 누적 펀딩비
    4) 실행 중 CSV 기록
    """

    def __init__(self, config: PairShortConfig) -> None:
        super().__init__(config)   # Nautilus Strategy 는 생성 때 config 만 받는다 -> 결과 폴더는 setup() 으로

    def setup(self, out_dir: Path, run_info: dict) -> "PaperPairShort":
        self.out_dir = out_dir
        self.run_info = run_info
        self.funding_total = 0.0
        self.funding_rate: dict[tuple[InstrumentId, int], float] = {}   # (종목, 정산 시각 ns) -> 마지막으로 받은 펀딩비
        self.funding_alerts: set[tuple[InstrumentId, int]] = set()
        self.last_funding_seen: dict[InstrumentId, tuple[float, int]] = {}
        self.bar_ts: dict[InstrumentId, int] = {}
        self.last_quote: dict[InstrumentId, QuoteTick] = {}   # on_quote 에서 받은 최신 호가
        self.last_equity_ts = 0
        self.log_equity = CsvLog(out_dir / "equity_5m.csv")
        self.log_rebalance = CsvLog(out_dir / "rebalances.csv")
        self.log_fill = CsvLog(out_dir / "fills.csv")
        self.log_funding_live = CsvLog(out_dir / "funding_live.csv")
        self.log_funding_settle = CsvLog(out_dir / "funding_settlements.csv")
        return self

    # ---------- 시작 ----------
    def on_start(self) -> None:
        super().on_start()                      # 상품 확인, 5분봉 구독, 리밸런싱 타이머 (지금 바로 울림 -> 첫 봉까지 미룸)
        if not getattr(self, "inst", None) or len(self.inst) < 2:
            return
        for iid in (self.config.leg_a, self.config.leg_b):
            self.subscribe_quotes(iid)
            self.subscribe_funding_rates(iid)
        self.run_info["first_entry_time"] = self.first_entry_time.isoformat()
        (self.out_dir / "run_info.json").write_text(json.dumps(self.run_info, indent=2, ensure_ascii=False), encoding="utf-8")
        self.log.info(f"paper start: first_entry_time={self.first_entry_time.isoformat()} out={self.out_dir}")

    # ---------- 자본 ----------
    def equity(self) -> float:
        return super().equity() + self.funding_total

    def quote_fields(self, iid: InstrumentId, tag: str) -> dict:
        q = self.last_quote.get(iid)
        if q is None:
            return {f"{tag}_bid": "", f"{tag}_ask": ""}
        return {f"{tag}_bid": q.bid_price.as_double(), f"{tag}_ask": q.ask_price.as_double()}

    def tag(self, iid: InstrumentId) -> str:
        return iid.symbol.value.split("-")[0]

    # ---------- 5분봉: 가격 갱신(부모) + 자본 기록 ----------
    def on_bar(self, bar: Bar) -> None:
        super().on_bar(bar)
        # 두 종목을 맞추는 기준은 봉 시각(ts_event). 실시간 ts_init 은 받은 시각이라 종목마다 조금씩 다르다
        self.bar_ts[bar.bar_type.instrument_id] = bar.ts_event
        legs = (self.config.leg_a, self.config.leg_b)
        ts = bar.ts_event
        # 두 종목의 같은 시각 봉이 다 들어왔을 때 한 번만 기록
        if ts <= self.last_equity_ts or any(self.bar_ts.get(i) != ts for i in legs):
            return
        self.last_equity_ts = ts
        account = self.portfolio.account(self.config.leg_a.venue)
        row = {"bar_ts_event": iso(ts), "recorded_at": iso(self.clock.timestamp_ns())}
        for iid in legs:
            t = self.tag(iid)
            row[f"{t}_price"] = self.last_price[iid].as_double()
            row[f"{t}_qty"] = self.signed_qty(iid)
        row["balance"] = account.balance_total(USDT).as_double() if account else ""
        row["funding_total"] = self.funding_total
        row["equity"] = self.equity()
        self.log_equity.write(row)

    def on_quote(self, quote: QuoteTick) -> None:
        # 호가는 Sandbox 체결과 기록용. 전략 판단에는 쓰지 않는다 (백테스트와 같게)
        self.last_quote[quote.instrument_id] = quote

    # ---------- 리밸런싱: 부모 로직 그대로 + 기록 ----------
    def rebalance(self, ts: int) -> None:
        super().rebalance(ts)
        rec = dict(self.rebalances[-1])
        rec["ts"] = iso(rec["ts"])
        rec["funding_total"] = self.funding_total
        for iid in (self.config.leg_a, self.config.leg_b):
            rec.update(self.quote_fields(iid, self.tag(iid)))
        self.log_rebalance.write(rec)

    def on_order_filled(self, event) -> None:
        iid = event.instrument_id
        t = self.tag(iid)
        q = self.quote_fields(iid, "q")
        px = event.last_px.as_double()
        mid = (q["q_bid"] + q["q_ask"]) / 2 if q["q_bid"] != "" else ""
        side = str(event.order_side).split(".")[-1]
        self.log_fill.write({
            "ts": iso(event.ts_event), "symbol": t, "side": side,
            "qty": event.last_qty.as_double(), "px": px,
            "commission": event.commission.as_double() if event.commission else "",
            "bid": q["q_bid"], "ask": q["q_ask"], "mid": mid,
            # mid 대비 불리하게 체결된 비율 (+ = 비용). 백테스트 슬리피지 가정 0.05% 와 비교
            "cost_vs_mid": ((mid - px) / mid if side == "SELL" else (px - mid) / mid) if mid != "" else "",
        })

    # ---------- 펀딩비 ----------
    def on_funding_rate(self, update: FundingRateUpdate) -> None:
        iid = update.instrument_id
        rate = float(update.rate)
        settle = update.next_funding_ns
        if settle:
            self.funding_rate[(iid, settle)] = rate          # 정산 직전까지 계속 최신값으로 갱신
            if (iid, settle) not in self.funding_alerts and settle > self.clock.timestamp_ns():
                self.funding_alerts.add((iid, settle))
                self.clock.set_time_alert_ns(
                    name=f"funding_{iid}_{settle}", alert_time_ns=settle, callback=self.on_funding_settle,
                )
        if self.last_funding_seen.get(iid) != (rate, settle):
            self.last_funding_seen[iid] = (rate, settle)
            self.log_funding_live.write({
                "ts_event": iso(update.ts_event), "symbol": self.tag(iid), "rate": rate,
                "next_funding": iso(settle) if settle else "", "interval": update.interval,
            })

    def on_funding_settle(self, event) -> None:
        # 타이머 이름에서 종목과 정산 시각을 되찾는다: funding_<종목>_<ns>
        name = event.name
        settle = int(name.rsplit("_", 1)[1])
        iid = InstrumentId.from_str(name[len("funding_"):].rsplit("_", 1)[0])
        rate = self.funding_rate.get((iid, settle))
        qty = self.signed_qty(iid)
        q = self.last_quote.get(iid)
        if q is not None:
            price = (q.bid_price.as_double() + q.ask_price.as_double()) / 2
        elif iid in self.last_price:
            price = self.last_price[iid].as_double()
        else:
            price = 0.0
        amount = -qty * price * rate if rate is not None else 0.0   # 숏(qty<0) + 양수 펀딩비 = 받음
        self.funding_total += amount
        self.log_funding_settle.write({
            "settle_time": iso(settle), "symbol": self.tag(iid), "rate": rate if rate is not None else "",
            "qty": qty, "price": price, "amount": amount, "funding_total": self.funding_total,
        })
        self.log.info(f"funding {self.tag(iid)} rate={rate} qty={qty} amount={amount:+.4f} total={self.funding_total:+.4f}")


# ============================ 파트 3: 노드 구성과 실행 ============================
def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--pair", required=True, choices=list(PAIRS), help="레버리지 롱 상품 이름")
    leg_a = p.parse_args().pair
    leg_b = PAIRS[leg_a]
    iid_a = InstrumentId.from_str(f"{leg_a}-USDT-SWAP.OKX")
    iid_b = InstrumentId.from_str(f"{leg_b}-USDT-SWAP.OKX")

    started = datetime.now(timezone.utc)
    out = RESULTS_DIR / f"paper_pair_short_{leg_a}_{started:%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    run_info = {
        "pair": f"{leg_a}/{leg_b}",
        "process_started_utc": started.isoformat(),
        "starting_capital_usdt": STARTING_CAPITAL,
        "leg_fraction": str(LEG_FRACTION),
        "interval_hours": INTERVAL.total_seconds() / 3600,
        "taker_fee": str(TAKER_FEE),
        "fill": "Sandbox, quote(bid/ask) execution, no slippage assumption",
        "nautilus_trader": nautilus_trader.__version__,
    }

    data_cfg = okx.OKXDataClientConfig(
        instrument_types=(okx.OKXInstrumentType.SWAP,),
        environment=okx.OKXEnvironment.LIVE,
    )
    sandbox_cfg = sb.SandboxExecutionClientConfig(
        venue=Venue("OKX"),                       # 상품 ID 의 venue(.OKX) 와 같아야 Sandbox 가 시세를 받는다
        starting_balances=[Money(STARTING_CAPITAL, USDT)],
        base_currency=USDT,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        default_leverage=Decimal(1),             # 백테스트와 같음
        fee_model=MakerTakerFeeModel(maker_rate=TAKER_FEE, taker_rate=TAKER_FEE),   # 수수료만. 슬리피지는 실제 스프레드
        bar_execution=False,                      # 봉 가격으로 체결하지 않음 (호가로만)
        trade_execution=False,
    )
    logging = LoggerConfig(
        stdout_level=LogLevel.INFO, fileout_level=LogLevel.INFO,
        file_config=FileWriterConfig(directory=str(out)),
    )

    node = (
        LiveNode.builder("PAPER", TraderId.from_str(f"PAPER-{leg_a}"), Environment.SANDBOX)
        .with_logging(logging)
        .add_data_client("OKX", okx.OKXDataClientFactory(), data_cfg)
        .add_simulated_exec_client("OKX", sb.SandboxExecutionClientFactory(), sandbox_cfg)
        .build()
    )
    strategy = PaperPairShort(
        PairShortConfig(
            leg_a=iid_a, leg_b=iid_b,
            bar_type_a=BarType.from_str(f"{iid_a}-{BAR_STEP}-LAST-EXTERNAL"),
            bar_type_b=BarType.from_str(f"{iid_b}-{BAR_STEP}-LAST-EXTERNAL"),
            start_time=None,                      # 실행 즉시 진입
            interval=INTERVAL, leg_fraction=LEG_FRACTION,
        ),
    ).setup(out_dir=out, run_info=run_info)
    node.add_strategy(strategy)
    print(f"results -> {out}")
    node.run()


if __name__ == "__main__":
    main()
