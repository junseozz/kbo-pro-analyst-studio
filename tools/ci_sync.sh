#!/usr/bin/env bash
# KBO 자동 동기화 실행부 — GitHub Actions 워크플로(.github/workflows/kbo-auto-sync.yml)는
# 몇 줄만 두고, 실제 동작은 이 파일 하나에 모은다.
# 워크플로 파일은 GitHub App 권한(workflows) 때문에 자동으로 고칠 수 없지만
# 이 스크립트는 tools/ 아래라 그대로 푸시할 수 있어, 앞으로 동작 변경은 여기서만 한다.
set -u
cd "$(dirname "$0")/.."

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
STAMP="$(TZ=Asia/Seoul date +'%Y-%m-%d %H:%M') KST"
PY="$(command -v python3 || command -v python)"

# 1회 동기화: 뉴스 수집(+ sync_kbo_server 로 KBO 공식 등록·공지 확인) → manifest 정합.
sync_once() {
  "$PY" tools/update_news.py || echo "::warning::update_news.py 실패 — 기존 데이터 유지"
  "$PY" tools/sync_kbo_server.py || echo "::warning::sync_kbo_server.py 실패 — 기존 데이터 유지"
  "$PY" tools/intl_expire.py || echo "::warning::intl_expire.py 실패 — 기존 데이터 유지"
  # v22.47 — 네이버 문자중계 relay 미러(당일·전날 → data/relay). CORS 로 직접 조회가 막힐 때 앱이 읽는다.
  # v22.52 — api-gw 연결 상태 점검을 로그에 남기고, 비시즌엔 watchlist·최근 종료 경기를 백필한다.
  "$PY" tools/fetch_relay.py --probe || echo "::warning::relay probe 실패"
  "$PY" tools/fetch_relay.py --watchlist tools/relay_watch.txt --recent 2 || echo "::warning::fetch_relay.py 실패 — 기존 미러 유지"
  # v22.56 — 퓨처스 실측 스플릿·공식 세이버·리그 상수·구장 PF·경기 흐름 재생성(futures_games/core 변경 시 자동)
  "$PY" tools/build_futures_ext.py || echo "::warning::build_futures_ext.py 실패 — 기존 futures_ext 유지"
  "$PY" tools/verify_manifest.py --fix
  "$PY" tools/verify_manifest.py   # 남은 불일치가 있으면 여기서 0이 아닌 종료코드가 된다
}

status=0
sync_once || status=$?

git add data/
if git diff --cached --quiet; then
  echo "변경 없음 — 커밋 생략"
  exit "$status"
fi
git commit -m "chore: KBO auto sync $STAMP" || true

for attempt in 1 2 3; do
  if git pull --rebase origin main; then
    if git push origin main; then
      echo "push 완료 (attempt $attempt)"
      exit "$status"
    fi
  else
    echo "rebase 충돌 — origin/main 기준으로 다시 만든다"
    git rebase --abort || true
    git reset --hard origin/main
    sync_once || status=$?
    git add data/
    git commit -m "chore: KBO auto sync $STAMP" || true
  fi
  sleep 10
done

echo "::error::push 실패 — 다음 스케줄에서 다시 시도한다"
exit 1
