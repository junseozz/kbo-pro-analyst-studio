#!/usr/bin/env python3
import json, urllib.request, urllib.parse, xml.etree.ElementTree as ET, email.utils, datetime, hashlib, re, os, time, html as html_mod

from notice_util import add_notices as _add_notices, player_tokens as _player_tokens

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ex_path = os.path.join(repo, 'data/extra.json')
ex_js_path = os.path.join(repo, 'data/extra.js')
mf_path = os.path.join(repo, 'data/manifest.json')
lp_path = os.path.join(repo, 'data/live_patch.json')
lp_js_path = os.path.join(repo, 'data/live_patch.js')

ex = json.load(open(ex_path, encoding='utf-8'))
ns = ex['V164_NEWS_SNAPSHOT']

kst = datetime.timezone(datetime.timedelta(hours=9))
now = datetime.datetime.now(kst)
now_iso = now.isoformat(timespec='seconds')

def merge_items(new_list, old_list, limit=60):
    merged, seen = [], set()
    for item in sorted((new_list or []) + (old_list or []), key=lambda x: x.get('ts', 0), reverse=True):
        t = re.sub(r'\s+', ' ', item.get('title', '')).strip()
        if not t or t in seen:
            continue
        seen.add(t)
        merged.append(item)
    return merged[:limit]

# ---------------------------------------------------------------- HTTP (브라우저 헤더)
# v22.7 — 뉴스 원천(네이버·구글뉴스)이 맨 UA 만 달린 요청을 403 으로 막는 경우가 있어
# 실제 브라우저와 같은 헤더를 붙이고, 일시 실패는 한 번 더 시도한다.
UA_MOBILE = ('Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 '
             '(KHTML, like Gecko) Chrome/122.0.0.0 Mobile Safari/537.36')
UA_DESK = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
           '(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36')


def http_get(url, ua=UA_DESK, referer=None, accept='text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8', tries=2, timeout=15):
    hdr = {
        'User-Agent': ua,
        'Accept': accept,
        'Accept-Language': 'ko-KR,ko;q=0.9,en-US;q=0.8',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
        'Upgrade-Insecure-Requests': '1',
    }
    if referer:
        hdr['Referer'] = referer
    err = None
    for _ in range(max(1, tries)):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
                return r.read()
        except Exception as e:
            err = e
            time.sleep(0.8)
    raise err


def fetch_gnews(q):
    url = 'https://news.google.com/rss/search?q=' + urllib.parse.quote(q) + '&hl=ko&gl=KR&ceid=KR:ko'
    xml_data = http_get(url, UA_DESK, accept='application/rss+xml,application/xml;q=0.9,*/*;q=0.8')
    root = ET.fromstring(xml_data)
    out = []
    for item in root.findall('./channel/item')[:40]:
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        pub = (item.findtext('pubDate') or '').strip()
        src_el = item.find('source')
        src = (src_el.text or '').strip() if src_el is not None and src_el.text else ''
        if not src and ' - ' in title:
            parts = title.rsplit(' - ', 1)
            title, src = parts[0].strip(), parts[1].strip()
        elif src and title.endswith(' - ' + src):
            title = title[:-len(' - ' + src)].strip()
        try:
            dt = email.utils.parsedate_to_datetime(pub).astimezone(kst)
        except Exception:
            continue
        if (now - dt).days > 7:
            continue
        out.append({
            'title': title,
            'link': link,
            'route': 'gnews',
            'src': src or '구글뉴스',
            'date': dt.strftime('%Y-%m-%d'),
            'time': dt.strftime('%H:%M'),
            'ts': int(dt.strftime('%Y%m%d%H%M')),
            'summary': '',
            'q': re.sub(r'\s*when:\S+', '', q)
        })
    return out

def fetch_yna():
    url = 'https://www.yna.co.kr/rss/sports.xml'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=15) as r:
        xml_data = r.read()
    root = ET.fromstring(xml_data)
    kw = ('야구', 'KBO', '프로야구', '두산', 'LG', '삼성', 'KIA', 'SSG', '한화', '롯데', 'NC', 'KT', '키움', '상무', '퓨처스', '윈터리그', '메이저리그', 'MLB', '포스팅', '골든글러브', 'FA ')
    exclude_kw = ('축구', 'FIFA', 'K리그', '농구', 'KBL', '배구', 'V리그', '골프', 'LPGA', 'KPGA', '테니스', '바둑')
    out = []
    for item in root.findall('./channel/item'):
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        pub = (item.findtext('pubDate') or '').strip()
        desc = (item.findtext('description') or '').strip()
        text = title + ' ' + desc
        if any(ek in text for ek in exclude_kw):
            continue
        if not (any(k in text for k in kw) or re.search(r'(?<![A-Z])FA(?![A-Z])', text)):
            continue
        try:
            dt = email.utils.parsedate_to_datetime(pub).astimezone(kst)
        except Exception:
            continue
        if (now - dt).days > 14:
            continue
        out.append({
            'title': title,
            'link': link,
            'route': 'yna',
            'src': '연합뉴스',
            'date': dt.strftime('%Y-%m-%d'),
            'time': dt.strftime('%H:%M'),
            'ts': int(dt.strftime('%Y%m%d%H%M')),
            'summary': ''
        })
    return out

def fetch_kbo():
    url = 'https://www.koreabaseball.com/MediaNews/Notice/List.aspx'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=15) as r:
        page = r.read().decode('utf-8', 'ignore')
    out = []
    for m in re.finditer(r'<tr[^>]*>(.*?)</tr>', page, re.S):
        row = m.group(1)
        a = re.search(r'<a[^>]+href="([^"]*View\.aspx[^"]*)"[^>]*>(.*?)</a>', row, re.S)
        dm = re.search(r'(20\d{2})\.(\d{2})\.(\d{2})', row)
        if not (a and dm):
            continue
        href = html_mod.unescape(a.group(1)).strip()
        if href.startswith('/'):
            href = 'https://www.koreabaseball.com' + href
        title = re.sub(r'\s+', ' ', html_mod.unescape(re.sub(r'<[^>]+>', '', a.group(2)))).strip()
        if not title:
            continue
        dt_str = f'{dm.group(1)}-{dm.group(2)}-{dm.group(3)}'
        out.append({
            'title': title,
            'link': href,
            'route': 'kbo',
            'src': 'KBO 보도자료',
            'date': dt_str,
            'time': '',
            'ts': int(f'{dm.group(1)}{dm.group(2)}{dm.group(3)}0000'),
            'summary': ''
        })
    return out

# ---------------------------------------------------------------- 네이버 뉴스
# v22.7 — ① 모바일 검색이 403 이면 데스크톱 검색으로 우회한다.
#          ② '몇 분 전' 표기를 앞 항목 링크 이후~이 기사 링크 사이에서 읽어, 시각을 못 읽은 기사가
#             '지금'으로 올라가지 않게 한다(예전에는 못 읽으면 지금으로 채워 최신처럼 보였다).
#          ③ 그래도 모르면 기사 페이지의 입력 시각(2026.12.01. 오전 10:04)을 확인하고,
#             끝내 확인되지 않으면 시각을 지어내지 않고 넣지 않는다.
NA_QUERIES = ['KBO 프로야구', '프로야구 FA 외국인']
NA_ART_TIME_MAX = 45
_art_cache, _art_calls = {}, [0]
ART_HREF = r'https?://m\.sports\.naver\.com/[a-z]+/article/[^"\s]+'


def _ts(dt):
    return {'date': dt.strftime('%Y-%m-%d'), 'time': dt.strftime('%H:%M'), 'ts': int(dt.strftime('%Y%m%d%H%M'))}


def _plain(s):
    return re.sub(r'\s+', ' ', html_mod.unescape(re.sub(r'<[^>]+>', ' ', s))).strip()


def _rel_dt(text):
    last = None
    for m in re.finditer(r'(\d+)\s*(분|시간|일)\s*전|(어제|그제)', text):
        last = m
    if not last:
        return None
    if last.group(3):
        return now - datetime.timedelta(days=1 if last.group(3) == '어제' else 2)
    unit = {'분': 'minutes', '시간': 'hours', '일': 'days'}[last.group(2)]
    return now - datetime.timedelta(**{unit: int(last.group(1))})


def _abs_dt(text):
    ms = list(re.finditer(r'(20\d{2})\.(\d{1,2})\.(\d{1,2})\.', text))
    if not ms:
        return None
    m = ms[-1]
    hh, mm = 9, 0
    t = re.search(r'(오전|오후)\s*(\d{1,2}):(\d{2})', text[m.end():m.end() + 24])
    if t:
        hh, mm = int(t.group(2)), int(t.group(3))
        if t.group(1) == '오후' and hh < 12:
            hh += 12
        if t.group(1) == '오전' and hh == 12:
            hh = 0
    try:
        return datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), hh, mm, tzinfo=kst)
    except ValueError:
        return None


def _article_dt(href):
    if href in _art_cache:
        return _art_cache[href]
    dt = None
    if _art_calls[0] < NA_ART_TIME_MAX:
        _art_calls[0] += 1
        try:
            page = http_get(href, UA_MOBILE, referer='https://m.search.naver.com/', tries=1, timeout=10).decode('utf-8', 'ignore')
            m = re.search(r'<em[^>]*class="[^"]*\bdate\b[^"]*"[^>]*>([^<]{4,40})<', page)
            if m:
                dt = _abs_dt(_plain(m.group(1)))
            if not dt:
                m = re.search(r'"datePublished"\s*:\s*"([^"]{10,40})"', page)
                if m:
                    try:
                        dt = datetime.datetime.fromisoformat(m.group(1).replace('Z', '+00:00')).astimezone(kst)
                    except Exception:
                        dt = None
        except Exception as e:
            print('naver article time err:', href, e)
    _art_cache[href] = dt
    return dt


def _naver_list_mobile():
    out, seen = [], set()
    for q in NA_QUERIES:
        url = 'https://m.search.naver.com/search.naver?where=m_news&query=' + urllib.parse.quote(q) + '&sort=1'
        page = http_get(url, UA_MOBILE, referer='https://m.search.naver.com/').decode('utf-8', 'ignore')
        prev = 0
        for m in re.finditer(r'<a[^>]+href="(' + ART_HREF + r')"[^>]*>(.*?)</a>', page, re.S):
            href = html_mod.unescape(m.group(1)).split('?')[0]
            if href in seen:
                prev = m.start()
                continue
            title = _plain(m.group(2)).replace('새 창 열림', '').strip()
            if len(title) < 10 or '네이버뉴스' in title:
                prev = m.start()
                continue
            seen.add(href)
            ctx = _plain(page[max(prev, m.start() - 6000):m.start()])
            prev = m.start()
            dt = _rel_dt(ctx) or _abs_dt(ctx) or _article_dt(href)
            if not dt:
                print('naver skip (시각 미확인):', title[:30])
                continue
            it = {'title': title, 'link': href, 'route': 'naver', 'src': '네이버 스포츠', 'summary': ''}
            it.update(_ts(dt))
            out.append(it)
    return out


def _naver_list_desktop():
    out, seen = [], set()
    for q in NA_QUERIES:
        url = 'https://search.naver.com/search.naver?where=news&query=' + urllib.parse.quote(q) + '&sort=1'
        page = http_get(url, UA_DESK, referer='https://search.naver.com/').decode('utf-8', 'ignore')
        for block in page.split('data-sds-comp="Profile"')[1:]:
            block = block[:14000]
            art = re.search(r'href="(' + ART_HREF + r')"', block)
            title, href = '', ''
            for a in re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S):
                t = _plain(a.group(2)).replace('새 창 열림', '').strip()
                if len(t) < 10 or '네이버뉴스' in t or 'Keep' in t:
                    continue
                title, href = t, html_mod.unescape(a.group(1))
                break
            if not title or not art:
                continue
            href = html_mod.unescape(art.group(1)).split('?')[0]
            if href in seen:
                continue
            seen.add(href)
            press = ''
            for pa in re.finditer(r'href="https://media\.naver\.com/press/\d+"[^>]*>(.*?)</a>', block, re.S):
                nm = _plain(pa.group(1)).replace('새 창 열림', '').strip()
                if len(nm) > len(press):
                    press = nm
            text = _plain(block)
            dt = _rel_dt(text) or _abs_dt(text) or _article_dt(href)
            if not dt:
                print('naver skip (시각 미확인):', title[:30])
                continue
            it = {'title': title, 'link': href, 'route': 'naver', 'src': press or '네이버 스포츠', 'summary': ''}
            it.update(_ts(dt))
            out.append(it)
    return out


def fetch_naver():
    out = []
    for fn in (_naver_list_mobile, _naver_list_desktop):
        try:
            out = fn()
        except Exception as e:
            print('naver', fn.__name__, 'err:', e)
            out = []
        if out:
            print('naver route:', fn.__name__, len(out), '건')
            return out
        print('naver', fn.__name__, '결과 0 → 다음 경로')
    return out


def refine_naver_times(items):
    """목록 파싱이 시각을 못 읽어 '수집 시각'으로 채워졌던 기사 묶음(같은 분에 3건 이상)은
       기사 페이지의 입력 시각으로 다시 맞춘다. 확인되는 기사만 바로잡고 나머지는 그대로 둔다."""
    groups = {}
    for it in items:
        groups.setdefault((it.get('date'), it.get('time')), []).append(it)
    fixed = 0
    for key, grp in groups.items():
        if len(grp) < 3:
            continue
        for it in grp:
            if _art_calls[0] >= NA_ART_TIME_MAX:
                return fixed
            dt = _article_dt(it.get('link', ''))
            if not dt:
                continue
            it.update(_ts(dt))
            fixed += 1
    if fixed:
        items.sort(key=lambda x: x.get('ts', 0), reverse=True)
    return fixed

new_kbo_gnews, new_awb, new_yna, new_kbo_off, new_naver = [], [], [], [], []

# ---------------------------------------------------------------- 자동속보 (확정성 높은 이동 기사 → 알림판)
# 원칙: 추측 기사(관심·유력·검토·전망·후보)는 버리고, 구단·선수·이동 사실이 제목에 드러난 기사만 넣는다.
#       계약 금액·세부 조건은 옮기지 않고 보도 제목과 출처만 적는다.
KBO_TEAMS = ('한화', 'KIA', '삼성', 'LG', '두산', 'SSG', '롯데', 'NC', 'KT', '키움', '상무', '고양', '울산')
MOVE_RULES = [
    (('트레이드',), '트레이드'),
    (('이적', '새 둥지', '유니폼을 갈아입', '보상선수'), '이적'),
    (('방출', '웨이버', '임의해지', '퇴단', '결별', '계약 해지', '계약해지'), '방출'),
    (('은퇴',), '은퇴'),
    (('군보류', '상무 입대'), '군보류'),
    (('재계약', '재영입', '다년계약', '잔류', 'FA 계약', '계약 체결', '계약했다', '계약'), '재계약'),
    (('영입', '입단'), '영입'),
]
SPECULATIVE = ('관심', '유력', '검토', '전망', '후보', '가능성', '물망', '노린', '타진', '논의', '협상',
               '의혹', '만약', '어떻게', '분석', '예상', '쟁탈', '경쟁', '논란', '비난', '아쉬', '고민',
               '주목', '누릴까', '할까', '될까', '?', '설(說)', '미정', '은퇴식', '다면', '손해', '좋아할', '텐데', '이득', '실익', '뽑는다면', '만일',
               '할 듯', '될 듯', '갈 듯', '계약할', '잔류할', '이적할', '영입할', '방출될', '은퇴할',
               '초읽기', '임박', '수순', '예고', '유력시', '이적료', 'D-DAY', '운명의 날', '선택은',
               # 이동 자체가 아니라 반응·회고·인터뷰·출국 기사
               '후폭풍', '심경', '소감', '인터뷰', '고백', '비행', '출국', '떠난 ', '“', '"', '‘', '”')
OFF_SPORT = ('배구', '축구', '농구', '골프', '배드민턴', '핸드볼', '스노보드', '야구단 운영')
OVERSEAS = re.compile(r'(NPB|MLB|메이저리그|마이너|트리플A|더블A|에인절스|다저스|양키스|파드리스|필리스|애스트로스|브레이브스|소프트뱅크|지바 롯데|요미우리|한신|오릭스|세이부|웨이취안|푸에르토리코|윈터리그)')
STRONG_MARK = re.compile(r'(억|만\s?달러|만달러|발표|공식|확정|합의|체결|총액|연봉)')


def _roster_teams():
    """core.json 선수 이름 → 소속팀 (1군 우선). 알림판 team 표기에 쓴다."""
    out = {}
    try:
        core = json.load(open(os.path.join(repo, 'data/core.json'), encoding='utf-8'))
    except Exception:
        return out
    for sec in ('futures_hitters', 'futures_pitchers', 'kbo1_pitchers', 'kbo1_hitters'):
        for p in core.get(sec) or []:
            n = str(p.get('name') or '').strip()
            if len(n) < 2:
                continue
            out[n] = str(p.get('team') or '')
    return out


def _find_player(title, roster):
    hits = [n for n in roster if n in title]
    if not hits:   # '시라카와 게이쇼' 처럼 성만 적힌 기사
        for n in roster:
            parts = n.split()
            if len(parts) >= 2 and len(parts[0]) >= 2 and parts[0] in title:
                hits.append(n)
    hits.sort(key=len, reverse=True)
    return hits[0] if hits else ''


def _pick_team(title, player_team):
    named = [t for t in KBO_TEAMS if t in title]
    if player_team and player_team in named:
        return player_team
    if len(named) == 1:
        return named[0]
    return player_team or (named[0] if named else 'KBO')


# v22.21 — 자동속보 중복 재등록 방지: 이미 알림판에 올라 있는 선수는 14일 동안 다시 올리지 않는다.
# (전상현·홍창기·구자욱·김태군·노시환처럼 다른 기사로 같은 사람이 날짜만 바꿔 계속 올라오던 문제)
def _covered_notices(notices, days=30):
    """알림판 기존 항목(최근 days 일)의 선수 이름 토큰과 player·title 원문."""
    toks, texts = set(), []
    for n in notices or []:
        if not isinstance(n, dict):
            continue
        d = str(n.get('date') or '')[:10]
        try:
            dt = datetime.datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=kst)
        except Exception:
            continue
        if (now - dt).days > days:
            continue
        toks |= _player_tokens(n.get('player'))
        texts.append(re.sub(r'[\[\]()（）<>·,/]', ' ', str(n.get('player') or ''))
                     + ' ' + re.sub(r'[\[\]()（）<>·,/]', ' ', str(n.get('title') or '')))
    return toks, ' '.join(texts)


def build_speed_notices(items, roster, budget=4, days=3, recent_notices=None):
    out, seen = [], set()
    covered, covered_text = _covered_notices(recent_notices)
    for it in sorted(items, key=lambda x: x.get('ts', 0), reverse=True):
        title = re.sub(r'\s+', ' ', str(it.get('title') or '')).strip()
        if len(title) < 8:
            continue
        try:
            dt = datetime.datetime.strptime(str(it.get('date') or ''), '%Y-%m-%d').replace(tzinfo=kst)
        except Exception:
            continue
        if (now - dt).days > days:
            continue
        if any(k in title for k in SPECULATIVE):
            continue
        if any(k in title for k in OFF_SPORT) and not re.search(r'(KBO|프로야구|야구)', title):
            continue
        if not any(t in title for t in KBO_TEAMS) and not re.search(r'(KBO|프로야구|야구)', title):
            continue
        ttype = ''
        for kws, t in MOVE_RULES:
            if any(k in title for k in kws):
                ttype = t
                break
        if not ttype:
            continue
        if re.search(r'(마이너|트리플A|더블A|윈터리그|푸에르토리코)', title) or (OVERSEAS.search(title) and '출신' in title):
            continue            # 해외 마이너/출신 선수 해외 계약은 KBO 자동속보 제외
        if OVERSEAS.search(title) and ttype in ('영입', '이적', '재계약', 'FA'):
            ttype = '이적'      # 해외 구단 입단·이적은 국내 영입과 구분
        # 연합뉴스·KBO 공식이 아니면 확정 표지(금액·기간·발표·공식)까지 있어야 올린다
        if it.get('route') not in ('yna', 'kbo') and not STRONG_MARK.search(title):
            continue
        # 제목에 선수가 여럿 나열되면 한 건의 이동 보도가 아니라 비교·회고 기사다(오탐 방지).
        # 트레이드 기사만 두 선수를 함께 적는 것이 정상이라 예외로 둔다.
        _hits = [n for n in roster if n in title]
        if len(_hits) >= 2 and not re.search(r'(트레이드|↔|맞트레이드)', title):
            continue
        pname = _find_player(title, roster)
        if not pname or pname in seen:
            continue
        if pname in covered or pname in covered_text:   # 이미 알림판에 있는 선수 — 중복 자동속보 금지
            continue
        seen.add(pname)
        team = _pick_team(title, roster.get(pname, ''))
        src = str(it.get('src') or '언론')
        stamp = ' '.join(x for x in (src, str(it.get('date') or ''), str(it.get('time') or '')) if x)
        out.append({
            'date': it.get('date'),
            'team': team,
            'type': ttype,
            'player': pname,
            'detail': f'{title} · {stamp} 자동 감지(보도 제목 기준)',
            'src': src,
            'tag': '자동속보',
            'title': '[자동속보] ' + title,
            'url': str(it.get('link') or ''),
            'sig': f'kbo-news|{pname}|{it.get("date")}',
        })
        if len(out) >= budget:
            break
    return out


def gnews_many(queries, label):
    """질의 하나가 실패해도 나머지는 산다. 최근 1~3시간 질의를 함께 돌려 방금 뜬 기사를 빠짐없이 받는다."""
    got = []
    for q in queries:
        try:
            got += fetch_gnews(q)
        except Exception as e:
            print(f'{label} err ({q}):', e)
    return got


# v22.7 — 최신 3시간 질의를 함께 돌려 방금 뜬 기사가 하루짜리 목록에 묻히지 않게 한다.
# v22.20 — 선수 이동(공시·계약·이적) 소식이 FA 질의에 묻히지 않도록 이동 전용 질의를 더한다.
#           '상무 입대'·'군보류'는 소속팀(상무) 판별 근거로도 쓴다.
new_kbo_gnews = gnews_many(['KBO when:3h', '프로야구 when:3h', 'FA 야구 when:3h',
                            'KBO when:1d', '프로야구 when:1d', 'KBO FA 트레이드 when:1d',
                            '프로야구 영입 when:1d', '상무 입대 when:3d'], 'gnews')
new_awb = gnews_many(['아시아 윈터 베이스볼 when:1d', 'KBO 연합팀 when:1d'], 'intl')
try:
    new_yna = fetch_yna()
except Exception as e:
    print('yna err:', e)
try:
    new_kbo_off = fetch_kbo()
except Exception as e:
    print('kbo err:', e)
try:
    new_naver = fetch_naver()
except Exception as e:
    print('naver err:', e)

ns['gnews'] = merge_items(new_kbo_gnews, ns.get('gnews'), 60)
ns['intl'] = merge_items(new_awb, ns.get('intl'), 60)
ns['yna'] = merge_items(new_yna, ns.get('yna'), 40)
ns['kbo'] = merge_items(new_kbo_off, ns.get('kbo'), 40)
ns['naver'] = merge_items(new_naver, ns.get('naver'), 60)
naver_fixed = refine_naver_times(ns['naver'])
if naver_fixed:
    print('naver 시각 보정:', naver_fixed, '건')

ns['built'] = now.strftime('%Y-%m-%d %H:%M:%S')
ex['V164_NEWS_SNAPSHOT'] = ns

ex_bytes = json.dumps(ex, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
with open(ex_path, 'wb') as f:
    f.write(ex_bytes)

ex_js_bytes = b'window.V211_RECEIVE&&window.V211_RECEIVE(' + ex_bytes + b');\n'
with open(ex_js_path, 'wb') as f:
    f.write(ex_js_bytes)

news_obj = {
    'built': ns['built'],
    'yna': ns.get('yna') or [],
    'naver': ns.get('naver') or [],
    'kbo': ns.get('kbo') or [],
    'gnews': ns.get('gnews') or [],
    'intl': ns.get('intl') or [],
}
news_bytes = json.dumps(news_obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
with open(os.path.join(repo, 'data/news.json'), 'wb') as f:
    f.write(news_bytes)
with open(os.path.join(repo, 'data/news.js'), 'wb') as f:
    f.write(b'/* KBO Pro Analyst Studio - news snapshot (v22.0) */\n')
    f.write(b'window.V220_NEWS&&window.V220_NEWS(' + news_bytes + b');\n')

sha = hashlib.sha256(ex_bytes).hexdigest()
mf = json.load(open(mf_path, encoding='utf-8'))
mf['updated_at'] = now_iso
mf['checked_at'] = now_iso
for ch in mf.get('chunks', []):
    if ch.get('id') == 'extra' or ch.get('name') == 'extra':
        ch['bytes'] = len(ex_bytes)
        ch['sha256'] = sha
        ch['updated_at'] = now_iso
        ch['js_bytes'] = len(ex_js_bytes)
mf['total_bytes'] = sum(int(c.get('bytes') or 0) for c in mf.get('chunks', []))
with open(mf_path, 'w', encoding='utf-8') as f:
    json.dump(mf, f, ensure_ascii=False, indent=1)
    f.write('\n')
with open(os.path.join(repo, 'data/manifest.js'), 'w', encoding='utf-8') as f:
    f.write('window.V211_RECEIVE&&window.V211_RECEIVE('
            + json.dumps(mf, ensure_ascii=False, separators=(',', ':')) + ');')

lp = json.load(open(lp_path, encoding='utf-8'))
# 확정성 높은 이동 보도 → live_patch.notices(앱 이동 알림판). 한도가 소진돼 AI가 못 돌아도 여기서 올라간다.
try:
    _pool = []
    for _k in ('yna', 'kbo', 'naver', 'gnews'):
        _pool += ns.get(_k) or []
    _speed = build_speed_notices(_pool, _roster_teams(), recent_notices=lp.get('notices'))
    if _speed:
        print('자동속보 notices:', _add_notices(lp, _speed), [(x['date'], x['player'], x['type']) for x in _speed])
except Exception as e:
    print('자동속보 warn:', e)
lp['checked_at'] = now_iso
lp['updated_at'] = now_iso
with open(lp_path, 'w', encoding='utf-8') as f:
    json.dump(lp, f, ensure_ascii=False, indent=1)
    f.write('\n')
lp_min = json.dumps(lp, ensure_ascii=False, separators=(',', ':'))
with open(lp_js_path, 'w', encoding='utf-8') as f:
    f.write('/* KBO Pro Analyst Studio — v21.0 live patch (JSONP 대체 로더용 래퍼) */\n')
    f.write(f'window.V210_RECEIVE && window.V210_RECEIVE({lp_min});\n')

try:
    import sync_kbo_server
    sync_kbo_server.check_kbo_official_status()
except Exception as e:
    print('sync_kbo_server warn:', e)

print('Updated V164_NEWS_SNAPSHOT.built:', ns['built'])
print('counts:', {k: len(ns.get(k) or []) for k in ['yna', 'naver', 'kbo', 'gnews', 'intl']})
print('yna top2:', [(x['date'], x['time'], x['title'][:30]) for x in ns['yna'][:2]])
print('naver top2:', [(x['date'], x['time'], x['title'][:30]) for x in ns['naver'][:2]])
print('kbo top2:', [(x['date'], x['title'][:30]) for x in ns['kbo'][:2]])
print('gnews top2:', [(x['date'], x['time'], x['title'][:30]) for x in ns['gnews'][:2]])
print('news.json bytes:', len(news_bytes))
print('extra sha256:', sha, 'bytes:', len(ex_bytes))
