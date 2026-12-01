#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""국제대회 기록 유효기간 정리 — 종료일 +7일까지 유지, 종료일 +8일 00:00(KST)부터 자동 삭제.

· 기준: data/extra.json 의 V158_INTL_DATA.meta.period 끝 날짜(없으면 meta.end_date)
· 삭제 대상: players · batters · pitchers · coaches · others · games · standings · teams
  그리고 data/intl_live.json 의 경기 기록(games)
· meta 는 남기고 expired / expired_notice / expired_cleaned_at 만 적는다.
· 지금(2026-12-02)처럼 대회 기간 중이면 아무것도 건드리지 않는다.

사용:
    python3 tools/intl_expire.py                 # 실행 (지난 날짜면 정리)
    python3 tools/intl_expire.py --date 2026-12-14   # 그 날짜 기준으로 판정(검증용)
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


def clean_extra(today, stamp, dry):
    path = os.path.join(DATA, 'extra.json')
    extra = json.load(open(path, encoding='utf-8'))
    d = extra.get('V158_INTL_DATA') or {}
    meta = d.get('meta') or {}
    end = parse_end(meta)
    if end is None or today < end + datetime.timedelta(days=8) or not has_records(d):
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
    return 'extra.json: 선수·경기 기록 정리 완료'


def clean_intl_live(today, stamp, dry):
    path = os.path.join(DATA, 'intl_live.json')
    if not os.path.exists(path):
        return None
    live = json.load(open(path, encoding='utf-8'))
    meta = live.get('meta') or {}
    end = parse_end((json.load(open(os.path.join(DATA, 'extra.json'), encoding='utf-8'))
                     .get('V158_INTL_DATA') or {}).get('meta'))
    if end is None or today < end + datetime.timedelta(days=8) or not live.get('games'):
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
