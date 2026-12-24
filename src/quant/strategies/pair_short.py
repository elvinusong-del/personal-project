"""
페어 숏 전략: 레버리지 롱 상품과 인버스 상품을 둘 다 숏으로 들고 있고,
정해진 간격(기본 5일 = 120시간)마다 두 숏의 금액을 '현재 자본 x 비율'로 다시 맞춘다.

예) SOXL 선물 숏 + SOXS 선물 숏, 자본 10,000 USDT, 비율 0.5 -> 종목당 5,000 USDT 숏
"""

from datetime import datetime, timedelta
from decimal import Decimal

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model import Bar, BarType, InstrumentId, OrderSide, Price
from nautilus_trader.trading import Strategy


# =============================== 파트 1: 설정 ===============================
class PairShortConfig(StrategyConfig):
    """백테스트 실행 스크립트에서 값을 넣어 주는 전략 설정."""

    def __init__(
        self,
        *,
        leg_a: InstrumentId,            # 예: SOXL-USDT-SWAP.OKX (레버리지 롱 상품)
        leg_b: InstrumentId,            # 예: SOXS-USDT-SWAP.OKX (인버스 상품)
        bar_type_a: BarType,            # leg_a 의 5분봉
        bar_type_b: BarType,            # leg_b 의 5분봉
        start_time: datetime | None,    # 첫 진입 시각 (UTC). 이후 interval 마다 리밸런싱
                                        # None = 전략이 시작되는 순간 (실시간 '실행 즉시 진입')
        interval: timedelta = timedelta(days=5),
        leg_fraction: Decimal = Decimal("0.5"),   # 종목당 숏 금액 = 자본 x 이 비율
        **_kwargs,
    ) -> None:
        super().__init__()
        self.leg_a = leg_a
        self.leg_b = leg_b
        self.bar_type_a = bar_type_a
        self.bar_type_b = bar_type_b
        self.start_time = start_time
        self.interval = interval
        self.leg_fraction = leg_fraction


# ============================ 파트 2: 시작 준비 ============================

REBALANCE_TIMER = "pair_short_rebalance"


class PairShort(Strategy):
    def __init__(self, config: PairShortConfig) -> None:
        super().__init__(config)
        self.last_price: dict[InstrumentId, Price] = {}   # 종목별 마지막 가격 (파트 3)
        self.rebalances: list[dict] = []                  # 리밸런싱 기록 (분석·테스트용)
        self.pending_rebalance = False                    # 가격이 없어 미룬 리밸런싱이 있는지 (파트 4)

    def on_start(self) -> None:
        # 1) 두 상품 정보를 엔진에서 꺼내 둔다 (가격·수량 단위를 맞출 때 필요)
        self.inst = {}
        for iid in (self.config.leg_a, self.config.leg_b):
            inst = self.cache.instrument(iid)
            if inst is None:
                self.log.error(f"Instrument not found: {iid}")
                self.stop()
                return
            self.inst[iid] = inst

        # 2) 두 상품의 5분봉을 구독 -> 봉이 끝날 때마다 on_bar 가 호출된다
        self.subscribe_bars(self.config.bar_type_a)
        self.subscribe_bars(self.config.bar_type_b)

        # 3) 리밸런싱 타이머: start_time 에 한 번 울리고, 그 뒤 interval 마다 울린다
        #    (주식 거래일과 상관없이 달력 시간 기준. 주말에도 울린다)
        self.first_entry_time = self.config.start_time or self.clock.utc_now()
        self.clock.set_timer(
            name=REBALANCE_TIMER,
            interval=self.config.interval,
            start_time=self.first_entry_time,
            callback=self.on_rebalance_timer,
            fire_immediately=True,   # start_time 에 바로 첫 진입 (없으면 start_time + 5일에 첫 진입)
        )

    # ===================== 파트 3: 가격 기록과 자본 계산 =====================
    def on_bar(self, bar: Bar) -> None:
        # 봉이 끝날 때마다 그 종목의 종가를 기억해 둔다 (리밸런싱 때 '현재가'로 씀)
        self.last_price[bar.bar_type.instrument_id] = bar.close
        # 리밸런싱 시각에 가격이 없어 미뤄 둔 것이 있으면, 두 종목 가격이 다 생긴 지금 실행한다
        # (실시간: 노드를 켜자마자 타이머가 울리지만 첫 5분봉은 몇 분 뒤에 온다)
        if self.pending_rebalance and self.has_prices():
            self.pending_rebalance = False
            self.rebalance(self.clock.timestamp_ns())

    def has_prices(self) -> bool:
        return all(iid in self.last_price for iid in (self.config.leg_a, self.config.leg_b))

    def signed_qty(self, iid: InstrumentId) -> float:
        """현재 포지션 수량. 숏이면 음수 (예: -100.0), 없으면 0."""
        return float(sum(p.signed_qty for p in self.cache.positions_open(instrument_id=iid)))

    def equity(self) -> float:
        """자본 = 계좌 잔고(실현 손익·펀딩비·수수료 반영) + 두 레그의 미실현 손익."""
        account = self.portfolio.account(self.config.leg_a.venue)
        currency = self.inst[self.config.leg_a].settlement_currency
        balance = account.balance_total(currency).as_double()
        unrealized = 0.0
        for iid, price in self.last_price.items():
            for pos in self.cache.positions_open(instrument_id=iid):
                unrealized += pos.unrealized_pnl(price).as_double()
        return balance + unrealized

    # ============================ 파트 4: 리밸런싱 ============================
    def on_rebalance_timer(self, event) -> None:
        if not self.has_prices():
            # 건너뛰면 다음 리밸런싱까지 5일을 기다리게 되므로, 두 종목 가격이 다 들어오는 첫 봉에서 실행한다
            self.log.warning("가격이 아직 없어 리밸런싱을 첫 봉까지 미룸")
            self.pending_rebalance = True
            return
        self.rebalance(event.ts_event)

    def rebalance(self, ts: int) -> None:
        legs = (self.config.leg_a, self.config.leg_b)
        equity = self.equity()
        target_notional = equity * float(self.config.leg_fraction)   # 종목당 숏 금액
        record = {"ts": ts, "equity": equity, "target_notional": target_notional}

        for iid in legs:
            inst = self.inst[iid]
            price = self.last_price[iid].as_double()
            current = self.signed_qty(iid)
            target = -target_notional / price            # 숏이므로 음수
            diff = target - current                      # 음수면 더 팔고, 양수면 되산다
            qty = inst.make_qty(abs(diff))               # 수량 단위(0.01)로 반올림

            tag = iid.symbol.value.split("-")[0]
            record[f"{tag}_price"] = price
            record[f"{tag}_qty_before"] = current
            record[f"{tag}_qty_target"] = target

            if qty.as_double() < inst.size_increment.as_double():
                continue                                 # 차이가 최소 단위보다 작으면 주문 안 함
            side = OrderSide.SELL if diff < 0 else OrderSide.BUY
            order = self.order_factory.market(iid, side, qty)
            self.submit_order(order)

        self.rebalances.append(record)
        self.log.info(f"rebalance equity={equity:,.2f} per_leg={target_notional:,.2f}")

    def on_stop(self) -> None:
        # 끝날 때 포지션은 그대로 둔다 (마지막 날 청산 수수료가 결과를 흐리지 않게).
        # 최종 자본은 분석 단계에서 '잔고 + 미실현 손익'으로 계산한다.
        self.clock.cancel_timers()
