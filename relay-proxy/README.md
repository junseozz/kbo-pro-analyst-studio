# KBO 실시간 라이브 중계 프록시 (relay-proxy)

앱(`KBO_PRO_ANALYST_STUDIO_v22.56.html` 이상)이 경기 중 **15초마다** 네이버 스포츠 문자중계 relay를
받아 ABS존·이닝별 상세·승률을 갱신할 때, 폰 `file://`에서는 네이버 API의 CORS 정책
(`Access-Control-Allow-Origin: https://m.sports.naver.com`) 때문에 직접 호출이 막킨다.
이 프록시가 네이버 JSON을 **변형 없이 그대로** 받아 `Access-Control-Allow-Origin: *` 로 넘겨 준다.

- 경로: `GET /relay/{gameId}?inning={N}` · 상태: `GET /health`
- gameId 검증: `^[A-Za-z0-9]{15,24}$` — 정규시즌(`20260405HHOB02026`), 시범경기(`20260312KTLT02026`),
  포스트시즌 2026(`4444…` WC · `3333…` 준PO · `5555…` PO · `7777…` KS), 2027 시즌 이후의 같은 형식 모두 허용.
  (올스타전은 앱 우선순위 대상에서 제외했지만 같은 형식이라 필요하면 그대로 동작한다.)
- inning 검증: `1..15` 정수. 그 외 경로는 404 — 임의 URL 을 넘겨주는 오픈 프록시가 아니다.
- 응답 헤더: `Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, OPTIONS`,
  `Cache-Control: no-store` (라이브는 항상 최신 응답을 그대로 받는다).

## 1) Cloudflare Worker — 계정만 있으면 1~3분 (가장 추천)

1. https://dash.cloudflare.com → **Workers & Pages** → **Create** → **Create Worker**
2. 이름을 `kbo-relay-proxy` 로 정하고 **Deploy** → **Edit code**
3. 편집기의 내용을 전부 지우고 이 폴더의 **`worker.js` 전체를 붙여넣기** → **Deploy**
4. 주소 확인: `https://kbo-relay-proxy.<내 서브도메인>.workers.dev/health`
   → `{"ok":true,"service":"kbo-relay-proxy",...}` 가 보이면 끝.
   라이브 확인: `/relay/20260405HHOB02026?inning=1` → `result.textRelayData` 가 있는 JSON.

CLI 로 올리려면: `cd relay-proxy && npx wrangler deploy` (`wrangler.toml` 사용).
무료 티어(하루 10만 요청)로 한 경기(3시간·15초 갱신·이닝별 요청 약 9회/갱신)에 1만 요청 안팎이라 넉넉하다.

> Cloudflare Worker 는 접속한 사용자와 가까운 지역(KR 에지)에서 실행되지만, 실제로 네이버가 그 출구 IP를
> 허용하는지는 **배포 후 `/relay/...` 로 한 번 확인**해야 한다. 막히면 아래 2) 한국 IP PC 방식을 쓴다.

## 2) 한국 IP PC · 라즈베리파이 · 국내 VM — 한 줄 실행

저장소를 받은 폴더에서 (Python 3.9+ 표준 라이브러리만 사용, 설치할 것 없음):

```bash
python3 tools/live_relay_proxy.py --port 8787
```

- 같은 Wi-Fi의 폰/PC 에서는 `http://<PC의 LAN IP>:8787` (예: `http://192.168.0.12:8787`)
- 외부에서 https 로 쓰려면 Cloudflare Tunnel 등으로 이 포트를 감싼다:
  `cloudflared tunnel --url http://localhost:8787` → 나온 `https://....trycloudflare.com` 주소 사용
- 상태 확인: `curl http://localhost:8787/health`
- 검증 모드(오프라인): `python3 tools/live_relay_proxy.py --port 8787 --upstream-file data/relay/20260405HHOB02026.json`

## 3) 앱에 주소 넣기 — HTML 재빌드 없이 한 줄

`data/live_patch.json` 맨 끝에 있는 `"relay_proxy_url": ""` 를 발급받은 주소로 바꾼다(끝 슬래시 없이).

```json
"relay_proxy_url": "https://kbo-relay-proxy.my-sub.workers.dev"
```

```bash
python3 tools/verify_manifest.py --fix     # live_patch.js 래퍼 재생성
git add data/live_patch.json data/live_patch.js && git commit -m "chore: live relay proxy URL 활성화" && git push
```

앱을 새로고침하면(또는 20초 안에 자동 패치) 라이브 경기에서 상태 배지가
`● 연결됨 · N이닝 · 실시간 프록시` 로 바뀐다. 주소를 다시 `""` 로 되돌리면 기존 동작
(① 네이버 직접 → ② GitHub 미러)으로 완전히 돌아간다.

## 요청 순서 (v22.56)

1. `relay_proxy_url` 이 설정돼 있으면 **프록시 최우선** (`{url}/relay/{gameId}?inning=N`, 15초마다 자동 재조회)
2. 프록시 실패 시 **네이버 직접** (`api-gw.sports.naver.com`, 한국 PC·확장 환경)
3. 계속 실패하면 **GitHub 미러** (`data/relay/{gameId}.json`, raw → jsDelivr → 최신 커밋 SHA)

`relay_proxy_url` 이 비어 있으면 1번을 건너뛰어 v22.55와 동일하게 동작한다.
포스트시즌·시범경기 gameId 변환(`NGID_FIX`, `game_ids_2026.json`)은 프록시 경유 시에도
`V2241.relay.naverGidOf()` 가 동일하게 적용된다.
