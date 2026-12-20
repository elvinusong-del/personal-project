# OKX 주식 무기한 선물 페어 숏 백테스트 (NautilusTrader)

레버리지 롱 ETF와 인버스 ETF를 추종하는 **OKX 무기한 선물을 둘 다 숏**으로 들고,
**5일(120시간)마다** 두 숏의 금액을 `현재 자본 ÷ 2`로 다시 맞추는 전략의 백테스트입니다.

| 페어 | 레버리지 |
|---|---|
| SOXL / SOXS | 3배 (반도체) |
| TQQQ / SQQQ | 3배 (나스닥 100) |
| SKUU / SKDD | 2배 (SK하이닉스) |

변동성이 클수록 레버리지 롱과 인버스 상품이 함께 녹아내리는 효과(변동성 감쇠)를 숏으로 가져가는 구조입니다.
손익은 **가격 손익 + 펀딩비 − 수수료·슬리피지**로 나눠서 봅니다.

## 설정 (계획서 v1.8)

| 항목 | 값 |
|---|---|
| 기간 | 2026-09-16 00:30 ~ 2026-12-20 UTC (OKX 펀딩비 이력이 제공되는 기간) |
| 자본 / 레버리지 | 페어마다 10,000 USDT, 레버리지 1 (종목당 숏 = 자본 ÷ 2, 복리) |
| 리밸런싱 | 2026-09-16 00:30 UTC부터 정확히 120시간마다 (주말 포함, 펀딩 정산 시각 00·08·16시와 겹치지 않게 30분 비킴) |
| 데이터 | OKX 5분봉 + 8시간 펀딩비 (실제 정산값) |
| 비용 | taker 수수료 0.05% + 슬리피지 0.05% (가정값) |
| 체결 | 리밸런싱 시각의 봉 종가 (`BestPriceFillModel`), 지연 없음 |

자세한 결정 과정은 [`무기한 선물 페어 숏 백테스트 계획서.md`](무기한%20선물%20페어%20숏%20백테스트%20계획서.md)에 있습니다.

## 구조

```
src/quant/strategies/pair_short.py   전략 (설정 / 시작 준비 / 자본 계산 / 리밸런싱)
src/quant/data.py                    경로 상수 등 데이터 도구
src/quant/report.py                  Nautilus 기본 결과 저장 (orders, fills, positions, account, stats, tearsheet)
scripts/download_okx_pairs.py        OKX 상품 정보 + 5분봉 + 펀딩비 -> Nautilus catalog
backtests/run_pair_short_okx.py      페어 하나씩 백테스트 실행 + 손익 분해 + 그래프
tests/test_pair_short.py             정답을 아는 가짜 데이터로 전략 동작 확인 (8개)
```

## 실행

```bash
uv sync                                                   # 의존성 설치 (Python 3.13, nautilus_trader 2.0 rc)
uv run python scripts/download_okx_pairs.py               # 데이터 받기 -> catalog/
uv run python backtests/run_pair_short_okx.py --pair SOXL # SOXL/SOXS
uv run python backtests/run_pair_short_okx.py --pair TQQQ # TQQQ/SQQQ
uv run python backtests/run_pair_short_okx.py --pair SKUU # SKUU/SKDD
uv run pytest tests/test_pair_short.py -v
```

결과는 `results/pair_short_<페어>_<시각>/`에 저장됩니다. **수익률·낙폭은 `summary.csv`와 `pnl.png`를 기준으로 봅니다.**
Nautilus 기본 `tearsheet.html`·`stats.csv`는 확정 손익만 세서, 끝까지 들고 있는 숏의 미실현 손익이 빠져 있습니다.

## 결과 (2026-09-16 ~ 2026-12-20, 리밸런싱 20회)

| 페어 | 최종 자본 | 수익률 | 최대 낙폭 | 가격 손익 | 펀딩비 | 수수료+슬리피지 |
|---|---|---|---|---|---|---|
| SOXL/SOXS | 13,786 | +37.9% | −6.9% | +3,696 | +135 | −45 |
| TQQQ/SQQQ | 10,833 | +8.3% | −1.3% | +735 | +121 | −23 |
| SKUU/SKDD | 12,436 | +24.4% | −10.1% | +2,998 | −524 | −38 |

![SOXL/SOXS](results/SOXL_SOXS/pnl.png)
![TQQQ/SQQQ](results/TQQQ_SQQQ/pnl.png)
![SKUU/SKDD](results/SKUU_SKDD/pnl.png)

위: 자본 곡선 (점선 = 시작 자본 10,000). 아래: 누적 손익 분해 (세로 회색 선 = 리밸런싱).
11-23 월요일 14:00 UTC 부근의 급등락은 미국 장 시작 전 거래가 적은 시간에 선물 가격이 잠깐 비정상적으로 움직인 것으로,
리밸런싱 시각이 아니라 최종 손익에는 영향이 없습니다.

페어별 결과 파일 (`results/<페어>/`):

| 파일 | 내용 |
|---|---|
| `summary.csv` | 최종 자본, 수익률, 최대 낙폭, 손익 분해 |
| `pnl.png` | 위 그래프 |
| `rebalances.csv` | 리밸런싱마다 시각, 자본, 종목별 가격, 리밸런싱 전·목표 수량 |
| `fills_detail.csv` | 체결 내역 (수수료 칸에는 슬리피지 0.05%가 합쳐져 있음) |

검증:
- 엔진 계좌 기준 최종 자본과, 가격 손익·펀딩비·비용을 따로 계산해 더한 값이 소수점 둘째 자리까지 일치합니다.
- 같은 전략을 실제 ETF 종가로 다시 계산한 가격 손익과 비교했습니다 (SOXL +3,599 / TQQQ +609 / SKUU +2,921). 5일 구간별 상관은 0.96~0.98입니다.
- 미국 장 마감 시각 기준 선물과 ETF의 가격 차이는 평균 +0.07~0.18%입니다.

한계:
- 표본이 약 3개월(리밸런싱 20회)로 짧아서 수익성에 대한 통계적 결론은 낼 수 없습니다.
- 슬리피지 0.05%는 가정값입니다. SQQQ는 거래량이 0인 5분봉이 6%입니다.
- 증거금과 강제 청산은 모델링하지 않았습니다 (레버리지 1 기준).
- SKDD 숏은 펀딩비 부담이 큽니다 (3개월에 자본의 약 5%).

이 저장소는 개인 연구용 백테스트이며 투자 권유가 아닙니다.
