# -*- coding: utf-8 -*-
"""네이버 스포츠 문자중계 relay 미러 — 당일·전날 1군 경기를 GitHub raw 로 복제한다.

왜 필요한가
  앱(로컬 HTML)은 브라우저 CORS·기기 네트워크 제약 때문에 api-gw.sports.naver.com 을
  직접 못 부를 수 있다. 앱은 먼저 api-gw 를 직접 조회하고, 실패하면 이 미러
  (raw.githubusercontent.com / jsDelivr, Access-Control-Allow-Origin: *)를 읽는다.

저장 구조  data/relay/{gameId}.json
  { "gameId": "20260405HHOB02026", "savedAt": "2026-..T..+09:00", "source": "api-gw.sports.naver.com",
    "inn": 9, "innings": { "1": {<result.textRelayData>}, ... } }
  · 앱의 parseRelay(ng, rawInns) 가 그대로 읽는다 (rawInns[inning] = textRelayData).
  · 경기 후 3일이 지난 파일은 지운다(저장소 부담 최소화).

사용
  python3 tools/fetch_relay.py                 # 오늘·어제(KST) 경기
  python3 tools/fetch_relay.py --date 20260405 # 특정 날짜(여러 번 지정 가능)
  python3 tools/fetch_relay.py --game 20260405HHOB02026   # 경기 ID 직접 지정(반복 가능)
  python3 tools/fetch_relay.py --watchlist tools/relay_watch.txt --recent 5
  python3 tools/fetch_relay.py --probe         # API 연결 상태만 점검
  python3 tools/fetch_relay.py --prune-days 3
실패해도 동기화 전체를 깨지 않는다(경고만 출력, exit 0).

v22.52 — 오프시즌·과거 경기 백필:
  · --game / --watchlist / --recent 로 지정한 경기는 이미 미러가 있으면 건너뛴다(--force 로 덮어쓰기).
  · 비시즌(당일·전날 경기 0건)이어도 watchlist·recent 경기를 조금씩 채워, 앱의 GitHub 미러
    폴백이 '최근·주요 경기'에서도 실제로 동작하도록 한다.
  · --probe 는 api-gw 응답 시간·HTTP 상태·오류를 로그로 남긴다.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
RELAY_DIR = os.path.join(DATA, 'relay')
GAMES = os.path.join(DATA, 'kbo1_games.json')
KST = timezone(timedelta(hours=9))
RELAY_API = 'https://api-gw.sports.naver.com/schedule/games/{game_id}/relay?inning={inning}'
HEADERS = {
    'Origin': 'https://m.sports.naver.com',
    'Referer': 'https://m.sports.naver.com/kbaseball/game/index',
    'Accept': 'application/json',
    'User-Agent': ('Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/131.0.0.0 Mobile Safari/537.36'),
}
MAX_INN = 15
TIMEOUT = 12


def log(msg):
    print('[relay] ' + str(msg), flush=True)


def naver_game_id(g):
    gid = str(g.get('gid') or '')
    if not gid and str(g.get('id', '')).startswith('kbo1_'):
        gid = str(g['id'])[5:]
    if len(gid) < 10:
        return ''
    return gid + gid[:4]


def get_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode('utf-8'))


def probe_api(game_id='20260405HHOB02026'):
    """api-gw 연결 상태 점검 — 응답 시간·HTTP 상태·오류를 그대로 로그에 남긴다."""
    url = RELAY_API.format(game_id=game_id, inning=1)
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
            log('probe OK status=%s time=%.2fs bytes=%d' % (r.status, time.time() - t0, len(body)))
            return True
    except urllib.error.HTTPError as e:
        log('probe HTTP %s time=%.2fs (%s)' % (e.code, time.time() - t0, e.reason))
    except Exception as e:
        log('probe FAIL time=%.2fs %s: %s' % (time.time() - t0, type(e).__name__, e))
    return False


def fetch_game(game_id):
    """1이닝 응답의 inn 값으로 2..N 을 이어 받아 합친다."""
    first = get_json(RELAY_API.format(game_id=game_id, inning=1))
    trd = ((first or {}).get('result') or {}).get('textRelayData')
    if not trd:
        return None
    innings = {'1': trd}
    try:
        max_inn = min(MAX_INN, max(1, int(trd.get('inn') or 1)))
    except Exception:
        max_inn = 1
    for n in range(2, max_inn + 1):
        try:
            j = get_json(RELAY_API.format(game_id=game_id, inning=n))
            t = ((j or {}).get('result') or {}).get('textRelayData')
            if t:
                innings[str(n)] = t
        except Exception as e:  # 한 이닝 실패는 나머지로 보완
            log('inning %d 실패 %s: %s' % (n, game_id, e))
        time.sleep(0.15)
    return {'gameId': game_id, 'savedAt': datetime.now(KST).isoformat(timespec='seconds'),
            'source': 'api-gw.sports.naver.com', 'inn': max_inn, 'innings': innings}


def load_games():
    try:
        d = json.load(open(GAMES, encoding='utf-8'))
        return d.get('kbo1_games', d if isinstance(d, list) else [])
    except Exception as e:
        log('경기 목록 로드 실패: ' + str(e))
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', action='append', default=[], help='YYYYMMDD (KST) — 미지정 시 오늘·어제')
    ap.add_argument('--game', action='append', default=[], help='Naver gameId 직접 지정 (반복 가능)')
    ap.add_argument('--watchlist', default='', help='gameId 한 줄씩 적은 파일')
    ap.add_argument('--recent', type=int, default=0, help='최근 종료 경기 N개 (미러가 없는 경기만 백필)')
    ap.add_argument('--probe', action='store_true', help='API 연결 상태만 점검하고 종료')
    ap.add_argument('--force', action='store_true', help='이미 미러가 있어도 덮어쓴다')
    ap.add_argument('--prune-days', type=int, default=3)
    ap.add_argument('--include-all', action='store_true', help='상태와 무관하게 그 날 모든 경기 시도')
    args = ap.parse_args()

    if args.probe:
        probe_api(args.game[0] if args.game else '20260405HHOB02026')
        return 0

    if args.date:
        dates = [str(x).replace('-', '') for x in args.date]
    else:
        envd = os.environ.get('KBO_RELAY_DATE', '').strip()
        if envd:
            dates = [envd.replace('-', '')]
        else:
            now = datetime.now(KST)
            dates = [now.strftime('%Y%m%d'), (now - timedelta(days=1)).strftime('%Y%m%d')]

    os.makedirs(RELAY_DIR, exist_ok=True)
    games = load_games()
    todo = []
    seen_ids = set()

    def add_todo(nid, g, exists_ok=False):
        if not nid or nid in seen_ids:
            return
        seen_ids.add(nid)
        todo.append((nid, g, exists_ok))

    for g in games:
        if str(g.get('date_iso') or '') not in dates:
            continue
        st = str(g.get('status') or '')
        if not args.include_all and st and ('예정' in st or '취소' in st or '미편성' in st):
            continue
        nid = naver_game_id(g)
        if nid:
            add_todo(nid, g)

    date_count = len(todo)

    # v22.52 — 명시 지정(game/watchlist) + 최근 종료 경기 백필(오프시즌에도 미러를 채운다)
    extra_ids = []
    for x in args.game:
        if str(x).strip():
            extra_ids.append(str(x).strip())
    if args.watchlist:
        wl = args.watchlist if os.path.isabs(args.watchlist) else os.path.join(ROOT, args.watchlist)
        try:
            for ln in open(wl, encoding='utf-8').read().splitlines():
                s = ln.split('#')[0].strip()
                if s:
                    extra_ids.append(s)
        except Exception as e:
            log('watchlist 읽기 실패: ' + str(e))
    by_nid = {}
    for g in games:
        nid = naver_game_id(g)
        if nid:
            by_nid[nid] = g
    # v22.53 — 포스트시즌·올스타전은 Naver gameId 접두가 4444/3333/5555/7777/9999 라
    # naver_game_id() 추정(gid+연도)과 다르다. 실측 대조표(data/relay/game_ids_2026.json)로 보완.
    try:
        gmap = json.load(open(os.path.join(RELAY_DIR, 'game_ids_2026.json'), encoding='utf-8'))
        for gm in gmap.get('games') or []:
            nid = str(gm.get('gameId') or '')
            if nid and nid not in by_nid:
                by_nid[nid] = {
                    'date_iso': str(gm.get('date') or '').replace('-', ''),
                    'away': gm.get('away'), 'home': gm.get('home'),
                    'as': gm.get('awayScore'), 'hs': gm.get('homeScore'),
                    'series': gm.get('series'),
                }
    except Exception as e:
        log('game_ids_2026 매핑 없음: ' + str(e))
    for nid in extra_ids:
        add_todo(nid, by_nid.get(nid, {}), exists_ok=True)

    if args.recent and args.recent > 0 and date_count == 0:
        # 종료 경기 중 최신 날짜부터 — 이미 미러가 있는 경기는 건너뛰고 args.recent 개를 채운다
        # (당일·전날 경기가 있는 시즌 중에는 돌지 않는다 — 저장소 용량 보호)
        finals = []
        for g in games:
            st = str(g.get('status') or '')
            if '종료' not in st:
                continue
            nid = naver_game_id(g)
            if not nid:
                continue
            finals.append((str(g.get('date_iso') or ''), nid, g))
        finals.sort(key=lambda x: x[0], reverse=True)
        added = 0
        for d, nid, g in finals:
            if added >= args.recent:
                break
            if nid in seen_ids:
                continue
            if os.path.exists(os.path.join(RELAY_DIR, nid + '.json')):
                continue
            add_todo(nid, g, exists_ok=True)
            added += 1

    log('대상 날짜 %s · 경기 %d건 (백필 포함 총 %d건)' % (','.join(dates), date_count, len(todo)))
    ok = 0
    net_fail = 0
    for nid, g, exists_ok in todo:
        out = os.path.join(RELAY_DIR, nid + '.json')
        if exists_ok and not args.force and os.path.exists(out):
            continue
        if net_fail >= 1:
            log('연결 실패가 확인돼 나머지 경기 건너뜀: ' + nid)
            break
        try:
            res = fetch_game(nid)
        except Exception as e:
            log('실패 %s (%s %s): %s' % (nid, g.get('away', ''), g.get('home', ''), e))
            net_fail += 1
            continue
        if not res:
            log('응답에 문자중계 없음: ' + nid)
            continue
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(res, f, ensure_ascii=False, separators=(',', ':'))
        ok += 1
        log('저장 %s — %d이닝, %d bytes' % (nid, res['inn'], os.path.getsize(out)))
    log('완료: %d/%d건 저장' % (ok, len(todo)))

    # v22.52 — data/relay/index.json: 앱이 '미러 보유 경기'를 즉시 판별하고 안내·이동에 쓴다
    try:
        out_games = {}
        for fn in sorted(os.listdir(RELAY_DIR)):
            if not fn.endswith('.json') or fn == 'index.json' or fn == 'game_ids_2026.json':
                continue
            nid2 = fn[:-5]
            g2 = by_nid.get(nid2, {})
            p2 = os.path.join(RELAY_DIR, fn)
            inn2 = 0
            saved2 = ''
            try:
                j2 = json.load(open(p2, encoding='utf-8'))
                inn2 = int(j2.get('inn') or len(j2.get('innings') or {}))
                saved2 = str(j2.get('savedAt') or '')
            except Exception:
                pass
            d2 = str(g2.get('date_iso') or nid2[:8])
            out_games[nid2] = {
                'date': d2,
                'dateLabel': (d2[4:6] + '.' + d2[6:8]) if len(d2) == 8 else d2,
                'away': str(g2.get('away') or ''), 'home': str(g2.get('home') or ''),
                'score': ('%s:%s' % (g2.get('as'), g2.get('hs'))) if g2.get('as') is not None and g2.get('hs') is not None else '',
                'series': str(g2.get('series') or ''),
                'inn': inn2, 'savedAt': saved2,
            }
        idx = {'schema': 1, 'generatedAt': datetime.now(KST).isoformat(timespec='seconds'), 'games': out_games}
        with open(os.path.join(RELAY_DIR, 'index.json'), 'w', encoding='utf-8') as f:
            json.dump(idx, f, ensure_ascii=False, separators=(',', ':'))
        log('index.json — 미러 보유 경기 %d건' % len(out_games))
    except Exception as e:
        log('index 작성 실패: ' + str(e))

    # 오래된 미러 정리 (watchlist 경기 = 보존 대상은 지우지 않는다)
    try:
        protect = set()
        wl_protect = args.watchlist if args.watchlist else os.path.join('tools', 'relay_watch.txt')
        wl_protect = wl_protect if os.path.isabs(wl_protect) else os.path.join(ROOT, wl_protect)
        try:
            for ln in open(wl_protect, encoding='utf-8').read().splitlines():
                s = ln.split('#')[0].strip()
                if s:
                    protect.add(s)
        except Exception:
            pass
        cutoff = datetime.now(KST) - timedelta(days=max(1, args.prune_days))
        for fn in os.listdir(RELAY_DIR):
            if not fn.endswith('.json') or fn == 'index.json' or fn == 'game_ids_2026.json':
                continue
            if fn[:-5] in protect:
                continue
            p = os.path.join(RELAY_DIR, fn)
            if datetime.fromtimestamp(os.path.getmtime(p), KST) < cutoff:
                os.remove(p)
    except Exception as e:
        log('정리 실패: ' + str(e))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        log('오류: ' + str(e))
        sys.exit(0)
