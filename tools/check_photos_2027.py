#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KBO 2027 공식 프로필 사진 자동 감지 — 구단별 공개 즉시 live_patch.json `photo_2027_ids` 반영.

동작:
  · data/core.json 의 1군·퓨처스 선수(현역)를 구단별로 묶는다(키움 2군 '고양' → '키움').
  · 구단마다 베테랑 대표 최대 3명에게 먼저 HEAD 요청
    (https://6ptotvmi5753.edge.naverncp.com/KBO_IMAGE/person/middle/2027/{pid}.jpg).
    200 OK(Content-Length > 1000바이트 · image/*)이 하나도 없으면 그 구단은 아직 미공개로 보고
    샘플 3회에서 끝낸다(비시즌 하루 36요청 수준).
  · 한 명이라도 200이면 그 구단 전원을 순차(간격 0.12초)로 조사해 200 ID 를 모두 모은다.
    이미 `photo_2027_ids` 에 있는 ID 는 다시 조사하지 않는다(신규 ID 만 확인).
  · data/live_patch.json 갱신 키(다른 키·player_patches 는 건드리지 않는다):
      photo_2027_ids        — 200 확인된 선수 ID 문자열의 정렬된 고유 목록
      photo_2027_teams      — 2027 사진이 공개 감지된 구단 목록
      photo_2027_checked_at — 마지막 점검 시각(KST ISO)
  · data/live_patch.js 래퍼도 같은 내용으로 다시 쓴다(verify_manifest --fix 와 동일 형식).

사용:
    python3 tools/check_photos_2027.py            # 점검 + live_patch.json/.js 갱신
    python3 tools/check_photos_2027.py --dry-run  # 파일 쓰지 않고 결과만 출력
"""
import json
import os
import re
import sys
import time
import datetime
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
KST = datetime.timezone(datetime.timedelta(hours=9))

PHOTO_YEAR = 2027
PHOTO_URL = 'https://6ptotvmi5753.edge.naverncp.com/KBO_IMAGE/person/middle/2027/{pid}.jpg'
MIN_BYTES = 1000            # 1000바이트 이하 응답은 빈 파일·플레이스홀더로 본다
SCAN_DELAY = 0.12           # 요청 간 간격(초) — CDN에 부담 주지 않게 천천히
SAMPLE_N = 3                # 구단별 사전 표본 인원
TIMEOUT = 10
USER_AGENT = 'Mozilla/5.0 (KBO photo 2027 check)'

SECTIONS = ('kbo1_hitters', 'kbo1_pitchers', 'futures_hitters', 'futures_pitchers')
# 퓨처스 구단명 → KBO 10개 구단명 (키움 2군 = 고양 히어로즈)
TEAM_ALIAS = {'고양': '키움'}
# 현역이 아닌 신분 — 2027 프로필 사진 대상에서 뺀다
INACTIVE_STATUS = {'은퇴', '방출', '코치 전환'}
# 출력·저장 순서 (10개 구단 → 퓨처스 별도 팀 상무·울산)
TEAM_ORDER = ['KIA', 'KT', 'LG', 'NC', 'SSG', '두산', '롯데', '삼성', '키움', '한화', '상무', '울산']

LP_HEADER = '/* KBO Pro Analyst Studio — v21.0 live patch (JSONP 대체 로더용 래퍼) */\n'
LP_CALL = 'window.V210_RECEIVE && window.V210_RECEIVE({});'.format


# ---------------------------------------------------------------- 대상 선수 모으기
def collect_teams(core):
    """team → {pid: row} (현역·숫자 pid 만). 1군 행을 우선하고 같은 리그면 경력 많은 쪽."""
    buckets = {}
    for sec in SECTIONS:
        league = 'KBO1' if sec.startswith('kbo1') else 'FUTURES'
        for p in (core.get(sec) or []):
            pid = str(p.get('pid') or p.get('id') or '').strip()
            if not pid.isdigit():
                continue
            if str(p.get('status') or '') in INACTIVE_STATUS:
                continue
            team = TEAM_ALIAS.get(p.get('team'), p.get('team'))
            if not team:
                continue
            row = {
                'pid': pid,
                'name': p.get('name') or '',
                'league': league,
                'g': int(p.get('g') or 0),
                'career': len(p.get('career') or []),
            }
            cur = buckets.setdefault(team, {}).get(pid)
            if (cur is None
                    or (league == 'KBO1' and cur['league'] != 'KBO1')
                    or (league == cur['league']
                        and (row['career'], row['g']) > (cur['career'], cur['g']))):
                buckets[team][pid] = row
    ordered = []
    for t in TEAM_ORDER:
        if buckets.get(t):
            ordered.append((t, buckets.pop(t)))
    for t in sorted(buckets):           # 예상 밖 새 구단명도 빠뜨리지 않는다
        if buckets[t]:
            ordered.append((t, buckets[t]))
    return ordered


def pick_sample(players):
    """구단 베테랑 대표 최대 3명 — 1군 경력·출전 많은 순(부족하면 퓨처스 포함)."""
    rows = list(players.values())
    k1 = [r for r in rows if r['league'] == 'KBO1']
    pool = k1 if len(k1) >= SAMPLE_N else rows
    pool = sorted(pool, key=lambda r: (-r['career'], -r['g'], r['pid']))
    return [r['pid'] for r in pool[:SAMPLE_N]]


def pid_key(pid):
    return (0, int(pid), '') if pid.isdigit() else (1, 0, pid)


# ---------------------------------------------------------------- 사진 존재 확인
def _probe_range(url):
    """HEAD 를 거부하거나 Content-Length 가 없을 때만 쓰는 보조 확인(Range GET)."""
    req = urllib.request.Request(url, method='GET', headers={
        'User-Agent': USER_AGENT, 'Range': 'bytes=0-%d' % (MIN_BYTES + 1)})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            ctype = (r.headers.get('Content-Type') or '').lower()
            if ctype and 'image' not in ctype:
                return False
            m = re.search(r'/(\d+)\s*$', r.headers.get('Content-Range') or '')
            if m:
                return int(m.group(1)) > MIN_BYTES
            cl = r.headers.get('Content-Length')
            if cl is not None:
                try:
                    return int(cl) > MIN_BYTES
                except ValueError:
                    pass
            return len(r.read(MIN_BYTES + 2)) > MIN_BYTES
    except urllib.error.HTTPError as e:
        return False if e.code in (404, 416) else None
    except Exception:
        return None


def probe(pid):
    """True=공개(200·이미지·1000B 초과) / False=미공개(404 등) / None=네트워크 오류(판정 보류)."""
    url = PHOTO_URL.format(pid=pid)
    req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status = getattr(r, 'status', None) or r.getcode()
            cl = r.headers.get('Content-Length')
            ctype = (r.headers.get('Content-Type') or '').lower()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        if e.code in (403, 405, 501):
            return _probe_range(url)
        return None
    except Exception:
        return None
    if status == 404:
        return False
    if status != 200:
        return None
    if ctype and 'image' not in ctype:
        return False
    if cl is None:
        return _probe_range(url)
    try:
        return int(cl) > MIN_BYTES
    except ValueError:
        return _probe_range(url)


# ---------------------------------------------------------------- main
def run(dry_run=False):
    with open(os.path.join(DATA, 'core.json'), encoding='utf-8') as f:
        core = json.load(f)
    lp_path = os.path.join(DATA, 'live_patch.json')
    lp_js_path = os.path.join(DATA, 'live_patch.js')
    with open(lp_path, encoding='utf-8') as f:
        lp = json.load(f)

    prev_ids = [str(x) for x in (lp.get('photo_2027_ids') or []) if str(x).strip()]
    prev_set = set(prev_ids)
    prev_teams = [str(x) for x in (lp.get('photo_2027_teams') or [])]

    teams = collect_teams(core)
    found_new = set()
    live_teams = []
    requests = 0
    errors = 0
    print('[photo2027] 대상 %d개 팀 · 기존 감지 ID %d명' % (len(teams), len(prev_set)))

    for team, players in teams:
        sample = pick_sample(players)
        results = []
        live = False
        for i, pid in enumerate(sample):
            r = probe(pid)
            requests += 1
            results.append(r)
            if r is None:
                errors += 1
            if r is True:
                live = True
                break
            if i < len(sample) - 1:
                time.sleep(SCAN_DELAY)
        if not live and team in prev_teams and results and all(r is None for r in results):
            live = True    # 기존 감지 구단이 일시 네트워크 오류로 빠지지 않게 유지
        if not live:
            mark = {True: '200', False: '404', None: 'ERR'}
            print('[photo2027] %s: 미공개 (표본 %s)' % (team, '/'.join(mark[r] for r in results)))
            continue

        live_teams.append(team)
        unknown = [pid for pid in sorted(players, key=pid_key) if pid not in prev_set]
        got = []
        for i, pid in enumerate(unknown):
            r = probe(pid)
            requests += 1
            if r is True:
                got.append(pid)
            elif r is None:
                errors += 1
            if i < len(unknown) - 1:
                time.sleep(SCAN_DELAY)
        for pid in got:
            found_new.add(pid)
        names = ', '.join('%s(%s)' % (players[p]['name'], p) for p in got[:8])
        print('[photo2027] %s: 공개 감지! 전원 %d명 조사 → 200 %d명 · 신규 %d명%s'
              % (team, len(unknown), len(got), len(got), (' — ' + names) if got else ''))
        if len(unknown) == 0:
            print('[photo2027] %s: 기존 감지 ID %d명 유지 (신규 없음)'
                  % (team, sum(1 for p in players if p in prev_set)))

    all_ids = sorted(prev_set | found_new, key=pid_key)
    total_players = sum(len(p) for _, p in teams)
    now_iso = datetime.datetime.now(KST).isoformat(timespec='seconds')
    print('[photo2027] 요약: 팀 %d개 공개 · 요청 %d회 · 오류 %d회 · 신규 %d명 · 전체 ID %d명 (현역 %d명 중)'
          % (len(live_teams), requests, errors, len(found_new), len(all_ids), total_players))
    if found_new:
        print('[photo2027] 신규 공개 ID:', ', '.join(sorted(found_new, key=pid_key)))

    lp['photo_2027_ids'] = all_ids
    lp['photo_2027_teams'] = live_teams
    lp['photo_2027_checked_at'] = now_iso

    if dry_run:
        print('[photo2027] --dry-run: 파일 쓰기 생략')
        return 0

    with open(lp_path, 'w', encoding='utf-8') as f:
        json.dump(lp, f, ensure_ascii=False, indent=1)
        f.write('\n')
    lp_min = json.dumps(lp, ensure_ascii=False, separators=(',', ':'))
    with open(lp_js_path, 'w', encoding='utf-8') as f:
        f.write(LP_HEADER)
        f.write(LP_CALL(lp_min) + '\n')
    print('[photo2027] live_patch.json/.js 갱신 완료 · checked_at', now_iso)
    return 0


if __name__ == '__main__':
    sys.exit(run(dry_run='--dry-run' in sys.argv))
