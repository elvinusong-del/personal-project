"""
페어 숏 페이퍼 트레이딩 대시보드 (브라우저로 보기, HTTP + 비밀번호).

    DASHBOARD_PASSWORD=비밀번호 uv run python live/dashboard.py        # http://localhost:8080
    (서버에서는 systemd 서비스 pair-short-dashboard 가 /etc/pair-short-dashboard.env 의 비밀번호로 실행)

- results/paper_pair_short_<페어>_<시각>/ 의 CSV 를 읽기만 한다. 페이퍼 트레이딩 프로그램과 따로 돈다.
- 첫 화면: 세 페어의 자본, 수익률, 펀딩비, 체결 비용, 다음 리밸런싱 시각. 5분마다 자동 새로고침.
- 페어별 tearsheet: Nautilus `create_tearsheet_from_stats` 로 만든다 (백테스트 tearsheet 와 같은 형식).
  자본 = 잔고 + 미실현 손익 + 누적 펀딩비 (백테스트 tearsheet 와 달리 미실현 손익이 들어 있다).
  통계는 Nautilus 통계 클래스로 일 단위 수익률에서 계산한다. 기간이 짧을 때는 샤프 등 통계에 의미가 적다.

환경 변수:
    DASHBOARD_PASSWORD   (필수) 비밀번호. 없으면 시작하지 않는다.
    DASHBOARD_USER       아이디 (기본 admin)
    DASHBOARD_HOST       (기본 0.0.0.0)   DASHBOARD_PORT (기본 8080)
"""

import base64
import gzip
import hmac
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pandas as pd

from nautilus_trader.analysis import (
    CAGR, MaxDrawdown, ReturnsVolatility, SharpeRatio, SortinoRatio, TearsheetConfig,
    TearsheetDrawdownChart, TearsheetEquityChart, TearsheetRunInfoChart, TearsheetStatsTableChart,
    create_tearsheet_from_stats,
)

from quant.data import RESULTS_DIR

RUN_RE = re.compile(r"^paper_pair_short_([A-Z]+)_(\d{8}_\d{6})$")
CSV_FILES = {"equity_5m.csv", "rebalances.csv", "fills.csv", "funding_settlements.csv", "funding_live.csv", "run_info.json"}
BAR = timedelta(minutes=5)


# ============================ 파트 1: 결과 폴더 읽기 ============================
def list_runs() -> dict[str, list[Path]]:
    """페어별 실행 폴더 (오래된 것 -> 최신). 재시작하면 폴더가 하나씩 늘어난다."""
    runs: dict[str, list[Path]] = {}
    if RESULTS_DIR.exists():
        for d in sorted(RESULTS_DIR.iterdir()):
            m = RUN_RE.match(d.name)
            if d.is_dir() and m:
                runs.setdefault(m.group(1), []).append(d)
    return runs


def read_csv(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path) if path.exists() and path.stat().st_size else pd.DataFrame()
    except Exception:
        return pd.DataFrame()


def load_equity(run: Path, info: dict) -> pd.Series:
    """5분마다 자본. 시각 = 봉이 끝난 시각. 맨 앞에 시작 자본을 첫 진입 기준 시각으로 넣는다."""
    eq = read_csv(run / "equity_5m.csv")
    start = float(info.get("starting_capital_usdt", 10_000))
    t0 = pd.Timestamp(info.get("first_entry_time") or info.get("process_started_utc"))
    s = pd.Series([start], index=[t0])
    if not eq.empty:
        idx = pd.to_datetime(eq["bar_ts_event"], utc=True) + BAR
        s = pd.concat([s, pd.Series(eq["equity"].astype(float).values, index=idx)])
    return s[~s.index.duplicated(keep="last")].sort_index()


def summarize(run: Path) -> dict:
    info = json.loads((run / "run_info.json").read_text(encoding="utf-8")) if (run / "run_info.json").exists() else {}
    start = float(info.get("starting_capital_usdt", 10_000))
    equity = load_equity(run, info)
    eq_rows = read_csv(run / "equity_5m.csv")
    fills = read_csv(run / "fills.csv")
    funding = read_csv(run / "funding_settlements.csv")
    rebal = read_csv(run / "rebalances.csv")

    last = float(equity.iloc[-1])
    dd = float((equity / equity.cummax() - 1).min())
    fee = float(fills["commission"].sum()) if not fills.empty else 0.0
    cost = ""
    if not fills.empty and "cost_vs_mid" in fills:
        notional = fills["qty"] * fills["px"]
        cost = float((fills["cost_vs_mid"] * notional).sum() / notional.sum())

    next_rb = ""
    if info.get("first_entry_time"):
        t0 = pd.Timestamp(info["first_entry_time"])
        step = pd.Timedelta(hours=float(info.get("interval_hours", 120)))
        now = pd.Timestamp.now(tz="UTC")
        k = max(1, int((now - t0) / step) + 1)
        next_rb = t0 + k * step

    positions = {}
    if not eq_rows.empty:
        row = eq_rows.iloc[-1]
        for c in eq_rows.columns:
            if c.endswith("_qty"):
                positions[c[:-4]] = float(row[c])

    return {
        "run": run, "info": info, "equity": equity, "start": start, "last": last,
        "ret": last / start - 1, "dd": dd, "fee": fee, "cost_vs_mid": cost,
        "funding_total": float(funding["amount"].sum()) if not funding.empty else 0.0,
        "funding_n": len(funding), "fills_n": len(fills), "rebalances_n": len(rebal),
        "updated": equity.index[-1], "next_rebalance": next_rb, "positions": positions,
    }


# ======================= 파트 2: Nautilus tearsheet 만들기 =======================
def daily_returns(equity: pd.Series) -> pd.Series:
    daily = equity.resample("1D").last().dropna()
    daily = pd.concat([pd.Series([equity.iloc[0]], index=[daily.index[0] - pd.Timedelta(days=1)]), daily])
    return daily.pct_change().dropna()


def build_tearsheet(run: Path) -> str:
    """equity_5m.csv 가 바뀌었을 때만 다시 만든다 (run 폴더에 tearsheet_live.html 로 저장)."""
    out = run / "tearsheet_live.html"
    src = run / "equity_5m.csv"
    if out.exists() and src.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out.read_text(encoding="utf-8")

    s = summarize(run)
    eq = s["equity"]
    hourly = eq.resample("1h").last().dropna()
    returns = pd.concat([eq.iloc[:1], hourly]).pct_change().dropna()     # 차트용 (1시간 단위)
    daily = daily_returns(eq)
    stats_returns = {}
    if len(daily) >= 2:
        raw = {int(t.value): float(v) for t, v in daily.items()}
        for stat in (SharpeRatio(), SortinoRatio(), ReturnsVolatility(), CAGR(), MaxDrawdown()):
            try:
                stats_returns[stat.name] = stat.calculate_from_returns(raw)
            except Exception:
                pass
    stats_returns["Max Drawdown (5m equity)"] = s["dd"]
    pnl = s["last"] - s["start"]
    stats_pnls = {"USDT": {"PnL (total)": round(pnl, 2), "PnL% (total)": round(s["ret"] * 100, 4),
                           "Funding (total)": round(s["funding_total"], 4), "Fees (total)": round(-s["fee"], 4)}}
    stats_general = {"Rebalances": s["rebalances_n"], "Fills": s["fills_n"],
                     "Avg cost vs mid %": round(s["cost_vs_mid"] * 100, 4) if s["cost_vs_mid"] != "" else "",
                     "Days": round((eq.index[-1] - eq.index[0]) / pd.Timedelta(days=1), 2)}
    info = s["info"]
    run_info = {"Run": run.name, "Pair": info.get("pair", ""), "First entry (UTC)": info.get("first_entry_time", ""),
                "Last update (UTC)": f"{s['updated']:%Y-%m-%d %H:%M}", "Fill model": info.get("fill", ""),
                "nautilus_trader": info.get("nautilus_trader", "")}
    account_info = {"Starting balance": f"{s['start']:,.2f} USDT", "Current equity": f"{s['last']:,.2f} USDT"}
    config = TearsheetConfig(
        charts=[TearsheetRunInfoChart(), TearsheetStatsTableChart(), TearsheetEquityChart(), TearsheetDrawdownChart()],
        title=f"{info.get('pair', run.name)} paper trading (equity = balance + unrealized + funding)",
        include_benchmark=False,
    )
    page = create_tearsheet_from_stats(
        stats_pnls, stats_returns, stats_general, returns, output_path=None, title=config.title,
        config=config, run_info=run_info, account_info=account_info,
    )
    out.write_text(page, encoding="utf-8")
    return page


# ============================ 파트 3: 첫 화면 HTML ============================
CSS = """
:root { --bg:#ffffff; --fg:#191919; --muted:#666666; --line:#e6e6e6; --pos:#0a7d32; --neg:#c62828; --card:#fafafa; }
@media (prefers-color-scheme: dark) { :root { --bg:#141414; --fg:#eeeeee; --muted:#a0a0a0; --line:#2c2c2c; --pos:#4cc777; --neg:#ff6b6b; --card:#1c1c1c; } }
body { margin:0; padding:16px; background:var(--bg); color:var(--fg); font:14px/1.5 system-ui, -apple-system, "Malgun Gothic", sans-serif; }
h1 { font-size:20px; margin:0 0 4px; } h2 { font-size:16px; margin:28px 0 8px; }
.muted { color:var(--muted); font-size:12px; }
.wrap { overflow-x:auto; }
table { border-collapse:collapse; width:100%; min-width:640px; }
th, td { padding:8px 10px; border-bottom:1px solid var(--line); text-align:right; white-space:nowrap; }
th:first-child, td:first-child { text-align:left; }
th { color:var(--muted); font-weight:600; font-size:12px; }
.pos { color:var(--pos); } .neg { color:var(--neg); }
a { color:inherit; }
"""


def fmt_pct(x: float, digits: int = 2) -> str:
    cls = "pos" if x > 0 else "neg" if x < 0 else ""
    return f'<span class="{cls}">{x * 100:+.{digits}f}%</span>'


def fmt_num(x: float, digits: int = 2) -> str:
    cls = "pos" if x > 0 else "neg" if x < 0 else ""
    return f'<span class="{cls}">{x:+,.{digits}f}</span>'


def index_page() -> str:
    runs = list_runs()
    now = datetime.now(timezone.utc)
    rows, detail = [], []
    for pair, dirs in sorted(runs.items()):
        try:
            s = summarize(dirs[-1])
        except Exception as e:
            rows.append(f"<tr><td>{html.escape(pair)}</td><td colspan=9>읽기 실패: {html.escape(str(e))}</td></tr>")
            continue
        name = html.escape(dirs[-1].name)
        stale = (pd.Timestamp(now) - s["updated"]) > pd.Timedelta(minutes=15)
        updated = f"{s['updated']:%m-%d %H:%M}" + (' <span class="neg">(15분 넘게 갱신 없음)</span>' if stale else "")
        nxt = f"{s['next_rebalance']:%m-%d %H:%M}" if s["next_rebalance"] != "" else "-"
        cost = f"{s['cost_vs_mid'] * 100:.3f}%" if s["cost_vs_mid"] != "" else "-"
        rows.append(
            f"<tr><td><a href='/tearsheet/{name}'>{html.escape(s['info'].get('pair', pair))}</a></td>"
            f"<td>{s['last']:,.2f}</td><td>{fmt_pct(s['ret'])}</td><td>{fmt_pct(s['dd'])}</td>"
            f"<td>{fmt_num(s['funding_total'], 4)} ({s['funding_n']})</td><td>{-s['fee']:,.2f}</td><td>{cost}</td>"
            f"<td>{s['rebalances_n']}</td><td>{nxt}</td><td>{updated}</td></tr>"
        )
        pos = ", ".join(f"{k} {v:,.2f}" for k, v in s["positions"].items()) or "-"
        files = " · ".join(f"<a href='/file/{name}/{f}'>{f}</a>" for f in sorted(CSV_FILES) if (dirs[-1] / f).exists())
        older = ""
        if len(dirs) > 1:
            older = "<br><span class='muted'>이전 실행(재시작 전): " + ", ".join(
                f"<a href='/tearsheet/{html.escape(d.name)}'>{html.escape(d.name[-15:])}</a>" for d in dirs[:-1]) + "</span>"
        detail.append(
            f"<p><b>{html.escape(pair)}</b> <span class='muted'>{name} · 첫 진입 기준 {html.escape(s['info'].get('first_entry_time', '-')[:19])} UTC</span><br>"
            f"보유 수량: {html.escape(pos)}<br><span class='muted'>{files}</span>{older}</p>"
        )

    body = "\n".join(rows) or "<tr><td colspan=10>아직 결과 폴더가 없음</td></tr>"
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="300">
<title>Pair Short Paper</title><style>{CSS}</style></head><body>
<h1>페어 숏 페이퍼 트레이딩</h1>
<div class="muted">OKX 실시간 시세 + Nautilus Sandbox 체결 · 자본 = 잔고 + 미실현 손익 + 누적 펀딩비 · 시각은 UTC · 5분마다 새로고침 · 지금 {now:%Y-%m-%d %H:%M} UTC</div>
<h2>요약</h2>
<div class="wrap"><table>
<tr><th>페어 (tearsheet)</th><th>자본 USDT</th><th>수익률</th><th>최대 낙폭</th><th>펀딩비 (정산 횟수)</th><th>수수료</th><th>mid 대비 체결 비용</th><th>리밸런싱</th><th>다음 리밸런싱</th><th>마지막 갱신</th></tr>
{body}
</table></div>
<div class="muted">체결 비용은 수량 가중 평균. 백테스트 가정(슬리피지)은 0.05%. 수수료는 taker 0.05%.</div>
<h2>페어별 상세</h2>
{''.join(detail)}
</body></html>"""


# ============================ 파트 4: 웹 서버 (비밀번호) ============================
class Handler(BaseHTTPRequestHandler):
    user = "admin"
    password = ""

    def authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            user, _, pw = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        except Exception:
            return False
        return hmac.compare_digest(user, self.user) and hmac.compare_digest(pw, self.password)

    def send(self, code: int, body: str | bytes, ctype: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        gz = len(data) > 2048 and "gzip" in self.headers.get("Accept-Encoding", "")
        if gz:
            data = gzip.compress(data, compresslevel=6)   # tearsheet 는 plotly 가 들어 있어 약 5MB -> 압축하면 훨씬 작다
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def run_dir(self, name: str) -> Path | None:
        if not RUN_RE.match(name):
            return None
        d = RESULTS_DIR / name
        return d if d.is_dir() else None

    def do_GET(self) -> None:
        if not self.authorized():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="pair-short-paper", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = unquote(self.path.split("?", 1)[0])
        try:
            if path == "/":
                return self.send(200, index_page())
            parts = path.strip("/").split("/")
            if len(parts) == 2 and parts[0] == "tearsheet" and (d := self.run_dir(parts[1])):
                return self.send(200, build_tearsheet(d))
            if len(parts) == 3 and parts[0] == "file" and parts[2] in CSV_FILES and (d := self.run_dir(parts[1])):
                f = d / parts[2]
                if f.exists():
                    ctype = "application/json" if f.suffix == ".json" else "text/csv"
                    return self.send(200, f.read_bytes(), f"{ctype}; charset=utf-8")
            return self.send(404, "not found", "text/plain; charset=utf-8")
        except Exception as e:
            return self.send(500, f"error: {e}", "text/plain; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")


def main() -> None:
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    if len(password) < 8:
        raise SystemExit("DASHBOARD_PASSWORD 환경 변수(8자 이상)가 필요함")
    Handler.user = os.environ.get("DASHBOARD_USER", "admin")
    Handler.password = password
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.environ.get("DASHBOARD_PORT", "8080"))
    print(f"dashboard -> http://{host}:{port}  (results: {RESULTS_DIR})", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
