# -*- coding: utf-8 -*-
"""live_patch.json `notices`(앱 이동 알림판) 공통 도구.

앱(V163/V152 boardItems · noticePatch)은 notice 에 `date` 와 `player` 가 있어야 행을 그린다.
그래서 자동 생성 알림은 반드시 이 두 필드를 채우고, 유형(type)은 boardItems 가 탭을 정하는
값(영입·입단·이적·트레이드·방출·은퇴·재계약·공시·군보류·구단) 중 하나로 적는다.

중복 판정(앞에서부터):
 ① 같은 (날짜, 선수명)
 ② 같은 sig — 같은 공시 묶음을 다시 올리지 않게
 ③ 같은 날짜에 같은 선수가 이미 올라 있음(이름이 한쪽이 다른 쪽을 포함해도 같은 사람으로 본다)
 ④ 군보류 묶음은 앞뒤 2일 안에 이름이 2개 이상 겹치면 이미 올라온 것으로 본다
    — '공시'와 '입소 보도'가 이틀에 걸쳐 두 줄로 겹치는 것을 막는다
"""
import re
import datetime

NOTICE_MAX = 40

# 선수 이름이 아닌 유형 낱말 — 중복 판정에서 뺀다
_STOP = {'FA', '공시', '계약', '군보류', '자유계약선수', '재계약', '이적', '트레이드', '영입', '입단',
         '방출', '은퇴', '웨이버', '임의해지', '구단', '엔트리', '외', '명', '자동속보', 'KBO'}


def nm(s):
    """'시라카와 게이쇼 (아시아쿼터 투수 · KIA 재계약)' → '시라카와 게이쇼'"""
    return re.sub(r'\s*\(.*\)\s*$', '', str(s or '')).strip()


def _norm_text(s):
    return re.sub(r'[\[\]()（）<>·,·/]', ' ', str(s or ''))


def player_tokens(s):
    out = set()
    for t in re.split(r'[·,\s/]+', nm(s)):
        t = t.strip('[]()（）<>,.')
        if len(t) >= 2 and t not in _STOP:
            out.add(t)
    return out


def names_in(n):
    return player_tokens(n.get('player'))


def add_notices(lp, new_list, budget=None, max_items=NOTICE_MAX):
    notices = [n for n in (lp.get('notices') or []) if isinstance(n, dict)]
    keys = {(str(n.get('date') or ''), nm(n.get('player'))) for n in notices}
    sigs = {n.get('sig') for n in notices if n.get('sig')}
    added = []
    for it in new_list:
        if budget is not None and len(added) >= budget:
            break
        date = str(it.get('date') or '')[:10]
        if not date or not str(it.get('player') or '').strip():
            continue
        k = (date, nm(it.get('player')))
        if it.get('sig') and it['sig'] in sigs:
            continue
        if k[1] and k in keys:
            continue
        toks = player_tokens(it.get('player'))
        span = 2 if it.get('type') == '군보류' else 0
        dup = False
        if toks:
            for n in notices:
                try:
                    gap = abs((datetime.date.fromisoformat(str(n.get('date'))[:10])
                               - datetime.date.fromisoformat(date)).days)
                except Exception:
                    continue
                if gap > span:
                    continue
                old_names = names_in(n)
                old_all = _norm_text(str(n.get('player') or '')) + ' ' + _norm_text(str(n.get('title') or ''))
                hit = sum(1 for t in toks if t in old_all or any(t in o or o in t for o in old_names))
                if gap == 0 and hit >= 1:
                    dup = True
                    break
                if span and hit >= 2:
                    dup = True
                    break
        if dup:
            continue
        if it.get('sig'):
            sigs.add(it['sig'])
        if k[1]:
            keys.add(k)
        added.append(it)
    if added:
        lp['notices'] = (added + notices)[:max_items]
    return len(added)
