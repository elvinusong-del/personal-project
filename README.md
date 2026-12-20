# OKX 주식 무기한 선물 페어 숏 백테스트 (NautilusTrader)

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

## 코드

```
src/quant/strategies/pair_short.py   전략
src/quant/data.py                    경로 상수 등 데이터 도구
src/quant/report.py                  Nautilus 기본 결과 저장
scripts/download_okx_pairs.py        OKX 상품 정보 + 5분봉 + 펀딩비 -> Nautilus catalog
backtests/run_pair_short_okx.py      페어 하나씩 백테스트 실행 + 손익 분해 + 그래프
tests/test_pair_short.py             전략 동작 테스트
```

```bash
uv sync
uv run python scripts/download_okx_pairs.py
uv run python backtests/run_pair_short_okx.py --pair SOXL   # TQQQ, SKUU 도 같은 방식
uv run pytest tests/test_pair_short.py -v
```

이 저장소는 개인 연구용 백테스트이며 투자 권유가 아닙니다.
