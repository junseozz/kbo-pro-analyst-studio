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
  python3 tools/fetch_relay.py --prune-days 3
실패해도 동기화 전체를 깨지 않는다(경고만 출력, exit 0).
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
    ap.add_argument('--prune-days', type=int, default=3)
    ap.add_argument('--include-all', action='store_true', help='상태와 무관하게 그 날 모든 경기 시도')
    args = ap.parse_args()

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
    for g in games:
        if str(g.get('date_iso') or '') not in dates:
            continue
        st = str(g.get('status') or '')
        if not args.include_all and st and ('예정' in st or '취소' in st or '미편성' in st):
            continue
        nid = naver_game_id(g)
        if nid:
            todo.append((nid, g))

    log('대상 날짜 %s · 경기 %d건' % (','.join(dates), len(todo)))
    ok = 0
    net_fail = 0
    for nid, g in todo:
        out = os.path.join(RELAY_DIR, nid + '.json')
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

    # 오래된 미러 정리
    try:
        cutoff = datetime.now(KST) - timedelta(days=max(1, args.prune_days))
        for fn in os.listdir(RELAY_DIR):
            if not fn.endswith('.json'):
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
