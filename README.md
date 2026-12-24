# Pair-Short Backtest on OKX Equity Perpetuals (NautilusTrader)

레버리지 롱 ETF와 인버스 ETF를 추종하는 **OKX 무기한 선물을 둘 다 숏**으로 들고,
**5일(120시간)마다** 두 숏의 금액을 `현재 자본 ÷ 2`로 다시 맞추는 전략입니다.
변동성이 클수록 레버리지 롱과 인버스 상품이 함께 녹아내리는 효과(변동성 감쇠)를 숏으로 가져갑니다.

| 페어 | 레버리지 |
|---|---|
| SOXL / SOXS | 3배 (반도체) |
| TQQQ / SQQQ | 3배 (나스닥 100) |
| SKUU / SKDD | 2배 (SK하이닉스) |

## 리서치 결과

- 이 전략에 엣지가 있는지 확인하려고 **최적화 없이** 기본 규칙(5일 간격, 종목당 자본 ÷ 2, 레버리지 1)으로만 백테스트했습니다.
- 백테스트 기간은 짧지만 **세 페어 모두 펀딩비·수수료·슬리피지를 빼고도 의미 있는 플러스 성과**가 나왔습니다.
- 이 결과를 바탕으로 **전략 개발을 계속 진행**합니다.
- **기간이 짧은 이유**: 숏 포지션을 잡기 쉬운 OKX에 이 주식 무기한 선물들이 **2026년 5~8월에야 상장**됐기 때문입니다
  (SOXL 05-19, TQQQ 07-02, SQQQ 07-14, SOXS 07-17, SKUU·SKDD 08-10).
  OKX 공개 펀딩비 이력도 2026-09-15부터만 제공돼, 백테스트 기간은 2026-09-16 ~ 12-20 (약 3개월, 리밸런싱 20회)입니다.

| 페어 | 최종 자본 (시작 10,000 USDT) | 수익률 | 최대 낙폭 | 가격 손익 | 펀딩비 | 수수료+슬리피지 |
|---|---|---|---|---|---|---|
| SOXL/SOXS | 13,786 | **+37.9%** | −6.9% | +3,696 | +135 | −45 |
| TQQQ/SQQQ | 10,833 | **+8.3%** | −1.3% | +735 | +121 | −23 |
| SKUU/SKDD | 12,436 | **+24.4%** | −10.1% | +2,998 | −524 | −38 |

![SOXL/SOXS](results/SOXL_SOXS/pnl.png)
![TQQQ/SQQQ](results/TQQQ_SQQQ/pnl.png)
![SKUU/SKDD](results/SKUU_SKDD/pnl.png)

위: 자본 곡선 (점선 = 시작 자본). 아래: 누적 손익 분해 (세로 회색 선 = 리밸런싱).

| 결과 파일 (`results/<페어>/`) | 내용 |
|---|---|
| `summary.csv` | 최종 자본, 수익률, 최대 낙폭, 손익 분해 |
| `pnl.png` | 위 그래프 |
| `rebalances.csv` | 리밸런싱마다 시각, 자본, 종목별 가격, 리밸런싱 전·목표 수량 |
| `fills_detail.csv` | 체결 내역 (수수료 칸에는 슬리피지 0.05%가 합쳐져 있음) |

**한계**
- 표본이 약 3개월로 짧아서 통계적 결론은 아직 낼 수 없습니다.
- 슬리피지 0.05%는 가정값입니다.
- SKDD 숏은 펀딩비 부담이 큽니다 (3개월에 자본의 약 5%).

## 백테스트 설정

| 항목 | 값 |
|---|---|
| 자본 / 레버리지 | 페어마다 10,000 USDT, 레버리지 1 (종목당 숏 = 자본 ÷ 2, 복리) |
| 리밸런싱 | 2026-09-16 00:30 UTC부터 120시간마다 (주말 포함) |
| 데이터 | OKX 5분봉 + 8시간 펀딩비 (실제 정산값) |
| 비용 | taker 수수료 0.05% + 슬리피지 0.05% |
| 체결 | 리밸런싱 시각의 봉 종가 |

## 페이퍼 트레이딩 (진행 중)

백테스트 가정(체결가, 슬리피지, 펀딩비)이 실제 시장에서도 맞는지 확인하려고,
**같은 전략 코드로 OKX 실시간 시세 위에서 모의 운용**하고 있습니다. 실제 주문은 나가지 않습니다.

- 시작: 2026-12-24 06:15 UTC, 세 페어 각각 10,000 USDT
- 운용 기간이 쌓이면 같은 기간을 백테스트로 다시 돌려 체결가·펀딩비·자본을 비교하고, 결과를 여기에 추가합니다.

**실시간 대시보드** (읽기 전용, 5분마다 갱신)

| 주소 | 아이디 | 비밀번호 |
|---|---|---|
| [http://168.138.208.4:8080](http://168.138.208.4:8080) | `admin` | `tRrWFNCXq6Xt8Qfldoj4` |

첫 화면에서 세 페어의 자본·수익률·펀딩비·체결 비용을 보고, 페어 이름을 누르면 Nautilus tearsheet(자본 곡선, 낙폭, 통계)가 열립니다.

| 항목 | 백테스트 | 페이퍼 트레이딩 |
|---|---|---|
| 전략 코드 | `PairShort` | 같은 클래스 (기록·펀딩비 계산만 추가한 하위 클래스) |
| 설정 | 자본, 비율, 간격, 수수료 | 백테스트 설정을 그대로 사용 |
| 데이터 | OKX 과거 5분봉 + 확정 펀딩비 | OKX 실시간 5분봉 + 호가 + 펀딩비 |
| 체결 | 봉 종가 + 슬리피지 0.05% 가정 | Nautilus Sandbox, 실시간 호가로 체결 (숏 진입 bid, 되사기 ask). 슬리피지 가정 없음 |
| 펀딩비 | 엔진이 정산 | Sandbox는 펀딩비를 정산하지 않음 (v2.0.0rc11) → 실시간 펀딩비로 직접 계산해 자본에 반영 |
| 첫 진입 | 2026-09-16 00:30 UTC | 실행 직후 첫 5분봉, 그 뒤 120시간마다 |

- 서버(Ubuntu)에서 페어마다 systemd 서비스로 돌고, 결과는 브라우저 대시보드(요약 표 + Nautilus tearsheet)로 확인합니다.
- Sandbox는 재시작하면 포지션이 사라지므로, 재시작할 때마다 새 결과 폴더에서 처음부터 다시 시작합니다.

| 결과 파일 (`results/paper_pair_short_<페어>_<시작 시각>/`) | 내용 |
|---|---|
| `equity_5m.csv` | 5분마다 자본 (잔고 + 미실현 손익 + 누적 펀딩비) |
| `rebalances.csv` | 리밸런싱마다 시각, 자본, 가격, 수량, 그때의 bid/ask |
| `fills.csv` | 체결 내역 + 체결 순간의 bid/ask, mid 대비 비용 |
| `funding_settlements.csv` | 정산 시각마다 직접 계산한 펀딩비 |
| `funding_live.csv` | OKX에서 받은 실시간 펀딩비 |
| `run_info.json` | 실행 설정, 첫 진입 기준 시각 |

## 코드

```
src/quant/strategies/pair_short.py   전략
src/quant/data.py                    경로 상수 등 데이터 도구
src/quant/report.py                  Nautilus 기본 결과 저장
scripts/download_okx_pairs.py        OKX 상품 정보 + 5분봉 + 펀딩비 -> Nautilus catalog
scripts/archive_okx_funding.py       OKX 펀딩비 이력 누적 저장 (OKX는 최근 약 3개월만 제공)
backtests/run_pair_short_okx.py      페어 하나씩 백테스트 실행 + 손익 분해 + 그래프
tests/test_pair_short.py             전략 동작 테스트
live/paper_pair_short_okx.py         페이퍼 트레이딩 (OKX 실시간 데이터 + Nautilus Sandbox 체결)
live/dashboard.py                    페이퍼 트레이딩 대시보드 (요약 표 + tearsheet, HTTP 비밀번호)
deploy/                              서버 설치 스크립트, systemd 서비스 (페이퍼 3개, 대시보드, 펀딩비 수집)
```

```bash
uv sync
uv run python scripts/download_okx_pairs.py
uv run python backtests/run_pair_short_okx.py --pair SOXL   # TQQQ, SKUU 도 같은 방식
uv run pytest tests/test_pair_short.py -v

# 페이퍼 트레이딩 (Ctrl+C 로 종료) + 대시보드 (http://localhost:8080)
uv run python live/paper_pair_short_okx.py --pair SOXL
DASHBOARD_PASSWORD=<8자 이상> uv run python live/dashboard.py

# Ubuntu 서버에 설치 (systemd 서비스 등록, 이미 돌고 있는 페이퍼는 재시작하지 않음)
bash deploy/setup_server.sh
```

