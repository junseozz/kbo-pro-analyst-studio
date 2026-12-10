#!/usr/bin/env python3
"""전체 KBO 서버 데이터 자동 점검·동기화 스크립트 (GitHub Actions / 주기 실행 공용).

- KBO 공식 1군/퓨처스 등록 현황(RegisterAll.aspx, Futures/Player/Register.aspx) 기준일 점검
- KBO 공식 보도자료/공지(MediaNews/Notice/List.aspx) 신규 공지 확인 → live_patch.json notices 자동 반영
- KBO 공식 선수 이동 현황(ws/Player.asmx/GetTradeList) 신규 공시 자동 확인
  · 군보류 공시는 상무 입대 근거(공시 문구·보도)가 확인될 때만 소속팀 '상무'·신분 '상무 입대(군보류)' 로 바꾼다.
    근거가 없으면 소속팀은 그대로 두고 신분만 '군보류' 로 적는다(복무 구분은 KBO 공시에 없다 — 추측 금지).
  · 자유계약·FA 계약·임의해지·웨이버·은퇴·트레이드·군보류 공시는 live_patch.json notices 최상단에
    알림판 행(date·team·type·player·detail)으로 올린다. 앱 이동 알림판은 player·date 가 있어야 그린다.
- 전체 데이터(.json/.js) 및 manifest.json / manifest.js 무결성 유지
"""
import json, urllib.request, urllib.parse, re, os, datetime, html as html_mod

from notice_util import NOTICE_MAX, add_notices as _add_notices

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = datetime.timezone(datetime.timedelta(hours=9))

TRADE_NOTICE_BUDGET = 6  # 한 번 실행에서 새로 올리는 공시 묶음 수(밀린 공시가 한꺼번에 쏟아지지 않게)
SECTIONS = ['kbo1_hitters', 'kbo1_pitchers', 'futures_hitters', 'futures_pitchers', 'edu_hitters', 'edu_pitchers']
SANGMU_KW = ('상무', '국군체육부대')
# 복무 구분이 이미 더 구체적으로 적힌 신분 — '군보류' 로 덮어쓰지 않는다
KEEP_STATUS = {'상무 입대(군보류)', '현역 입대(군보류)', '상무 입대 예정', '상무 전역(복귀)', '상무 입대'}
# 공시 종류 → 앱 알림판 유형(boardItems 가 탭을 정하는 값)
NOTICE_TYPE = {
    '군보류': '군보류',
    '군보류 자유계약선수': '군보류',
    '자유계약선수': '공시',
    'FA 자격취득': '공시',
    'FA 계약': '재계약',
    '임의해지': '임의해지',
    '임의해지 복귀': '구단',
    '웨이버': '방출',
    '은퇴': '은퇴',
    '트레이드': '트레이드',
    '트레이드(웨이버)': '트레이드',
    '개명': '구단',
}
STATUS_MAP = {'임의해지': '임의해지', '은퇴': '은퇴'}


def fetch_text(url, timeout=15):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'ignore')


# ---------------------------------------------------------------- 상무 판별 (공식·보도 근거만)
def _load_recent_news(days=21):
    out = []
    path = os.path.join(REPO, 'data/news.json')
    try:
        news = json.load(open(path, encoding='utf-8'))
    except Exception:
        return out
    limit = (datetime.datetime.now(KST).date() - datetime.timedelta(days=days)).isoformat()
    for route in ('kbo', 'yna', 'naver', 'gnews', 'intl'):
        for it in (news.get(route) or []):
            if str(it.get('date') or '')[:10] < limit:
                continue
            out.append(it)
    return out


_SANGMU_NEWS = []


def _sangmu_news(days=7):
    """상무 입대 보도를 구글 뉴스에서 직접 한 번만 받아 둔다.
    news.json 은 최신 기사 위주(60건)라 며칠 전 입대 보도가 밀려나 상무 판별 근거가 사라진다.
    한 번의 요청으로 최근 7일 '상무 입대' 기사 제목을 확보한다(실행당 1회, 결과는 캐시)."""
    global _SANGMU_NEWS
    if _SANGMU_NEWS:
        return _SANGMU_NEWS
    import xml.etree.ElementTree as ET
    import email.utils as eut
    url = ('https://news.google.com/rss/search?q=' + urllib.parse.quote('상무 입대 when:%dd' % days)
           + '&hl=ko&gl=KR&ceid=KR:ko')
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        root = ET.fromstring(urllib.request.urlopen(req, timeout=15).read())
        limit = (datetime.datetime.now(KST) - datetime.timedelta(days=days + 1)).replace(tzinfo=KST)
        for item in root.findall('./channel/item'):
            title = (item.findtext('title') or '').strip()
            try:
                dt = eut.parsedate_to_datetime((item.findtext('pubDate') or '').strip()).astimezone(KST)
            except Exception:
                continue
            if dt < limit:
                continue
            _SANGMU_NEWS.append({'title': title, 'summary': '', 'date': dt.strftime('%Y-%m-%d')})
        print('[sync_kbo_server] 상무 입대 보도', len(_SANGMU_NEWS), '건 확보')
    except Exception as e:
        print('[sync_kbo_server] 상무 입대 보도 수집 warn:', e)
    return _SANGMU_NEWS


def _news_says_sangmu(name, news_items):
    """보도 제목·요약에 선수 이름과 '상무'/'국군체육부대'가 함께 나오는 경우만 인정.
    단, 야구 문맥(KBO 구단·KBO·프로야구·야구)이 보이는 기사만 — 상무 축구단·타 종목의 동명이인을 막기 위함."""
    if not name:
        return False
    kbo_ctx = ('KBO', '프로야구', '야구', '퓨처스', '한화', 'KIA', '삼성', 'LG', '두산', 'SSG', '롯데',
               'NC', 'KT', '키움', '상무 야구', '롯데 자이언츠', '두산 베어스')
    other = ('축구', 'K리그', '미드필더', '승강', 'FC ', '골키퍼', '농구', '배구')
    for it in news_items:
        txt = f"{it.get('title') or ''} {it.get('summary') or ''}"
        if name not in txt or not any(k in txt for k in SANGMU_KW):
            continue
        if not any(k in txt for k in kbo_ctx):
            continue
        if any(k in txt for k in other):
            continue
        return True
    return False


def _rows_of(core, name, team):
    out = []
    for sec in SECTIONS:
        for p in core.get(sec) or []:
            if p.get('name') == name and p.get('team') == team:
                out.append((sec, p))
    return out


def _too_old_to_enlist(p, now):
    """군 입대 연령을 넘은 선수는 새 군보류·상무 반영 대상이 아니다.
    동명이인(예: 삼성 이승현)이 잘못 잡히는 것을 막는 안전장치 — 생년을 모르면 통과시킨다."""
    m = re.search(r'(19|20)\d{2}', str(p.get('birth') or ''))
    return bool(m) and int(m.group(0)) <= now.year - 31


def _sangmu_disp(p, sec):
    name = str(p.get('name') or '')
    # 앱 표기 관례: 1군 '윤도현 (상무 내야수) · 최지강 (상무 투수)', 퓨처스 'No.33 원성준 (야수 · 상무)'
    pos_type = '투수' if (p.get('pos_type') == '투수' or p.get('pos') == '투수') else '야수'
    league = str(p.get('league') or ('KBO1' if sec.startswith('kbo1') else 'FUTURES'))
    if league == 'KBO1':
        pos = p.get('pos') if p.get('pos') in ('투수', '포수', '내야수', '외야수') else pos_type
        return f'{name} (상무 {pos})'
    num = p.get('num')
    head = f'No.{num} ' if str(num if num is not None else '').strip() else ''
    return f'{head}{name} ({pos_type} · 상무)'


# ---------------------------------------------------------------- 메인 점검
def check_kbo_official_status():
    now = datetime.datetime.now(KST)
    now_iso = now.isoformat(timespec='seconds')
    today_str = now.strftime('%Y-%m-%d')
    info = {'kbo1_reg_date': '', 'futures_reg_date': '', 'new_notices': 0,
            'trade_new': 0, 'sangmu': [], 'military_unclear': []}

    for key, url in [
        ('kbo1_reg_date', 'https://www.koreabaseball.com/Player/RegisterAll.aspx'),
        ('futures_reg_date', 'https://www.koreabaseball.com/Futures/Player/Register.aspx'),
    ]:
        try:
            page = fetch_text(url, 12)
            m = re.search(r'(20\d{2}\.\d{2}\.\d{2})', page)
            if m:
                info[key] = m.group(1)
        except Exception as e:
            print(f'[sync_kbo_server] {key} fetch warn:', e)

    lp_path = os.path.join(REPO, 'data/live_patch.json')
    lp_js_path = os.path.join(REPO, 'data/live_patch.js')
    lp = json.load(open(lp_path, encoding='utf-8'))
    notices = lp.get('notices') or []
    existing_titles = {re.sub(r'\s+', ' ', str(n.get('title', '') or '')).strip() for n in notices}

    # ---- 1) KBO 공식 공지사항 최근 7일 → notices
    try:
        page = fetch_text('https://www.koreabaseball.com/MediaNews/Notice/List.aspx', 12)
        added = []
        for m in re.finditer(r'<tr[^>]*>(.*?)</tr>', page, re.S):
            row = m.group(1)
            a = re.search(r'<a[^>]+href="([^"]*View\.aspx[^"]*)"[^>]*>(.*?)</a>', row, re.S)
            dm = re.search(r'(20\d{2})\.(\d{2})\.(\d{2})', row)
            if not (a and dm):
                continue
            dt_str = f'{dm.group(1)}-{dm.group(2)}-{dm.group(3)}'
            try:
                dt_obj = datetime.datetime.strptime(dt_str, '%Y-%m-%d').replace(tzinfo=KST)
                if (now - dt_obj).days > 7:
                    continue
            except Exception:
                continue
            title = re.sub(r'\s+', ' ', html_mod.unescape(re.sub(r'<[^>]+>', '', a.group(2)))).strip()
            if not title or title in existing_titles:
                continue
            if any(kw in title and any(kw in et for et in existing_titles) for kw in ['구자욱', '시상식', 'FA 승인']):
                continue
            existing_titles.add(title)
            added.append({
                'date': dt_str,
                'tag': 'KBO공시',
                'title': title,
                'detail': 'KBO 공식 보도자료·공지사항 자동 확인'
            })
            if len(added) >= 3:
                break
        if added:
            lp['notices'] = (added + notices)[:NOTICE_MAX]
            notices = lp['notices']
            info['new_notices'] = len(added)
    except Exception as e:
        print('[sync_kbo_server] KBO notice warn:', e)

    # ---- 2) KBO 공식 선수 이동 현황 → 신분·소속 반영 + 공시 알림
    try:
        trade_url = 'https://www.koreabaseball.com/ws/Player.asmx/GetTradeList'
        trade_data = urllib.parse.urlencode({
            'seasonId': str(now.year), 'monthId': '0', 'bdSc': '0',
            'teamName': '', 'searchIf': '', 'pageNo': '1', 'listCount': '100'
        }).encode()
        treq = urllib.request.Request(trade_url, data=trade_data, headers={
            'User-Agent': 'Mozilla/5.0',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest',
            'Referer': 'https://www.koreabaseball.com/Player/Trade.aspx'
        })
        with urllib.request.urlopen(treq, timeout=15) as tr:
            tres = json.loads(tr.read().decode('utf-8-sig'))
        trows = tres.get('rows', [])

        groups = {}   # (날짜, 공시종류) → [{name, team, pos, note}]
        for trow in trows:
            cells = [re.sub(r'<[^>]+>', '', str(c.get('Text', ''))).strip() for c in trow.get('row', [])]
            if len(cells) < 4:
                continue
            dt_str, kind, team, player_raw = cells[0], cells[1], cells[2], cells[3]
            note = cells[4] if len(cells) > 4 else ''
            try:
                if (now - datetime.datetime.strptime(dt_str, '%Y-%m-%d').replace(tzinfo=KST)).days > 7:
                    continue
            except Exception:
                continue
            pname = re.sub(r'\([^)]*\)', '', player_raw).strip()
            pm = re.search(r'\(([^)]*)\)', player_raw)
            groups.setdefault((dt_str, kind), []).append({
                'name': pname, 'team': team, 'pos': (pm.group(1) if pm else ''), 'note': note, 'raw': player_raw})

        news_items = _load_recent_news()
        # 군보류 공시가 있을 때만 상무 입대 보도를 한 번 더 확인한다
        if any(k in ('군보류', '군보류 자유계약선수') for _, k in groups):
            news_items = news_items + _sangmu_news()
        core_path = os.path.join(REPO, 'data/core.json')
        core_js_path = os.path.join(REPO, 'data/core.js')
        core_obj, core_changed = None, False
        pending = []

        for (dt_str, kind), items in sorted(groups.items(), reverse=True):
            for it in items:
                pname, team = it['name'], it['team']
                if not pname or not team:
                    continue
                new_team, new_status, src = None, None, ''
                if kind in ('군보류', '군보류 자유계약선수'):
                    if any(k in (it['note'] + it['raw']) for k in SANGMU_KW):
                        new_team, new_status, src = '상무', '상무 입대(군보류)', '공시 문구'
                    elif _news_says_sangmu(pname, news_items):
                        new_team, new_status, src = '상무', '상무 입대(군보류)', '보도'
                    else:
                        new_status = '군보류'
                elif kind in STATUS_MAP:
                    new_status = STATUS_MAP[kind]
                if not new_status:
                    continue
                if core_obj is None:
                    core_obj = json.load(open(core_path, encoding='utf-8'))
                rows = _rows_of(core_obj, pname, team)
                if not rows:
                    continue
                pids = {str(p.get('pid') or p.get('id') or '') for _, p in rows}
                if len(pids) > 1:          # 동명이인 — 손대지 않는다
                    continue
                if kind in ('군보류', '군보류 자유계약선수') and any(_too_old_to_enlist(p, now) for _, p in rows):
                    print(f"[sync_kbo_server] 군보류 건너뜀(입대 연령 초과·동명이인): {team} {pname}")
                    continue
                for sec, p in rows:
                    if new_team:
                        if p.get('team') != new_team:
                            p['team'] = new_team
                            core_changed = True
                        if p.get('status') != new_status:
                            p['status'] = new_status
                            core_changed = True
                        disp = _sangmu_disp(p, sec)
                        if p.get('disp_name') != disp:
                            p['disp_name'] = disp
                            core_changed = True
                        it['sm'] = True
                    else:
                        if p.get('status') in KEEP_STATUS or p.get('status') == new_status:
                            continue
                        p['status'] = new_status
                        core_changed = True
                if new_team:
                    info['sangmu'].append(f'{team} {pname}')
                elif kind in ('군보류', '군보류 자유계약선수'):
                    info['military_unclear'].append(f'{team} {pname}')

            # 공시 묶음 하나 = 알림판 행 하나
            if kind not in NOTICE_TYPE:
                continue
            names = list(dict.fromkeys(i['name'] for i in items if i['name']))
            if not names:
                continue
            head = '·'.join(names[:6]) + (f' 외 {len(names) - 6}명' if len(names) > 6 else '')
            # 한 구단만 걸린 공시(1명 포함)면 team을 'KBO'가 아니라 그 구단으로 적는다.
            _teams = list(dict.fromkeys(str(i['team']).strip() for i in items if str(i['team']).strip()))
            row_team = _teams[0] if len(_teams) == 1 else 'KBO'
            # player 에는 배지(type)와 겹치는 '(공시종류)'를 붙이지 않는다. 단수면 포지션까지.
            if len(items) == 1:
                row_player = f"{names[0]} ({items[0]['pos']})" if items[0].get('pos') else names[0]
            else:
                row_player = head
            who = ', '.join(f"{i['name']}({i['team']}{(' ' + i['pos']) if i['pos'] else ''})" for i in items)
            detail = f'KBO 선수 이동 현황 {dt_str} {kind} 공시 — {who}'
            if kind in ('군보류', '군보류 자유계약선수'):
                sm = [i['name'] for i in items if i.get('sm')]
                detail += (' · 상무 입대 확인: ' + '·'.join(sm)) if sm else ' · 복무 구분은 KBO 공시에 없음'
            pending.append({
                'date': dt_str,
                'team': row_team,
                'type': NOTICE_TYPE[kind],
                'player': row_player,
                'detail': detail,
                'src': 'KBO 선수 이동 현황',
                'tag': 'KBO공시',
                'title': f'[KBO공시·{kind}] {head}',
                'sig': f'kbo-trade|{dt_str}|{kind}',
            })

        if core_changed and core_obj is not None:
            with open(core_path, 'w', encoding='utf-8') as f:
                json.dump(core_obj, f, ensure_ascii=False, separators=(',', ':'))
            core_min = json.dumps(core_obj, ensure_ascii=False, separators=(',', ':'))
            with open(core_js_path, 'w', encoding='utf-8') as f:
                f.write('/* KBO Pro Analyst Studio — core data */\n')
                f.write(f'window.V210_RECEIVE && window.V210_RECEIVE({core_min});\n')
            print('[sync_kbo_server] core.json 신분·소속 반영:', len(info['sangmu']), '명 상무 /',
                  len(info['military_unclear']), '명 군보류')

        n = _add_notices(lp, pending, TRADE_NOTICE_BUDGET)
        info['trade_new'] = n
        info['new_notices'] += n
    except Exception as e:
        print('[sync_kbo_server] GetTradeList warn:', e)

    # ---- 3) 등록 기준일 변동 → notices
    lp['checked_at'] = now_iso
    lp['updated_at'] = now_iso
    if info['kbo1_reg_date'] or info['futures_reg_date']:
        lp.setdefault('ai_facts', {})
        if isinstance(lp['ai_facts'], dict):
            prev_fact = str(lp['ai_facts'].get('official_check') or '')
            new_fact = (
                f"KBO 1군 등록 기준 {info['kbo1_reg_date'] or '-'} · "
                f"퓨처스 등록 기준 {info['futures_reg_date'] or '-'} · 최종 점검 {today_str}"
            )
            for label, dt_val in [('1군 등록 현황', info['kbo1_reg_date']), ('퓨처스 등록 현황', info['futures_reg_date'])]:
                if dt_val and prev_fact and dt_val not in prev_fact:
                    nt = f'KBO 공식 {label} 갱신 ({dt_val})'
                    if nt not in existing_titles:
                        lp['notices'] = ([{
                            'date': today_str,
                            'tag': '등록변동',
                            'title': nt,
                            'detail': 'KBO 공식 등록 페이지 기준일 변경 감지'
                        }] + (lp.get('notices') or []))[:NOTICE_MAX]
                        existing_titles.add(nt)
                        info['new_notices'] += 1
            lp['ai_facts']['official_check'] = new_fact

    with open(lp_path, 'w', encoding='utf-8') as f:
        json.dump(lp, f, ensure_ascii=False, indent=1)
        f.write('\n')
    lp_min = json.dumps(lp, ensure_ascii=False, separators=(',', ':'))
    with open(lp_js_path, 'w', encoding='utf-8') as f:
        f.write('/* KBO Pro Analyst Studio — v21.0 live patch (JSONP 대체 로더용 래퍼) */\n')
        f.write(f'window.V210_RECEIVE && window.V210_RECEIVE({lp_min});\n')

    print('[sync_kbo_server]', info)
    return info


if __name__ == '__main__':
    check_kbo_official_status()
