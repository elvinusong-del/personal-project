#!/usr/bin/env bash
# 오라클 서버(Ubuntu 24.04, 사용자 ubuntu)에 페어 숏 페이퍼 트레이딩을 설치하고 시작한다.
#
# 처음 설치 (서버에서):
#   git clone https://github.com/elvinusong-del/personal-project.git ~/personal-project
#   bash ~/personal-project/deploy/setup_server.sh
#
# 코드를 업데이트한 뒤 다시 실행해도 된다 (git pull -> 설치 -> 대시보드 재시작).
# 이미 돌고 있는 페이퍼 트레이딩 서비스는 재시작하지 않는다 (재시작하면 Sandbox 포지션이 사라져 처음부터 다시 시작).
# 페이퍼 트레이딩에 새 코드를 반영하려면 직접: sudo systemctl restart pair-short-paper@SOXL (TQQQ, SKUU)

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

echo "== 6. 자동 업데이트가 페이퍼 서비스를 재시작하지 않게 설정 (needrestart)"
# 2026-12-25: libc6 보안 업데이트 뒤 needrestart 가 서비스를 재시작해 Sandbox 포지션이 초기화됐다.
# 보안 업데이트 설치는 그대로 자동이다.
if [ -d /etc/needrestart/conf.d ]; then
    echo '$nrconf{override_rc}{qr(^pair-short-paper@.+\.service$)} = 0;' \
        | sudo tee /etc/needrestart/conf.d/90-pair-short.conf >/dev/null
    sudo perl -c /etc/needrestart/conf.d/90-pair-short.conf
fi

echo "== 7. systemd 서비스 등록과 시작"
sudo cp deploy/pair-short-paper@.service deploy/okx-funding-archive.service deploy/okx-funding-archive.timer \
        deploy/pair-short-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now okx-funding-archive.timer
for p in $PAIRS; do
    # --now: 멈춰 있으면 시작, 이미 돌고 있으면 그대로 둔다 (포지션 유지)
    sudo systemctl enable --now "pair-short-paper@$p"
done

echo "== 8. 대시보드 (http://서버IP:8080)"
ENV_FILE=/etc/pair-short-dashboard.env
if ! sudo test -f "$ENV_FILE"; then
    PW="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
    printf 'DASHBOARD_USER=admin\nDASHBOARD_PASSWORD=%s\n' "$PW" | sudo tee "$ENV_FILE" >/dev/null
    sudo chmod 600 "$ENV_FILE"
    echo "대시보드 비밀번호를 새로 만들었다 -> 아이디 admin / 비밀번호 $PW"
    echo "(다시 보기: sudo cat $ENV_FILE)"
fi
sudo systemctl enable pair-short-dashboard
sudo systemctl restart pair-short-dashboard

echo "== 완료"
systemctl --no-pager list-timers okx-funding-archive.timer
for s in pair-short-paper@SOXL pair-short-paper@TQQQ pair-short-paper@SKUU pair-short-dashboard; do
    systemctl --no-pager --lines=0 status "$s" | head -3
done
echo "로그 보기: journalctl -u pair-short-paper@SOXL -f"
echo "결과 폴더: $APP_DIR/results/"
echo "대시보드: 오라클 Security List 와 서버 방화벽에서 TCP 8080 을 연 뒤 http://서버IP:8080"
