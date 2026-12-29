/**
 * KBO 실시간 라이브 문자중계 relay CORS 프록시 — Cloudflare Worker (무료 티어)
 * ============================================================================
 * 앱(KBO_PRO_ANALYST_STUDIO_v22.56.html)은 data/live_patch.json 의 relay_proxy_url 이
 * 채워져 있으면   {relay_proxy_url}/relay/{gameId}?inning={N}
 * 을 최우선으로 호출한다. 이 Worker 는 그 요청을 네이버 스포츠 api-gw 로 전달하고
 * Access-Control-Allow-Origin: * 를 붙여 파일(file://, Origin: null) 에서도 읽히게 한다.
 *
 *   GET /health
 *   GET /relay/{gameId}?inning={N}
 *     → https://api-gw.sports.naver.com/schedule/games/{gameId}/relay?inning={N}
 *       (네이버가 준 JSON 을 변형 없이 그대로 반환)
 *
 * 허용 gameId (오픈 프록시 악용 방지 — 이 경로만 업스트림으로 전달한다):
 *   ^[A-Za-z0-9]{15,24}$
 *   · 정규시즌            20260405HHOB02026
 *   · 시범경기            20260312KTLT02026
 *   · 포스트시즌 2026     WC 4444… · 준PO 3333… · PO 5555… · KS 7777… (접두 코드 포함 18자)
 *   · 2027 시즌 이후      같은 형식(연도 4자리 + 날짜/팀/경기번호) 이면 그대로 허용
 *   · inning 은 1..15 정수만 허용
 *
 * 배포: relay-proxy/README.md 참고 (wrangler deploy 또는 대시보드에 이 파일 붙여넣기).
 */

const UPSTREAM = 'https://api-gw.sports.naver.com/schedule/games/';
const GAME_ID_RE = /^[A-Za-z0-9]{15,24}$/;
const INNING_RE = /^(?:[1-9]|1[0-5])$/;
const UPSTREAM_UA =
  'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36';
const UPSTREAM_TIMEOUT_MS = 10000;

const CORS_HEADERS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
  'Access-Control-Allow-Private-Network': 'true',
  'Access-Control-Max-Age': '86400',
};

function jsonResponse(obj, status, extraHeaders) {
  const headers = {
    ...CORS_HEADERS,
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    ...(extraHeaders || {}),
  };
  return new Response(JSON.stringify(obj), { status, headers });
}

async function fetchUpstream(target) {
  const ctl = new AbortController();
  const tm = setTimeout(() => ctl.abort(), UPSTREAM_TIMEOUT_MS);
  try {
    return await fetch(target, {
      method: 'GET',
      redirect: 'follow',
      signal: ctl.signal,
      headers: {
        Origin: 'https://m.sports.naver.com',
        Referer: 'https://m.sports.naver.com/kbaseball/game/index',
        Accept: 'application/json',
        'User-Agent': UPSTREAM_UA,
      },
    });
  } finally {
    clearTimeout(tm);
  }
}

async function handleRelay(gameId, inning) {
  const target = UPSTREAM + gameId + '/relay?inning=' + inning;
  let up;
  try {
    up = await fetchUpstream(target);
  } catch (e) {
    const aborted = e && (e.name === 'AbortError' || /abort|timeout/i.test(String(e)));
    return jsonResponse(
      { ok: false, error: aborted ? 'upstream_timeout' : 'upstream_fetch_failed', detail: String((e && e.message) || e).slice(0, 200) },
      504
    );
  }
  let body = '';
  try {
    body = await up.text();
  } catch (e) {
    return jsonResponse({ ok: false, error: 'upstream_read_failed' }, 502);
  }
  let parsed = null;
  try {
    parsed = JSON.parse(body);
  } catch (e) {
    return jsonResponse({ ok: false, error: 'upstream_not_json', upstream_status: up.status }, 502);
  }
  const trd = parsed && parsed.result && parsed.result.textRelayData;
  if (!trd) {
    return jsonResponse(
      { ok: false, error: 'upstream_no_relay_data', upstream_status: up.status, gameId, inning },
      502
    );
  }
  // 네이버 원문 그대로 반환 (변형·가공 없음)
  return new Response(body, {
    status: 200,
    headers: {
      ...CORS_HEADERS,
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

export default {
  async fetch(request) {
    const method = String(request.method || 'GET').toUpperCase();
    if (method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: { ...CORS_HEADERS } });
    }
    if (method !== 'GET') {
      return jsonResponse({ ok: false, error: 'method_not_allowed' }, 405, { Allow: 'GET, OPTIONS' });
    }

    let url;
    try {
      url = new URL(request.url);
    } catch (e) {
      return jsonResponse({ ok: false, error: 'bad_request' }, 400);
    }
    const path = url.pathname.replace(/\/+$/, '') || '/';

    if (path === '/' || path === '/health') {
      return jsonResponse(
        {
          ok: true,
          service: 'kbo-relay-proxy',
          version: '1.0',
          upstream: UPSTREAM,
          routes: ['/relay/{gameId}?inning=N', '/health'],
          gameIdRule: '^[A-Za-z0-9]{15,24}$',
          inningRule: '1..15',
          time: new Date().toISOString(),
        },
        200
      );
    }

    const m = path.match(/^\/relay\/([^/]+)$/);
    if (!m) {
      return jsonResponse({ ok: false, error: 'not_found', hint: 'GET /relay/{gameId}?inning=N or /health' }, 404);
    }

    let gameId = '';
    try {
      gameId = decodeURIComponent(m[1]);
    } catch (e) {
      gameId = m[1];
    }
    if (!GAME_ID_RE.test(gameId)) {
      return jsonResponse({ ok: false, error: 'invalid_game_id', rule: '^[A-Za-z0-9]{15,24}$' }, 400);
    }

    const innRaw = url.searchParams.get('inning');
    const inning = innRaw === null || innRaw === '' ? '1' : String(innRaw);
    if (!INNING_RE.test(inning)) {
      return jsonResponse({ ok: false, error: 'invalid_inning', rule: '1..15' }, 400);
    }

    return handleRelay(gameId, inning);
  },
};
