#!/usr/bin/env bash
# 오라클 서버(Ubuntu 24.04, 사용자 ubuntu)에 페어 숏 페이퍼 트레이딩을 설치하고 시작한다.
#
# 처음 설치 (서버에서):
#   git clone https://github.com/elvinusong-del/personal-project.git ~/personal-project
#   bash ~/personal-project/deploy/setup_server.sh
#
# 코드를 업데이트한 뒤 다시 실행해도 된다 (git pull -> 설치 -> 서비스 재시작).
# 주의: 서비스를 재시작하면 Sandbox 포지션이 사라져 페이퍼 트레이딩이 새 폴더에서 처음부터 다시 시작한다.

set -euo pipefail

REPO_URL="https://github.com/elvinusong-del/personal-project.git"
APP_DIR="$HOME/personal-project"
PAIRS="SOXL TQQQ SKUU"

echo "== 1. uv 설치"
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"
uv --version

echo "== 2. 코드 받기"
if [ -d "$APP_DIR/.git" ]; then
    git -C "$APP_DIR" pull --ff-only
else
    git clone "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"

echo "== 3. 패키지 설치 (uv.lock 과 같은 버전)"
uv sync --frozen
uv run --frozen python -c "import nautilus_trader; print('nautilus_trader', nautilus_trader.__version__)"

echo "== 4. 테스트"
uv run --frozen pytest tests -q

echo "== 5. 펀딩비 이력 받기 (처음 한 번)"
uv run --frozen python scripts/archive_okx_funding.py

echo "== 6. systemd 서비스 등록과 시작"
sudo cp deploy/pair-short-paper@.service deploy/okx-funding-archive.service deploy/okx-funding-archive.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now okx-funding-archive.timer
for p in $PAIRS; do
    sudo systemctl enable "pair-short-paper@$p"
    sudo systemctl restart "pair-short-paper@$p"
done

echo "== 완료"
systemctl --no-pager list-timers okx-funding-archive.timer
for p in $PAIRS; do
    systemctl --no-pager --lines=0 status "pair-short-paper@$p" | head -3
done
echo "로그 보기: journalctl -u pair-short-paper@SOXL -f"
echo "결과 폴더: $APP_DIR/results/"
