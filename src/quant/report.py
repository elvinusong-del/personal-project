"""백테스트 결과 저장/출력 (모든 backtests/*.py 공용)."""

from datetime import datetime
from pathlib import Path

import pandas as pd

from nautilus_trader.analysis import create_tearsheet
from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.model import Currency

from quant.data import RESULTS_DIR


def save_results(
    engine: BacktestEngine, name: str, currency: Currency | None = None, out_dir: Path | None = None
) -> Path:
    """currency: 다중 통화 계좌일 때 tearsheet 기준 통화 (예: USDT).
    out_dir: 저장할 폴더를 직접 지정 (없으면 results/<name>_<시각>/). 저장한 폴더를 돌려준다."""
    out = out_dir or RESULTS_DIR / f"{name}_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)

    venue = engine.list_venues()[0]
    reports = {
        "orders": engine.generate_orders_report(),
        "fills": engine.generate_order_fills_report(),
        "positions": engine.generate_positions_report(),
        "account": engine.generate_account_report(venue=venue),
    }
    for key, df in reports.items():
        df.to_csv(out / f"{key}.csv")

    result = engine.get_result()
    stats = {f"pnl[{ccy}] {k}": v for ccy, d in result.stats_pnls.items() for k, v in d.items()}
    stats |= {f"returns {k}": v for k, v in result.stats_returns.items()}
    stats_s = pd.Series(stats, name="value")
    stats_s.to_csv(out / "stats.csv")

    create_tearsheet(engine=engine, output_path=str(out / "tearsheet.html"), title=name, currency=currency)

    with pd.option_context("display.width", 200, "display.max_columns", 20):
        cols = ["entry", "quantity", "avg_px_open", "avg_px_close", "ts_opened", "ts_closed", "realized_pnl"]
        pos = reports["positions"]
        if not pos.empty:
            print("\n=== Positions (last 5) ===")
            print(pos[[c for c in cols if c in pos.columns]].tail().to_string(index=False))
        print("\n=== Stats ===")
        print(stats_s.to_string())
    print(f"\nTotal positions: {len(reports['positions'])}")
    print(f"Results saved -> {out}")
    print(f"Tearsheet     -> {out / 'tearsheet.html'}")
    return out
