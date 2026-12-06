#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""국제대회 기록 유효기간 정리 — 종료일 +7일이 되는 날(KST) 바로 자동 삭제.

· 기준: data/extra.json 의 V158_INTL_DATA.meta.end_date(없으면 meta.period 끝 날짜)
  KBO 연합팀 마지막 경기일 2026-11-29 → 12-06(종료일 +7일)에 정리한다.
· 삭제 대상: players · batters · pitchers · coaches · others · games · standings · teams
  그리고 data/intl_live.json 의 경기 기록(games)
· meta 는 남기고 expired / expired_notice / expired_cleaned_at 만 적는다.
· 지금처럼 대회 기간 중(종료일 +7일 전)이면 아무것도 건드리지 않는다.

사용:
    python3 tools/intl_expire.py                 # 실행 (지난 날짜면 정리)
    python3 tools/intl_expire.py --date 2026-12-06   # 그 날짜 기준으로 판정(검증용)
    python3 tools/intl_expire.py --dry-run       # 판정만
"""
import datetime
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
KST = datetime.timezone(datetime.timedelta(hours=9))
KEYS = ['players', 'batters', 'pitchers', 'coaches', 'others', 'games', 'standings', 'teams']
NOTICE = '국제대회 종료 후 7일이 경과하여 선수 기록이 자동 정리되었습니다.'


def parse_end(meta):
    meta = meta or {}
    s = str(meta.get('end_date') or '')
    if not (len(s) == 10 and s[4] == '-' and s[7] == '-'):
        period = str(meta.get('period') or '')
        tail = period.strip().split('~')[-1].strip()
        s = tail if (len(tail) == 10 and tail[4] == '-' and tail[7] == '-') else ''
    try:
        return datetime.date.fromisoformat(s) if s else None
    except ValueError:
        return None


def today_kst(override=None):
    if override:
        return datetime.date.fromisoformat(override)
    return datetime.datetime.now(KST).date()


def has_records(d):
    for k in KEYS:
        v = d.get(k)
        if v:
            return True
    return False


def dump_compact(path, obj):
    txt = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    open(path, 'w', encoding='utf-8').write(txt)
    return txt


def wrap_jsonp(text):
    return 'window.V211_RECEIVE&&window.V211_RECEIVE(' + text + ');'


def update_manifest(stamp, ids=('extra',)):
    """정리한 청크의 manifest sha256·bytes 를 같은 실행에서 맞춘다.

    앱은 manifest 의 sha 가 IndexedDB 저장본과 같으면 '변동 없음'으로 보고 받지 않는다.
    (ci_sync.sh 는 verify_manifest.py --fix 를 뒤이어 돌리지만, 도구 하나만 돌려도
     저장소가 어긋나지 않도록 여기서도 같은 값을 적어 둔다.)
    """
    mp = os.path.join(DATA, 'manifest.json')
    if not os.path.exists(mp):
        return False
    man = json.load(open(mp, encoding='utf-8'))
    chunks = man.get('chunks') or []
    by_id = {c.get('id'): c for c in chunks if isinstance(c, dict)}
    changed = False
    for cid in ids:
        jp = os.path.join(DATA, cid + '.json')
        ch = by_id.get(cid)
        if ch is None or not os.path.exists(jp):
            continue
        body = open(jp, 'rb').read()
        sha = hashlib.sha256(body).hexdigest()
        if ch.get('sha256') != sha or int(ch.get('bytes') or 0) != len(body):
            ch['sha256'] = sha
            ch['bytes'] = len(body)
            ch['updated_at'] = stamp
            changed = True
    if not changed:
        return False
    if chunks:
        man['total_bytes'] = sum(int(c.get('bytes') or 0) for c in chunks if isinstance(c, dict))
    with open(mp, 'w', encoding='utf-8') as f:
        json.dump(man, f, ensure_ascii=False, indent=1)
        f.write('\n')
    with open(os.path.join(DATA, 'manifest.js'), 'w', encoding='utf-8') as f:
        f.write(wrap_jsonp(json.dumps(man, ensure_ascii=False, separators=(',', ':'))))
    return True


def clean_extra(today, stamp, dry):
    path = os.path.join(DATA, 'extra.json')
    extra = json.load(open(path, encoding='utf-8'))
    d = extra.get('V158_INTL_DATA') or {}
    meta = d.get('meta') or {}
    end = parse_end(meta)
    if end is None or today < end + datetime.timedelta(days=7) or not has_records(d):
        return None
    if dry:
        return 'extra.json: %d개 키 정리 대상' % sum(1 for k in KEYS if d.get(k))
    for k in KEYS:
        d[k] = [] if isinstance(d.get(k), list) else {}
    meta['expired'] = True
    meta['expired_notice'] = NOTICE
    meta['expired_cleaned_at'] = stamp
    d['meta'] = meta
    extra['V158_INTL_DATA'] = d
    txt = dump_compact(path, extra)
    open(os.path.join(DATA, 'extra.js'), 'w', encoding='utf-8').write(
        'window.V211_RECEIVE&&window.V211_RECEIVE(' + txt + ');\n')
    update_manifest(stamp, ('extra',))
    return 'extra.json: 선수·경기 기록 정리 완료'


def clean_intl_live(today, stamp, dry):
    path = os.path.join(DATA, 'intl_live.json')
    if not os.path.exists(path):
        return None
    live = json.load(open(path, encoding='utf-8'))
    meta = live.get('meta') or {}
    end = parse_end((json.load(open(os.path.join(DATA, 'extra.json'), encoding='utf-8'))
                     .get('V158_INTL_DATA') or {}).get('meta'))
    if end is None or today < end + datetime.timedelta(days=7):
        return None
    if not live.get('games') and meta.get('expired'):
        return None
    if dry:
        return 'intl_live.json: 경기 %d건 정리 대상' % len(live.get('games') or [])
    live['games'] = []
    meta['games'] = 0
    meta['expired'] = True
    meta['expired_notice'] = NOTICE
    meta['expired_cleaned_at'] = stamp
    live['meta'] = meta
    txt = dump_compact(path, live)
    open(os.path.join(DATA, 'intl_live.js'), 'w', encoding='utf-8').write(
        'window.V212_RECEIVE&&window.V212_RECEIVE(' + txt + ');')
    # manifest 의 intl_live 항목도 같은 바이트로 맞춘다
    mp = os.path.join(DATA, 'manifest.json')
    man = json.load(open(mp, encoding='utf-8'))
    if isinstance(man.get('intl_live'), dict):
        man['intl_live'] = {
            'bytes': len(txt.encode('utf-8')),
            'sha256': hashlib.sha256(txt.encode('utf-8')).hexdigest(),
            'checked_at': stamp,
            'state': 'expired',
        }
        json.dump(man, open(mp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        open(os.path.join(DATA, 'manifest.js'), 'w', encoding='utf-8').write(
            'window.V211_MANIFEST&&window.V211_MANIFEST(' +
            json.dumps(man, ensure_ascii=False, separators=(',', ':')) + ');\n')
    return 'intl_live.json: 경기 기록 정리 완료'


def main():
    args = sys.argv[1:]
    dry = '--dry-run' in args
    override = None
    if '--date' in args:
        override = args[args.index('--date') + 1]
    today = today_kst(override)
    stamp = datetime.datetime.now(KST).isoformat(timespec='seconds')
    out = []
    for fn in (clean_extra, clean_intl_live):
        try:
            r = fn(today, stamp, dry)
        except Exception as e:      # 한쪽이 실패해도 다른 쪽은 계속
            print('[intl_expire] %s 실패: %s' % (fn.__name__, e))
            r = None
        if r:
            out.append(r)
    print('[intl_expire] 기준 %s · %s' % (today.isoformat(), ' / '.join(out) if out else '정리 대상 없음'))


if __name__ == '__main__':
    main()
