#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""퓨처스 실측 스플릿 · 공식 세이버메트릭스 자동 생성 엔진 (v22.56+)

입력(읽기 전용)
  · data/futures_games.json  — KBO 공식 퓨처스 박스스코어 756경기(정규 599 종료)
  · data/core.json           — KBO 공식 퓨처스 시즌 기록(futures_hitters 449 · futures_pitchers 445 ·
                               futures_team_stats 12팀 = 리그 합계 원천)
출력
  · data/futures_ext.json    — 아래 스키마 (전부 실측 집계 + 리그 실측 상수 동적 산출)
  · data/futures_ext.js      — JSONP 래퍼 (window.V211_RECEIVE)
  · data/manifest.json/.js   — chunks 에 futures_ext 항목 추가/갱신(다른 청크는 건드리지 않음)

원칙
  · 지어낸 값 0 — 원천에 없는 항목은 null + meta.not_disclosed ('미공시').
  · 리그 상수(wOBA raw/scale, R/PA, R/W, cFIP, 구장 PF)는 매 빌드마다 공식 팀 합계·경기 기록에서 동적 산출.
  · NaN / Infinity / 0분모는 전부 null 로 차단.
  · data/futures_games.json 이 바뀌면 tools/ci_sync.sh 가 매 동기화 주기에 이 스크립트를 재실행한다.
"""
import json
import math
import os
import re
import sys
import hashlib
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
# 빌드 산출 규칙 개정 번호 — meta.data_fingerprint 에 섞어 규칙 변경 시 앱이 반드시 새 청크를 반영하게 한다.
BUILD_RULES_REV = 'v22.67-2026-pf-season-team-weighted'
KST = datetime.timezone(datetime.timedelta(hours=9))

# KBO 공식 퓨처스 기록은 SF·SH를 분리 공시하지 않는다.
# core.json 의 woba_raw(앱 공식) 와 동일하게 wOBA 가중 분모 = 공식 PA(AB+BB+HBP+희생) 사용.
# (검증: 2026 퓨처스 이진영 woba_raw 계산=0.4658, core=0.4658)
WOBA_W = {'bb': 0.69, 'hbp': 0.72, '1b': 0.88, '2b': 1.24, '3b': 1.56, 'hr': 2.02}

# 포지션 수비 보정(FanGraphs 계열, 600PA=162G 기준). 퓨처스 수비이닝은 미공시 → PA 비례 근사 배지.
POS_ADJ_PER_600 = {
    '포수': 12.5, '유격수': 7.5, '2루수': 2.5, '3루수': 2.5, '중견수': 2.5,
    '좌익수': -7.5, '우익수': -7.5, '1루수': -12.5, '지명타자': -17.5,
}
REAL_POS = set(POS_ADJ_PER_600.keys())
REP_PA_RUNS = 0.0333      # 타자 대체수준: 600PA 당 20득점 (통상값)
REP_PIT_RUNS_PER_9 = 1.05  # 투수 대체수준: 9이닝 당 1.05득점 (통상값)

MONTH_BUCKETS = ['3-4', '05', '06', '07', '08', '09-10']
BAT_FIELDS = ['g', 'ab', 'h', 'r', 'rbi', 'hr', 'bb', 'so']
PIT_FIELDS = ['g', 'outs', 'h', 'r', 'er', 'bb4', 'so', 'hr', 'np']

NOT_DISCLOSED = {
    'hitter': [
        'sf', 'sac', 'ibb', 'dwar', 'fld_raa', 'pos_raa', 'def_inn', 'def_e', 'def_po', 'def_a',
        'def_dp', 'def_pb', 'def_fpct', 'def_cs_pct', 'risp', 'vs_lhp', 'vs_rhp', 'count_splits',
        'pitch_zone', 'abs_zone', 'pitch_arsenal', 'pitch_velocity', 'xba', 'xslg', 'statcast',
    ],
    'pitcher': [
        'tbf_official', 'np_official', 'oavg', 'oops', 'oobp', 'oslg', 'cg', 'sho', 'qs', 'bsv',
        'ibb', 'pip', 'rep9', 'fld_independent', 'risp', 'vs_lhb', 'vs_rhb', 'count_splits',
        'pitch_zone', 'abs_zone', 'pitch_arsenal', 'pitch_velocity', 'statcast',
    ],
    'both': [
        '득점권(RISP)·좌우투수·볼카운트 스플릿(1군 V151_SITUATION에만 존재)',
        'ABS존·구종·구속(VISUAL BASEBALL 1군 전용)',
        '수비이닝·자살·보살·실책(KBO 퓨처스 기록실 미공시)',
    ],
}

BADGES = {
    '계산': ['avg', 'obp', 'slg', 'ops', 'iso', 'babip', 'bb_pct', 'k_pct', 'bb_k', 'hr_pct',
             'tb', 'woba', 'woba_raw', 'wraa', 'wrc', 'wrc_plus', 'ops_plus',
             'era', 'whip', 'fip', 'k9', 'bb9', 'hr9', 'lob_pct', 'ra9'],
    '근사': ['pit_k_pct', 'pit_bb_pct', 'kbb_pct', 'pit_babip', 'tbf_est', 'era_minus', 'fip_minus',
             'ra9_war', 'fip_war', 'owar', 'bsr_est', 'pos_adj', 'gs_avg', 'gs_best',
             'pf', 'pf_eff', 'hr_pf', 'wrc_plus(PF ½)', 'ops_plus(PF ½)', 'split_obp',
             'wp_home(모형)', 'split_whip', 'split_k_pct', 'split_bb_pct'],
    '미공시': 'meta.not_disclosed 참조',
}

FORMULAS = {
    'woba_raw': 'Σ(0.69·BB + 0.72·HBP + 0.88·1B + 1.24·2B + 1.56·3B + 2.02·HR) ÷ (AB+BB+HBP)  [KBO 퓨처스는 SF·SH 분리 미공시 → core.json woba_raw 와 동일 기준]',
    'woba_scale': '(H+BB+HBP)/(AB+BB+HBP) ÷ 리그 wOBA_raw  (리그 평균 wOBA 가 같은 분모의 리그 OBP 가 되도록 스케일, core.json 과 동일)',
    'woba': 'wOBA_raw × wOBA_scale (리그 평균 = 0.3660)',
    'wraa': '(wOBA − 리그 wOBA) ÷ wOBA_scale × PA',
    'wrc': 'wRAA + (리그 R/PA) × PA',
    'wrc_plus': '100 × ((wRAA/PA + 리그 R/PA) ÷ (리그 R/PA)) ÷ ((PF+1)/2)  — 파크팩터 ½ 보정(표준식)',
    'ops_plus': '100 × (OBP/리그OBP + SLG/리그SLG − 1) ÷ ((PF+1)/2)',
    'iso': 'SLG − AVG',
    'babip_h': '(H − HR) ÷ (AB − SO − HR)  [KBO 퓨처스 공식 기록 기준(희생타 미분리)]',
    'r_per_w': 'Pythagenpat 미분: R/W = 4·(리그 팀당 득점/경기) ÷ (2·팀당 득점/경기)^0.287',
    'fip': '(13·HR + 3·(BB+HBP) − 2·SO) ÷ IP + cFIP',
    'cfip': '리그 ERA − 리그 FIP율 (매 빌드 공식 팀 합계에서 동적 산출)',
    'whip': '(H + BB) ÷ IP  [KBO 공식 표기]',
    'lob_pct': '(H + BB + HBP − R) ÷ (H + BB + HBP − 1.4·HR) × 100',
    'pit_k_pct': 'SO ÷ TBF_est × 100, TBF_est = 3·IP(아웃) + H + BB + HBP (공식 TBF 미공시 → 근사)',
    'kbb_pct': '(SO − BB) ÷ TBF_est × 100 (근사)',
    'pit_babip': '(H − HR) ÷ ((3·IP − SO) + (H − HR)) (근사)',
    'era_minus': '100 × (ERA ÷ ((PF+1)/2)) ÷ 리그 ERA',
    'fip_minus': '100 × (FIP ÷ ((PF+1)/2)) ÷ 리그 FIP(리그 ERA)',
    'ra9': 'R × 9 ÷ IP',
    'ra9_war': '[(리그 RA9 − RA9/((PF+1)/2)) × IP/9 + 1.05 × IP/9] ÷ R/W (근사)',
    'fip_war': '[(리그 FIP − FIP/((PF+1)/2)) × IP/9 + 1.05 × IP/9] ÷ R/W (근사)',
    'owar': '[wRAA + BsR(0.2·SB − 0.4·CS 근사) + 포지션보정(PA/600 비례) + 0.0333·PA] ÷ R/W (근사)',
    'gs': '50 + 아웃수 + 2×max(0, 완료이닝−4) + SO − 2×(4사구) − 2·H − 4·ER − 2·(R−ER)  (박스스코어 4사구=BB+HBP)',
    'pf': '(해당 구장 경기당 총득점) ÷ (리그 경기당 총득점)  — 2026 퓨처스 정규시즌 전 경기 실측 1년치',
    'hr_pf': '(해당 구장 경기당 홈런) ÷ (리그 경기당 홈런)',
    'wp_home': '리그 실측 반이닝 득점분포로 이닝 종료 시점 홈 승률을 계산하는 근사 모형(무승부 0.5)',
}


def fnum(x):
    try:
        if x is None:
            return None
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def div(a, b):
    a = fnum(a); b = fnum(b)
    if a is None or b is None or b == 0:
        return None
    v = a / b
    return v if math.isfinite(v) else None


def rnd(x, nd=3):
    v = fnum(x)
    if v is None:
        return None
    return round(v, nd)


def pct(x, nd=1):
    """비율(0~1) → 퍼센트 숫자(0~100)."""
    v = fnum(x)
    if v is None:
        return None
    return round(v * 100.0, nd)


def ip_to_outs(s):
    """KBO 이닝 표기('30 2/3', '1/3', '2/3', '5', '5.1') → 아웃카운트."""
    if s is None:
        return 0
    s = str(s).strip().replace('⅓', ' 1/3').replace('⅔', ' 2/3')
    if not s or s in ('-',):
        return 0
    total = 0.0
    for part in s.split():
        if '/' in part:
            a, b = part.split('/', 1)
            try:
                total += float(a) / float(b) * 3.0
            except (ValueError, ZeroDivisionError):
                pass
        elif '.' in part:
            try:
                w, f = part.split('.', 1)
                total += float(w) * 3.0 + float(f)
            except ValueError:
                pass
        else:
            try:
                total += float(part) * 3.0
            except ValueError:
                pass
    return int(round(total))


def month_bucket(iso):
    if not iso or len(str(iso)) < 8:
        return None
    m = int(str(iso)[4:6])
    if m <= 4:
        return '3-4'
    if m >= 9:
        return '09-10'
    return '%02d' % m


def day_night(time_str):
    """17시 이전 시작 = 주간, 17시 이후 = 야간 (퓨처스 경기 시작 시각 기준)."""
    m = re.match(r'^(\d{1,2}):', str(time_str or ''))
    if not m:
        return 'day'
    return 'day' if int(m.group(1)) < 17 else 'night'


def empty_bat():
    return [0] * len(BAT_FIELDS)


def empty_pit():
    return [0] * len(PIT_FIELDS)


def add_bat(arr, e):
    vals = [1, e.get('ab', 0), e.get('h', 0), e.get('r', 0), e.get('rbi', 0),
            e.get('hr', 0), e.get('bb', 0), e.get('so', 0)]
    for i, v in enumerate(vals):
        try:
            arr[i] += int(v or 0)
        except (TypeError, ValueError):
            pass


def add_pit(arr, p, outs):
    vals = [1, outs, p.get('h', 0), p.get('r', 0), p.get('er', 0), p.get('bb', 0),
            p.get('so', 0), p.get('hr', 0), p.get('np', 0)]
    for i, v in enumerate(vals):
        try:
            arr[i] += int(v or 0)
        except (TypeError, ValueError):
            pass


def add_vec(dst, src):
    for i, v in enumerate(src):
        dst[i] += v


def game_score(outs, h, r, er, bb4, so):
    """Bill James Game Score 근사(박스스코어 4사구=BB+HBP)."""
    whole = outs // 3
    return 50 + outs + 2 * max(0, whole - 4) + so - 2 * bb4 - 2 * h - 4 * er - 2 * (r - er)


def build():
    fg_obj = json.load(open(os.path.join(DATA, 'futures_games.json'), encoding='utf-8'))
    games_all = fg_obj.get('futures_games') or []
    core = json.load(open(os.path.join(DATA, 'core.json'), encoding='utf-8'))
    fh = core.get('futures_hitters') or []
    fp = core.get('futures_pitchers') or []
    fts = core.get('futures_team_stats') or {}

    # ── 1. 리그 공식 합계(팀 기록 12팀 = 공식 시즌 전 경기) ──────────────────
    team_outs = sum(ip_to_outs(v.get('ip_txt')) for v in fts.values())
    L = {}
    for k in ('pa', 'ab', 'h', '2b', '3b', 'hr', 'bb', 'hbp', 'so', 'r', 'rbi', 'sb', 'er'):
        L[k] = sum(int(v.get(k) or 0) for v in fts.values())
    L['outs'] = team_outs
    L['ip'] = team_outs / 3.0
    L['team_games'] = sum(int(v.get('g') or 0) for v in fts.values())
    L['games'] = L['team_games'] // 2

    tb_l = L['h'] + L['2b'] + 2 * L['3b'] + 3 * L['hr']
    lg_avg = div(L['h'], L['ab'])
    lg_obp = div(L['h'] + L['bb'] + L['hbp'], L['pa'])
    lg_slg = div(tb_l, L['ab'])
    lg_ops = (lg_obp + lg_slg) if (lg_obp is not None and lg_slg is not None) else None
    lg_iso = (lg_slg - lg_avg) if (lg_slg is not None and lg_avg is not None) else None
    lg_babip = div(L['h'] - L['hr'], L['ab'] - L['so'] - L['hr'])
    one_b = L['h'] - L['2b'] - L['3b'] - L['hr']
    wnum = (WOBA_W['bb'] * L['bb'] + WOBA_W['hbp'] * L['hbp'] + WOBA_W['1b'] * one_b +
            WOBA_W['2b'] * L['2b'] + WOBA_W['3b'] * L['3b'] + WOBA_W['hr'] * L['hr'])
    # wOBA 분모 = AB+BB+HBP (KBO 퓨처스는 SF·SH 분리 미공시 → 기존 앱·core.json woba_raw 와 동일 기준).
    # 리그 기준 OBP(wOBA 앵커)도 같은 분모: (H+BB+HBP)/(AB+BB+HBP).
    lg_obp_woba = div(L['h'] + L['bb'] + L['hbp'], L['ab'] + L['bb'] + L['hbp'])
    lg_woba_raw = div(wnum, L['ab'] + L['bb'] + L['hbp'])
    woba_scale = div(lg_obp_woba, lg_woba_raw)
    lg_woba = lg_obp_woba
    r_pa = div(L['r'], L['pa'])
    lg_era = div(L['er'] * 9, L['ip'])
    lg_ra9 = div(L['r'] * 9, L['ip'])
    lg_fip_rate = div(13 * L['hr'] + 3 * (L['bb'] + L['hbp']) - 2 * L['so'], L['ip'])
    cfip = (lg_era - lg_fip_rate) if (lg_era is not None and lg_fip_rate is not None) else None
    r_team_game = div(L['r'], L['team_games'])
    if r_team_game and r_team_game > 0:
        x_exp = (2.0 * r_team_game) ** 0.287
        r_per_w = 4.0 * r_team_game / x_exp if x_exp > 0 else None
    else:
        r_per_w = None
    lg_k_pct = pct(div(L['so'], L['pa']))
    lg_bb_pct = pct(div(L['bb'], L['pa']))
    lg_hr_pct = pct(div(L['hr'], L['pa']))
    lg_bb_k = div(L['bb'], L['so'])

    league = {
        'season': 2026,
        'games': L['games'], 'team_games': L['team_games'],
        'pa': L['pa'], 'ab': L['ab'], 'h': L['h'], '2b': L['2b'], '3b': L['3b'], 'hr': L['hr'],
        'bb': L['bb'], 'hbp': L['hbp'], 'so': L['so'], 'r': L['r'], 'rbi': L['rbi'], 'sb': L['sb'],
        'er': L['er'], 'outs': L['outs'], 'ip': rnd(L['ip'], 2),
        'avg': rnd(lg_avg, 4), 'obp': rnd(lg_obp, 4), 'slg': rnd(lg_slg, 4), 'ops': rnd(lg_ops, 4),
        'iso': rnd(lg_iso, 4), 'babip': rnd(lg_babip, 4),
        'woba_raw': rnd(lg_woba_raw, 4), 'woba_scale': rnd(woba_scale, 4), 'woba': rnd(lg_woba, 4),
        'woba_obp_basis': rnd(lg_obp_woba, 4),
        'woba_denominator': 'AB+BB+HBP (KBO 퓨처스 SF·SH 분리 미공시 — core.json woba_raw 와 동일)',
        'r_pa': rnd(r_pa, 4), 'r_per_w': rnd(r_per_w, 3),
        'era': rnd(lg_era, 3), 'ra9': rnd(lg_ra9, 3), 'fip': rnd(lg_era, 3), 'cfip': rnd(cfip, 4),
        'k_pct': lg_k_pct, 'bb_pct': lg_bb_pct, 'hr_pct': lg_hr_pct, 'bb_k': rnd(lg_bb_k, 3),
        'replacement': {'bat_runs_per_pa': REP_PA_RUNS, 'pit_runs_per_9': REP_PIT_RUNS_PER_9},
        'woba_weights': WOBA_W,
        'source': 'KBO 공식 퓨처스 팀 기록 2026 12팀 합계(core.json futures_team_stats)에서 동적 산출',
    }

    # ── 2. 경기 필터 / 구장 PF / 팀 홈구장 ─────────────────────────────────
    reg = [g for g in games_all if g.get('series') == '퓨처스 정규시즌' and g.get('status') == '종료']
    excluded = {}
    for g in games_all:
        s = g.get('series') or ''
        if s != '퓨처스 정규시즌':
            excluded[s] = excluded.get(s, 0) + 1
    with_lu = [g for g in reg if g.get('away_lineup') and g.get('home_lineup')]
    missing_lu = [g['id'] for g in reg if g not in with_lu and not (g.get('away_lineup') and g.get('home_lineup'))]
    total_runs_g = sum(int(g.get('as') or 0) + int(g.get('hs') or 0) for g in reg)
    lg_rpg = div(total_runs_g, len(reg))

    park_stat = {}
    for g in reg:
        p = g.get('park') or '미상'
        d = park_stat.setdefault(p, {'games': 0, 'runs': 0, 'hr': 0, 'hr_games': 0, 'home_runs': 0, 'away_runs': 0})
        d['games'] += 1
        d['runs'] += int(g.get('as') or 0) + int(g.get('hs') or 0)
        d['home_runs'] += int(g.get('hs') or 0)
        d['away_runs'] += int(g.get('as') or 0)
    # 구장별 홈런(라인업 597경기 실측)
    hr_total_games = 0
    hr_total = 0
    for g in with_lu:
        p = g.get('park') or '미상'
        h = 0
        for sd in ('away', 'home'):
            for b in (g.get(sd + '_lineup') or []) + (g.get(sd + '_subs') or []):
                h += int(b.get('hr') or 0)
        park_stat.setdefault(p, {'games': 0, 'runs': 0, 'hr': 0, 'hr_games': 0, 'home_runs': 0, 'away_runs': 0})
        park_stat[p]['hr'] += h
        park_stat[p]['hr_games'] += 1
        hr_total += h
        hr_total_games += 1
    lg_hr_pg = div(hr_total, hr_total_games)
    parks = []
    for p, d in park_stat.items():
        rpg = div(d['runs'], d['games'])
        pf = div(rpg, lg_rpg)
        hr_pg = div(d['hr'], d['hr_games']) if d['hr_games'] else None
        hr_pf = div(hr_pg, lg_hr_pg) if hr_pg is not None else None
        parks.append({
            'park': p, 'games': d['games'], 'runs': d['runs'], 'rpg': rnd(rpg, 3),
            'pf': rnd(pf, 4), 'pf_eff': rnd((pf + 1) / 2.0 if pf is not None else None, 4),
            'hr': d['hr'], 'hr_games': d['hr_games'],
            'hr_pf': rnd(hr_pf, 4),
            'home_rpg': rnd(div(d['home_runs'], d['games']), 3),
            'away_rpg': rnd(div(d['away_runs'], d['games']), 3),
            'low_sample': d['games'] < 30,
            'type': ('타자 친화' if (pf is not None and pf >= 1.03) else ('투수 친화' if (pf is not None and pf <= 0.97) else '중립')),
        })
    parks.sort(key=lambda x: (-(x['pf'] if x['pf'] is not None else -1), -x['games']))
    park_pf = {p['park']: p for p in parks}

    # 팀 홈구장(가장 많이 홈 경기를 치른 구장)
    team_home_park = {}
    home_cnt = {}
    for g in reg:
        t = g.get('home'); p = g.get('park')
        home_cnt.setdefault(t, {})
        home_cnt[t][p] = home_cnt[t].get(p, 0) + 1
    for t, cnt in home_cnt.items():
        team_home_park[t] = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    def team_pf_eff(team):
        p = team_home_park.get(team)
        d = park_pf.get(p)
        if d and d.get('pf_eff') is not None:
            return d['pf_eff'], p, bool(d.get('low_sample'))
        return 1.0, p, True

    # ── 2-b. 2026 시즌 실제 출전 팀별 비중 (v22.67) ──────────────────────────
    #   2026 구장 ½PF 는 '현재 등록팀'이 아니라 그 해 실제 출전 팀 기준.
    #   · 타자: 라인업+교체 출전 경기 1경기=1, PA 대용 = AB+BB(박스스코어 4사구) → 팀별 [경기, PA]
    #   · 투수: 등판 경기, 아웃카운트 → 팀별 [경기, 아웃]
    #   · 시즌 중 이적·상무 입대/전역 등으로 두 팀 이상에서 뛴 선수는 출전 비중 가중 평균.
    hit_tw = {}   # pid -> {team: [games, pa]}
    pit_tw = {}   # pid -> {team: [games, outs]}
    for g in reg:
        for side, team in (('away', g.get('away')), ('home', g.get('home'))):
            seen_h = set()
            for e in (g.get(side + '_lineup') or []) + (g.get(side + '_subs') or []):
                pid = str(e.get('id') or '')
                if not pid:
                    continue
                w = hit_tw.setdefault(pid, {}).setdefault(team, [0, 0])
                if pid not in seen_h:
                    w[0] += 1
                    seen_h.add(pid)
                w[1] += int(e.get('ab') or 0) + int(e.get('bb') or 0)
            for e in (g.get(side + '_pitchers') or []):
                pid = str(e.get('id') or '')
                if not pid:
                    continue
                w = pit_tw.setdefault(pid, {}).setdefault(team, [0, 0])
                w[0] += 1
                w[1] += ip_to_outs(e.get('ip'))

    def season_pf(pid, is_pit, p):
        """2026 시즌 출전 팀 기준 ½PF — (pf_eff, home_park, low_sample, basis, season_team, park_teams|None)."""
        wm = (pit_tw if is_pit else hit_tw).get(pid) or {}
        car2026 = None
        for c in (p.get('career') or []):
            if isinstance(c, dict) and int(c.get('year') or 0) == 2026:
                car2026 = c.get('team') or None
                break
        roster = p.get('team') or ''
        if not wm:
            t = car2026 or roster
            pfe, park, low = team_pf_eff(t)
            return pfe, park, low, ('career-team' if car2026 else 'roster-team'), (t or None), None
        parts = []
        for t in sorted(wm.keys()):
            gms, wgt = wm[t]
            pfe, park, low = team_pf_eff(t)
            parts.append({'team': t, 'park': park, 'pf_eff': rnd(pfe, 4), 'g': gms, 'w': wgt, 'low': bool(low)})
        if len(parts) == 1:
            a = parts[0]
            return a['pf_eff'], a['park'], a['low'], 'games', a['team'], None
        tot_w = sum(a['w'] for a in parts)
        use = 'w'
        if tot_w <= 0:
            tot_w = sum(a['g'] for a in parts)
            use = 'g'
        if tot_w <= 0:
            t = car2026 or roster
            pfe, park, low = team_pf_eff(t)
            return pfe, park, low, ('career-team' if car2026 else 'roster-team'), (t or None), None
        for a in parts:
            a['wt'] = a[use]
        parts.sort(key=lambda a: (-a['wt'], a['team']))
        pf_w = sum(a['pf_eff'] * a['wt'] for a in parts) / float(tot_w)
        low_any = any(a['low'] for a in parts)
        for a in parts:
            a['share'] = rnd(a['wt'] / float(tot_w), 3)
            del a['w']; del a['wt']; del a['low']
        main = parts[0]
        return rnd(pf_w, 4), main['park'], low_any, ('games-weighted' if use == 'w' else 'games-weighted-g'), main['team'], parts

    # ── 3. 경기별 집계 (스플릿 · 포지션 · Game Score · 이닝 흐름 · 교체 타임라인) ──
    bat_splits = {}   # pid -> {dim: {bucket: [g,ab,h,r,rbi,hr,bb,so]}}
    pit_splits = {}   # pid -> {dim: {bucket: [g,outs,h,r,er,bb4,so,hr,np]}}
    positions = {}    # pid -> {'start':{}, 'sub_in':{}, 'sub_roles':{}}
    gs_acc = {}       # pid -> {'starts':n,'sum':x,'best':x,'best_date':,'log':[[date,opp,gs]]}
    game_out = {}

    # 반이닝 득점 분포(승률 모형용, 597경기 실측)
    half_dist = {}
    for g in with_lu:
        for sd in ('away', 'home'):
            for v in (g.get(sd + '_innings') or []):
                n = fnum(v)
                if n is None or n < 0:
                    continue
                k = int(n)
                if k > 15:
                    k = 15
                half_dist[k] = half_dist.get(k, 0) + 1
    tot_half = sum(half_dist.values()) or 1
    P = [half_dist.get(k, 0) / tot_half for k in range(16)]
    p_tail = 0.0
    for k in range(16):
        if P[k] > 0:
            p_tail += P[k]
    # 15+ 는 15로 접어서 합산
    wp_cache = {}

    def home_wp_from_state(d, n):
        """이닝 시작 시점(d=홈−원정, n=남은 이닝)에서 홈 최종 승리 확률(무승부=0.5 근사)."""
        key = (d, n)
        if key in wp_cache:
            return wp_cache[key]
        if n <= 0:
            v = 1.0 if d > 0 else (0.0 if d < 0 else 0.5)
            wp_cache[key] = v
            return v
        tot = 0.0
        for a in range(16):
            if P[a] <= 0:
                continue
            for h in range(16):
                if P[h] <= 0:
                    continue
                tot += P[a] * P[h] * home_wp_from_state(d + h - a, n - 1)
        wp_cache[key] = tot
        return tot

    def add_split(store, pid, dim, bucket, vec):
        d = store.setdefault(pid, {})
        dd = d.setdefault(dim, {})
        arr = dd.get(bucket)
        if arr is None:
            arr = [0] * len(vec)
            dd[bucket] = arr
        add_vec(arr, vec)

    for g in reg:
        gid = g.get('id') or g.get('gid')
        a_team, h_team = g.get('away'), g.get('home')
        park = g.get('park') or '미상'
        mk = month_bucket(g.get('date_iso'))
        dn = day_night(g.get('time') or g.get('start'))
        entry = {
            'date': g.get('date_iso'), 'away': a_team, 'home': h_team, 'park': park,
            'time': g.get('time') or g.get('start'),
            'as': g.get('as'), 'hs': g.get('hs'),
        }
        # 이닝 배열 (없는 2경기는 null)
        ai = g.get('away_innings') or []
        hi = g.get('home_innings') or []
        if ai or hi:
            entry['inn'] = {'a': [int(x) if fnum(x) is not None else None for x in ai],
                            'h': [int(x) if fnum(x) is not None else None for x in hi]}
            N = max(len(ai), len(hi))
            # 누적 점수
            ca = 0; ch = 0
            wps = []
            lead_changes = 0; ties = 0; prev_sign = 0
            prev_wp = 0.5
            max_swing = 0.0; max_swing_inn = None
            for k in range(N):
                av = ai[k] if k < len(ai) and fnum(ai[k]) is not None else 0
                hv = hi[k] if k < len(hi) and fnum(hi[k]) is not None else 0
                ca += int(av); ch += int(hv)
                d = ch - ca
                sgn = 1 if d > 0 else (-1 if d < 0 else 0)
                if prev_sign != 0 and sgn != 0 and sgn != prev_sign:
                    lead_changes += 1
                if k > 0 and sgn == 0 and prev_sign != 0:
                    ties += 1
                prev_sign = sgn
                wp = home_wp_from_state(d, N - k - 1)
                wps.append(rnd(wp, 3))
                sw = abs(wp - prev_wp)
                if sw > max_swing:
                    max_swing = sw; max_swing_inn = k + 1
                prev_wp = wp
            entry['wp'] = wps
            entry['flow'] = {'lead_changes': lead_changes, 'ties': ties,
                             'max_swing': rnd(max_swing, 3), 'max_swing_inn': max_swing_inn,
                             'final_diff': (int(g.get('hs') or 0) - int(g.get('as') or 0))}
        else:
            entry['inn'] = None
            entry['wp'] = None

        # 교체 타임라인(박스스코어 교체 순서 그대로)
        subs = []
        for side in ('away', 'home'):
            for s in (g.get(side + '_subs') or []):
                subs.append([side, str(s.get('bat_order') or ''), s.get('role') or '', s.get('name') or '',
                             str(s.get('id') or ''), s.get('pos') or ''])
        if subs:
            entry['subs'] = subs
        # 주요 기록(etc) → dict
        etc = g.get('etc') or []
        if etc:
            kd = {}
            for row in etc:
                if isinstance(row, list) and len(row) >= 2 and row[0] and row[0] != '심판':
                    kd[str(row[0])] = str(row[1])
            if kd:
                entry['etc'] = kd
        game_out[gid] = entry

        if not (g.get('away_lineup') and g.get('home_lineup')):
            continue

        # 타자: 팀별로 라인업+교체를 선수별로 합산(같은 경기 1회 g)
        for side, team, opp in (('away', a_team, h_team), ('home', h_team, a_team)):
            per_pid = {}
            for kind in ('lineup', 'subs'):
                for e in (g.get(side + '_' + kind) or []):
                    pid = str(e.get('id') or '')
                    if not pid:
                        continue
                    rec = per_pid.get(pid)
                    if rec is None:
                        rec = {'vec': empty_bat(), 'order': None, 'pos': None, 'role': None,
                               'sub_pos': None, 'sub_role': None}
                        per_pid[pid] = rec
                    add_bat(rec['vec'], e)
                    if kind == 'lineup':
                        rec['order'] = str(e.get('bat_order') or '')
                        rec['pos'] = e.get('pos') or ''
                    else:
                        rec['role'] = e.get('role') or ''
                        ppos = e.get('pos') or ''
                        if ppos in REAL_POS:
                            rec['sub_pos'] = ppos
                        rec['sub_role'] = rec['role']
                        if not rec['order']:
                            rec['order'] = str(e.get('bat_order') or '')
            for pid, rec in per_pid.items():
                v = rec['vec']
                for dim, b in (('month', mk), ('ha', side), ('opp', opp), ('park', park),
                               ('day_night', dn), ('order', rec['order'] if rec['order'] and rec['order'] in '123456789' and rec['role'] is None else 'sub')):
                    if b is None:
                        continue
                    add_split(bat_splits, pid, dim, b, v)
                add_split(bat_splits, pid, 'all', 'total', v)
                # 포지션
                po = positions.setdefault(pid, {'start': {}, 'sub_in': {}, 'sub_roles': {}})
                if rec['pos'] in REAL_POS:
                    po['start'][rec['pos']] = po['start'].get(rec['pos'], 0) + 1
                if rec['sub_pos'] in REAL_POS:
                    po['sub_in'][rec['sub_pos']] = po['sub_in'].get(rec['sub_pos'], 0) + 1
                if rec['sub_role']:
                    po['sub_roles'][rec['sub_role']] = po['sub_roles'].get(rec['sub_role'], 0) + 1

        # 투수
        for side, team, opp in (('away', a_team, h_team), ('home', h_team, a_team)):
            for p in (g.get(side + '_pitchers') or []):
                pid = str(p.get('id') or '')
                if not pid:
                    continue
                outs = ip_to_outs(p.get('ip'))
                vec = empty_pit()
                add_pit(vec, p, outs)
                role = p.get('role') or ''
                for dim, b in (('month', mk), ('ha', side), ('opp', opp), ('park', park),
                               ('day_night', dn), ('role', role)):
                    if b is None:
                        continue
                    add_split(pit_splits, pid, dim, b, vec)
                add_split(pit_splits, pid, 'all', 'total', vec)
                if role == '선발':
                    gs = game_score(outs, int(p.get('h') or 0), int(p.get('r') or 0), int(p.get('er') or 0),
                                    int(p.get('bb') or 0), int(p.get('so') or 0))
                    acc = gs_acc.setdefault(pid, {'starts': 0, 'sum': 0, 'best': None, 'best_date': None, 'log': []})
                    acc['starts'] += 1
                    acc['sum'] += gs
                    if acc['best'] is None or gs > acc['best']:
                        acc['best'] = gs
                        acc['best_date'] = g.get('date_iso')
                    acc['log'].append([g.get('date_iso'), opp, gs])

    # ── 4. 공식 시즌 세이버메트릭스 (전원 · 필터 없음) ──────────────────────
    # 4-1. 타자
    hit_out = {}
    for p in fh:
        pid = str(p.get('pid') or p.get('id') or '')
        team = p.get('team') or ''
        # v22.67 — 2026 PF 는 현재 등록팀이 아니라 2026 시즌 실제 출전 팀(비중 가중) 기준
        pf_eff, home_park, low_pf, pf_basis, season_team, park_teams = season_pf(pid, False, p)
        g_ = int(p.get('g') or 0)
        pa = int(p.get('pa') or 0); ab = int(p.get('ab') or 0); h = int(p.get('h') or 0)
        b2 = int(p.get('2b') or 0); b3 = int(p.get('3b') or 0); hr = int(p.get('hr') or 0)
        r = int(p.get('r') or 0); rbi = int(p.get('rbi') or 0); sb = int(p.get('sb') or 0)
        cs = int(p.get('cs') or 0); bb = int(p.get('bb') or 0); hbp = int(p.get('hbp') or 0)
        so = int(p.get('so') or 0); gdp = int(p.get('gdp') or 0)
        tb = (h - b2 - b3 - hr) + 2 * b2 + 3 * b3 + 4 * hr
        # AVG·OBP·SLG·OPS·ISO·BABIP·BB%·K%·BB/K 는 KBO 공식 기록값(core) 우선(공식 SF 처리 포함).
        avg = fnum(p.get('avg')) if p.get('avg') is not None else div(h, ab)
        obp = fnum(p.get('obp')) if p.get('obp') is not None else div(h + bb + hbp, ab + bb + hbp)
        slg = fnum(p.get('slg')) if p.get('slg') is not None else div(tb, ab)
        ops = fnum(p.get('ops')) if p.get('ops') is not None else ((obp + slg) if (obp is not None and slg is not None) else None)
        iso = fnum(p.get('iso')) if p.get('iso') is not None else ((slg - avg) if (slg is not None and avg is not None) else None)
        babip = div(h - hr, ab - so - hr)
        bb_pct = fnum(p.get('bb_pct')) if p.get('bb_pct') is not None else pct(div(bb, pa))
        k_pct = fnum(p.get('k_pct')) if p.get('k_pct') is not None else pct(div(so, pa))
        bb_k = fnum(p.get('bb_k')) if p.get('bb_k') is not None else div(bb, so)
        hr_pct = pct(div(hr, pa))
        one_b = h - b2 - b3 - hr
        wnum_p = (WOBA_W['bb'] * bb + WOBA_W['hbp'] * hbp + WOBA_W['1b'] * one_b +
                  WOBA_W['2b'] * b2 + WOBA_W['3b'] * b3 + WOBA_W['hr'] * hr)
        woba_raw = div(wnum_p, ab + bb + hbp)
        woba = (woba_raw * woba_scale) if (woba_raw is not None and woba_scale is not None) else None
        wraa = ((woba - lg_woba) / woba_scale * pa) if (woba is not None and lg_woba is not None and woba_scale) else None
        wrc = (wraa + r_pa * pa) if (wraa is not None and r_pa is not None) else None
        wrc_plus = None
        if pa > 0 and r_pa and pf_eff and wraa is not None:
            wrc_plus = ((wraa / pa + r_pa) / r_pa) / pf_eff * 100.0
        ops_plus = None
        if obp is not None and slg is not None and lg_obp and lg_slg and pf_eff:
            ops_plus = ((obp / lg_obp) + (slg / lg_slg) - 1.0) * 100.0 / pf_eff
        # 포지션(경기 실측 주 포지션) → 없으면 core pos 가 실제 포지션이면 사용
        pos_cnt = (positions.get(pid) or {}).get('start') or {}
        primary_pos = sorted(pos_cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if pos_cnt else None
        if primary_pos is None and p.get('pos') in REAL_POS:
            primary_pos = p.get('pos')
        pos_adj = (POS_ADJ_PER_600.get(primary_pos, 0.0) * pa / 600.0) if primary_pos else 0.0
        bsr_est = 0.2 * sb - 0.4 * cs
        rep_runs = REP_PA_RUNS * pa
        owar = ((wraa + bsr_est + pos_adj + rep_runs) / r_per_w) if (wraa is not None and r_per_w) else None
        hit_out[pid] = {
            'name': p.get('name'), 'team': team, 'pos_type': '타자',
            'season': {
                'g': g_, 'pa': pa, 'ab': ab, 'r': r, 'h': h, '2b': b2, '3b': b3, 'hr': hr, 'rbi': rbi,
                'sb': sb, 'cs': cs, 'bb': bb, 'hbp': hbp, 'so': so, 'gdp': gdp, 'tb': tb,
                'avg': rnd(avg, 3), 'obp': rnd(obp, 3), 'slg': rnd(slg, 3), 'ops': rnd(ops, 3),
                'iso': rnd(iso, 3), 'babip': rnd(babip, 3),
                'bb_pct': bb_pct, 'k_pct': k_pct, 'bb_k': rnd(bb_k, 2), 'hr_pct': hr_pct,
                'woba_raw': rnd(woba_raw, 4), 'woba': rnd(woba, 4),
                'wraa': rnd(wraa, 2), 'wrc': rnd(wrc, 1), 'wrc_plus': rnd(wrc_plus, 1),
                'ops_plus': rnd(ops_plus, 1),
                'bsr_est': rnd(bsr_est, 2), 'pos_adj': rnd(pos_adj, 2), 'rep_runs': rnd(rep_runs, 2),
                'owar': rnd(owar, 2),
                'primary_pos': primary_pos, 'qual': bool(p.get('qual')), 'park': home_park,
                'park_pf_eff': rnd(pf_eff, 4), 'park_low_sample': low_pf,
                'season_team': season_team, 'pf_basis': pf_basis, 'park_teams': park_teams,
            },
            'splits': bat_splits.get(pid, {}),
            'positions': positions.get(pid, {'start': {}, 'sub_in': {}, 'sub_roles': {}}),
        }

    # 4-2. 투수
    pit_out = {}
    for p in fp:
        pid = str(p.get('pid') or p.get('id') or '')
        team = p.get('team') or ''
        # v22.67 — 2026 PF 는 현재 등록팀이 아니라 2026 시즌 실제 출전 팀(비중 가중) 기준
        pf_eff, home_park, low_pf, pf_basis, season_team, park_teams = season_pf(pid, True, p)
        g_ = int(p.get('g') or 0)
        outs = ip_to_outs(p.get('ip'))
        ip = outs / 3.0 if outs else 0.0
        h = int(p.get('h') or 0); hr = int(p.get('hr') or 0); bb = int(p.get('bb') or 0)
        hbp = int(p.get('hbp') or 0); so = int(p.get('so') or 0); r = int(p.get('r') or 0)
        er = int(p.get('er') or 0)
        era = div(er * 9, ip) if ip > 0 else None
        whip = div(h + bb, ip) if ip > 0 else None
        fip = None; k9 = None; bb9 = None; hr9 = None; ra9 = None
        if ip > 0 and cfip is not None:
            fip = (13 * hr + 3 * (bb + hbp) - 2 * so) / ip + cfip
            k9 = so * 9 / ip; bb9 = bb * 9 / ip; hr9 = hr * 9 / ip; ra9 = r * 9 / ip
        # KBO 공식 기록값(core)이 있으면 그것을 우선 표기(반올림 차이 0.01 방지, 계산값과 동일 검증됨)
        if p.get('era') is not None: era = fnum(p.get('era'))
        if p.get('whip') is not None: whip = fnum(p.get('whip'))
        if p.get('fip') is not None: fip = fnum(p.get('fip'))
        if p.get('k9') is not None: k9 = fnum(p.get('k9'))
        if p.get('bb9') is not None: bb9 = fnum(p.get('bb9'))
        if p.get('hr9') is not None: hr9 = fnum(p.get('hr9'))
        tbf_est = (outs + h + bb + hbp) if ip > 0 else None
        k_pct = pct(div(so, tbf_est)) if tbf_est else None
        bb_pct = pct(div(bb, tbf_est)) if tbf_est else None
        kbb_pct = pct(div(so - bb, tbf_est)) if tbf_est else None
        bip = (outs - so) + (h - hr)
        babip = div(h - hr, bip) if bip > 0 else None
        lob_den = h + bb + hbp - 1.4 * hr
        lob_pct = pct(div(h + bb + hbp - r, lob_den)) if lob_den > 0 else None
        if p.get('lob_pct') is not None: lob_pct = fnum(p.get('lob_pct'))
        era_minus = (100.0 * (era / pf_eff) / lg_era) if (era is not None and lg_era and pf_eff) else None
        fip_minus = (100.0 * (fip / pf_eff) / lg_era) if (fip is not None and lg_era and pf_eff) else None
        rep_runs = REP_PIT_RUNS_PER_9 * ip / 9.0
        ra9_war = None; fip_war = None
        if ip > 0 and r_per_w and lg_ra9 and ra9 is not None:
            ra9_war = (((lg_ra9 - ra9 / pf_eff) * ip / 9.0) + rep_runs) / r_per_w
        if ip > 0 and r_per_w and lg_era and fip is not None:
            fip_war = (((lg_era - fip / pf_eff) * ip / 9.0) + rep_runs) / r_per_w
        gs = gs_acc.get(pid)
        gs_avg = rnd(gs['sum'] / gs['starts'], 1) if gs and gs['starts'] else None
        gs_best = gs['best'] if gs else None
        pit_out[pid] = {
            'name': p.get('name'), 'team': team, 'pos_type': '투수', 'role': p.get('role') or '',
            'season': {
                'g': g_, 'w': int(p.get('w') or 0), 'l': int(p.get('l') or 0),
                'sv': int(p.get('sv') or 0), 'hld': int(p.get('hld') or 0),
                'outs': outs, 'ip': rnd(ip, 2), 'ip_txt': p.get('ip') or '',
                'h': h, 'hr': hr, 'bb': bb, 'hbp': hbp, 'so': so, 'r': r, 'er': er,
                'era': rnd(era, 2), 'whip': rnd(whip, 2), 'fip': rnd(fip, 2),
                'k9': rnd(k9, 2), 'bb9': rnd(bb9, 2), 'hr9': rnd(hr9, 2), 'ra9': rnd(ra9, 2),
                'tbf_est': tbf_est, 'k_pct': k_pct, 'bb_pct': bb_pct, 'kbb_pct': kbb_pct,
                'babip': rnd(babip, 3), 'lob_pct': lob_pct,
                'era_minus': rnd(era_minus, 1), 'fip_minus': rnd(fip_minus, 1),
                'rep_runs': rnd(rep_runs, 2),
                'ra9_war': rnd(ra9_war, 2), 'fip_war': rnd(fip_war, 2),
                'gs_starts': gs['starts'] if gs else 0,
                'gs_avg': gs_avg, 'gs_best': gs_best,
                'qual': bool(p.get('qual')), 'park': home_park,
                'park_pf_eff': rnd(pf_eff, 4), 'park_low_sample': low_pf,
                'season_team': season_team, 'pf_basis': pf_basis, 'park_teams': park_teams,
            },
            'splits': pit_splits.get(pid, {}),
            'gs': ({'starts': gs['starts'], 'avg': gs_avg, 'best': gs_best,
                    'best_date': gs.get('best_date'), 'log': gs['log']} if gs else None),
        }

    # ── 5. 스플릿에 커버되지 않는 선수(경기 미출전) 안전 처리 + 검증 통계 ──
    split_bat_games = 0
    split_pit_games = 0
    for pid, d in bat_splits.items():
        t = (d.get('all') or {}).get('total')
        if t:
            split_bat_games += 1
    for pid, d in pit_splits.items():
        t = (d.get('all') or {}).get('total')
        if t:
            split_pit_games += 1

    # 스플릿 합계 vs 공식 시즌 합계(커버리지)
    sum_ab = sum(((d.get('all') or {}).get('total') or [0, 0])[1] for d in bat_splits.values())
    sum_h = sum(((d.get('all') or {}).get('total') or [0, 0])[2] for d in bat_splits.values())
    sum_outs = sum(((d.get('all') or {}).get('total') or [0, 0])[1] for d in pit_splits.values())
    cov = {
        'games_regular_final': len(reg), 'games_with_lineup': len(with_lu),
        'games_missing_lineup': missing_lu,
        'source_ab_official': L['ab'], 'split_ab': sum_ab,
        'source_ab_coverage_pct': rnd(100.0 * sum_ab / L['ab'], 2) if L['ab'] else None,
        'source_h_official': L['h'], 'split_h': sum_h,
        'source_h_coverage_pct': rnd(100.0 * sum_h / L['h'], 2) if L['h'] else None,
        'source_outs_official': outs_team_total(fts), 'split_outs': sum_outs,
        'source_outs_coverage_pct': rnd(100.0 * sum_outs / outs_team_total(fts), 2) if outs_team_total(fts) else None,
        'note': '미라인업 2경기(2026-07-16 한화:상무, 2026-08-24 NC:상무)는 KBO 박스스코어 API 서버오류로 선수 라인업이 원천에 없어 스플릿에서만 빠진다. 시즌 공식 기록·리그 상수·구장 PF(점수 기준 599경기)에는 포함된다.',
    }

    # ── 6. 메타 ──────────────────────────────────────────────────────────────
    # 빌드 산출물은 입력이 같으면 바이트까지 같게(결정적) — 매 동기화 주기마다 1.9MB 를 재다운로드하지 않도록.
    fp_src = b''
    for fn in ('futures_games.json', 'core.json'):
        try:
            fp_src += open(os.path.join(DATA, fn), 'rb').read()
        except OSError:
            pass
    # v22.67 — 산출 규칙이 바뀌면 입력이 같아도 지문이 달라져야 앱이 새 청크를 반영한다(적용부가 같은 지문을 건너뜀).
    fp_src += b'|build_rules:' + BUILD_RULES_REV.encode('utf-8')
    data_fp = hashlib.sha256(fp_src).hexdigest()[:16]
    dates = [g.get('date_iso') for g in reg if g.get('date_iso')]
    meta = {
        'schema': 'futures_ext/1',
        'data_fingerprint': data_fp,
        'data_as_of': max(dates) if dates else None,
        'core_updated': (core.get('meta') or {}).get('updated'),
        'season': 2026,
        'league': 'FUTURES',
        'generator': 'tools/build_futures_ext.py',
        'source': [
            'KBO 공식 퓨처스 박스스코어 API 756경기 (data/futures_games.json) — 정규시즌 종료 599경기(라인업 597)',
            'KBO 공식 퓨처스 기록실 시즌 기록 449타자·445투수·12팀 (data/core.json)',
        ],
        'games_total': len(games_all), 'games_regular_final': len(reg),
        'games_with_lineup': len(with_lu),
        'excluded_series': excluded,
        'split_fields': {'bat': BAT_FIELDS, 'pit': PIT_FIELDS,
                         'bat_note': '배열 순서 [g, ab, h, r, rbi, hr, bb, so]. 퓨처스 박스스코어 라인업에는 2B·3B·HBP·SF가 없어 스플릿 SLG·wOBA는 산출하지 않는다(시즌 기록에서만 계산).',
                         'pit_note': '배열 순서 [g, outs, h, r, er, bb4, so, hr, np]. bb4 = 박스스코어 4사구(BB+HBP 합산 표기), outs = 아웃카운트.'},
        'split_buckets': {
            'month': MONTH_BUCKETS,
            'ha': ['home', 'away'],
            'opp': '상대 구단명',
            'park': '구장명',
            'day_night': ['day', 'night'],
            'day_night_rule': '경기 시작 시각 17:00 이전 = day(주간), 17:00 이후 = night(야간)',
            'order': ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'sub'],
            'order_note': '1~9 = 선발 타순, sub = 교체(대타·대주자·대수비) 합산',
            'role': ['선발', '구원'],
            'all': ['total'],
        },
        'coverage': cov,
        'badges': BADGES,
        'formulas': FORMULAS,
        'not_disclosed': NOT_DISCLOSED,
        'notes': [
            '모든 스플릿·세이버 값은 KBO 공식 박스스코어/기록실 실측에서만 산출했다. 원천에 없는 항목은 null + meta.not_disclosed(미공시)로 두었다.',
            '시즌 세이버는 표본(타석·이닝) 필터 없이 전원 산출하며 표본이 적은 선수는 UI에서 PA/IP를 함께 표시하도록 한다.',
            'wRC+·OPS+는 표준식대로 파크팩터 ½((PF+1)/2)만 보정한다. 퓨처스 PF는 2026 단년 실측(경기수 병기, 30경기 미만 low_sample)이므로 근사 배지를 단다.',
            'ERA-·FIP-·WAR류는 퓨처스 수비·상황별 기록 미공시로 공격/투구 중심 근사치이며 공식 발표 수치가 아니다.',
            '박스스코어 투수 bb는 KBO 표기 4사구(BB+HBP)라 스플릿에서는 bb4로 표기한다. 시즌 공식 기록은 BB·HBP가 분리되어 있다.',
            '구장 PF는 정규시즌 종료 599경기(as+hs 총득점 = 공식 리그 총득점 6518점과 정확히 일치) 기준, 홈런 PF는 라인업 597경기 기준이다.',
            'v22.67 — 2026 시즌 타자 wRC+·OPS+와 투수 ERA-·FIP-·RA9-WAR·FIP-WAR의 구장 ½PF는 현재 등록팀이 아니라 2026 시즌 실제 출전 팀 기준이다. 시즌 중 두 팀 이상에서 뛴 선수는 출전 비중(타자 AB+BB·투수 아웃카운트) 가중 평균(pf_basis=games-weighted, park_teams에 팀별 내역), 한 팀이면 그 팀 홈구장 PF, 경기 기록이 없을 때만 career[2026].team → 등록팀 순으로 대체한다.',
        ],
    }
    out = {'V2257_FUTURES_EXT': {
        'meta': meta,
        'league': league,
        'park_factors': parks,
        'team_home_park': team_home_park,
        'hitters': hit_out,
        'pitchers': pit_out,
        'games': game_out,
    }}
    return out


def outs_team_total(fts):
    return sum(ip_to_outs(v.get('ip_txt')) for v in fts.values())


def sanitize(obj):
    """NaN/Infinity 를 전부 null 로 치환한다."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


def verify_schema(out):
    """비정상 수치(NaN/Inf) 및 null 규칙 전수 검사."""
    bad = []

    def walk(o, path):
        if isinstance(o, float):
            if not math.isfinite(o):
                bad.append(path + ' non-finite float')
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(v, path + '.' + str(k))
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, path + '[%d]' % i)

    walk(out, '$')
    out = out.get('V2257_FUTURES_EXT', out)
    # 음수 이닝/outs 차단
    for pid, p in out['pitchers'].items():
        for dim, d in (p.get('splits') or {}).items():
            for b, v in d.items():
                if v[1] < 0:
                    bad.append('pitchers.%s.splits.%s.%s outs<0' % (pid, dim, b))
    for gid, g in out['games'].items():
        if g.get('wp'):
            for w in g['wp']:
                if w is None or w < 0 or w > 1:
                    bad.append('games.%s.wp out of range' % gid)
    return bad


def update_manifest(json_bytes, js_bytes):
    mp = os.path.join(DATA, 'manifest.json')
    man = json.load(open(mp, encoding='utf-8'))
    now = datetime.datetime.now(KST).isoformat(timespec='seconds')
    sha = hashlib.sha256(json_bytes).hexdigest()
    entry = None
    for c in man.get('chunks', []):
        if c.get('id') == 'futures_ext':
            entry = c
            break
    if entry is None:
        entry = {'id': 'futures_ext'}
        man.setdefault('chunks', []).append(entry)
    same = (entry.get('sha256') == sha and int(entry.get('bytes') or 0) == len(json_bytes)
            and int(entry.get('js_bytes') or 0) == len(js_bytes))
    entry.update({
        'path': 'data/futures_ext.json',
        'js': 'data/futures_ext.js',
        'sha256': sha,
        'bytes': len(json_bytes),
        'updated_at': entry.get('updated_at') if same and entry.get('updated_at') else now,
        'globals': ['V2257_FUTURES_EXT'],
        'about': '2026 퓨처스 실측 스플릿(월·홈/원정·상대·구장·주간/야간·타순·선발/구원·포지션)·경기별 이닝 흐름/승률 변동/교체 타임라인·리그 실측 상수·구장 PF·공식 계산법 세이버(타자/투수 전원)',
        'js_bytes': len(js_bytes),
    })
    man['total_bytes'] = sum(int(c.get('bytes') or 0) for c in man.get('chunks', []))
    with open(mp, 'w', encoding='utf-8') as f:
        json.dump(man, f, ensure_ascii=False, indent=1)
        f.write('\n')
    wrap = 'window.V211_RECEIVE&&window.V211_RECEIVE('
    man_js = wrap + json.dumps(man, ensure_ascii=False, separators=(',', ':')) + ');'
    with open(os.path.join(DATA, 'manifest.js'), 'w', encoding='utf-8') as f:
        f.write(man_js)


def main():
    out = build()
    out = sanitize(out)
    bad = verify_schema(out)
    if bad:
        for b in bad[:20]:
            print('BAD', b)
        raise SystemExit('futures_ext 검증 실패: %d건' % len(bad))

    js_obj = json.dumps(out, ensure_ascii=False, separators=(',', ':'))
    # 기존 청크와 같은 JSONP 래퍼 — 최상위 키 V2257_FUTURES_EXT.
    # 앱 applyChunk 기본 분기가 window.V2257_FUTURES_EXT 로 그대로 반영한다(패치 전 구버전에서도 안전).
    jp = os.path.join(DATA, 'futures_ext.json')
    sp = os.path.join(DATA, 'futures_ext.js')
    json_bytes = js_obj.encode('utf-8')
    js_bytes = ('window.V211_RECEIVE&&window.V211_RECEIVE(' + js_obj + ');\n').encode('utf-8')
    with open(jp, 'wb') as f:
        f.write(json_bytes)
    with open(sp, 'wb') as f:
        f.write(js_bytes)
    update_manifest(json_bytes, js_bytes)

    o = out['V2257_FUTURES_EXT']
    print('futures_ext.json %d bytes (%.2f MB) | hitters %d | pitchers %d | games %d | parks %d'
          % (len(json_bytes), len(json_bytes) / 1048576.0, len(o['hitters']), len(o['pitchers']),
             len(o['games']), len(o['park_factors'])))
    print('league: woba=%.4f raw=%.4f scale=%.4f r_pa=%.4f r_per_w=%.3f cfip=%.4f era=%.3f'
          % (o['league']['woba'], o['league']['woba_raw'], o['league']['woba_scale'],
             o['league']['r_pa'], o['league']['r_per_w'], o['league']['cfip'], o['league']['era']))
    print('top parks:', [(p['park'], p['games'], p['pf'], p['low_sample']) for p in o['park_factors'][:5]])
    return 0


if __name__ == '__main__':
    sys.exit(main())
