#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KBO 실시간 라이브 중계 relay CORS 프록시 — 표준 라이브러리 전용 (한국 IP PC/라즈베리파이/VM 용).

앱(KBO_PRO_ANALYST_STUDIO_v22.56.html)은 data/live_patch.json 의 relay_proxy_url 이 채워져 있으면
    {relay_proxy_url}/relay/{gameId}?inning={N}
을 최우선으로 호출한다. 이 스크립트는 그 요청을 네이버 스포츠 api-gw 로 전달하고
Access-Control-Allow-Origin: * 를 붙여 file://(Origin: null) 에서도 읽히게 한다.

실행 (한국 IP 환경):
    python3 tools/live_relay_proxy.py --port 8787
    # 폰과 같은 Wi-Fi 에서 쓰려면 PC 의 LAN IP:  http://192.168.x.x:8787
    # 외부 https 주소가 필요하면 Cloudflare Tunnel 등으로 이 포트를 감싼다.

오프라인/검증용 (모의 업스트림 — 실제 미러 데이터를 그대로 반환):
    python3 tools/live_relay_proxy.py --port 8787 --upstream-file data/relay/20260405HHOB02026.json
    python3 tools/live_relay_proxy.py --port 8787 --upstream-base http://127.0.0.1:8899/games/

엔드포인트:
    GET /health
    GET /relay/{gameId}?inning={N}
        gameId: ^[A-Za-z0-9]{15,24}$   (정규시즌·시범경기·포스트시즌 4444/3333/5555/7777/9999 접두·2027 시즌 공통)
        inning: 1..15 정수
        업스트림: https://api-gw.sports.naver.com/schedule/games/{gameId}/relay?inning={N}
        응답: 네이버 JSON 원문 그대로 (result.textRelayData 포함) · Cache-Control: no-store

보안: 허용된 경로·형식만 업스트림으로 전달한다(임의 URL 프록시 아님).
"""
import argparse
import datetime
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KST = datetime.timezone(datetime.timedelta(hours=9))
DEFAULT_UPSTREAM = 'https://api-gw.sports.naver.com/schedule/games/'
GAME_ID_RE = re.compile(r'^[A-Za-z0-9]{15,24}$')
INNING_RE = re.compile(r'^(?:[1-9]|1[0-5])$')
MAX_BODY = 16 * 1024 * 1024
UPSTREAM_HEADERS = {
    'Origin': 'https://m.sports.naver.com',
    'Referer': 'https://m.sports.naver.com/kbaseball/game/index',
    'Accept': 'application/json',
    'User-Agent': ('Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/131.0.0.0 Mobile Safari/537.36'),
}
CORS_HEADERS = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Allow-Private-Network': 'true',
    'Access-Control-Max-Age': '86400',
    'Cache-Control': 'no-store',
}

STATE = {
    'upstream_base': DEFAULT_UPSTREAM,
    'upstream_file': '',
    'mock': None,
    'timeout': 12,
}


def log(msg):
    ts = datetime.datetime.now(KST).strftime('%H:%M:%S')
    print('[relay-proxy %s] %s' % (ts, msg), flush=True)


def upstream_base():
    b = str(STATE['upstream_base'] or DEFAULT_UPSTREAM)
    if not b.endswith('/'):
        b += '/'
    return b


def load_mock(path):
    """--upstream-file: data/relay/{gameId}.json (실측 미러) → {result:{textRelayData}} 로 응답."""
    with open(path, encoding='utf-8') as f:
        j = json.load(f)
    inns = j.get('innings') if isinstance(j, dict) else None
    if not isinstance(inns, dict):
        raise ValueError('upstream-file 형식 오류: innings 없음')
    return {'gameId': str(j.get('gameId') or ''), 'innings': inns, 'path': path}


def fetch_upstream(game_id, inning):
    url = upstream_base() + urllib.parse.quote(game_id, safe='') + '/relay?inning=' + str(inning)
    req = urllib.request.Request(url, headers=UPSTREAM_HEADERS, method='GET')
    with urllib.request.urlopen(req, timeout=STATE['timeout']) as r:
        raw = r.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError('upstream_body_too_large')
        return r.status, raw


def handle_mock(game_id, inning):
    mock = STATE['mock'] or {}
    if mock.get('gameId') and mock['gameId'] != game_id:
        return 404, {'ok': False, 'error': 'mock_game_not_found', 'gameId': game_id,
                     'mockGameId': mock['gameId']}
    trd = (mock.get('innings') or {}).get(str(inning))
    if trd is None:
        return 404, {'ok': False, 'error': 'mock_inning_not_found', 'gameId': game_id, 'inning': inning}
    return 200, {'result': {'textRelayData': trd}}


class Handler(BaseHTTPRequestHandler):
    server_version = 'KBORelayProxy/1.0'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        log('%s %s' % (self.address_string(), fmt % args))

    def _send(self, status, body_bytes, content_type='application/json; charset=utf-8', extra=None):
        self.send_response(status)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body_bytes)))
        self.end_headers()
        if body_bytes and self.command != 'HEAD':
            try:
                self.wfile.write(body_bytes)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, status, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self._send(status, body, extra=extra)

    def do_OPTIONS(self):
        self._send(204, b'')

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip('/') or '/'

        if path in ('/', '/health'):
            return self._json(200, {
                'ok': True,
                'service': 'kbo-live-relay-proxy',
                'version': '1.0',
                'mode': 'upstream-file' if STATE['mock'] else 'upstream',
                'upstream': upstream_base(),
                'routes': ['/relay/{gameId}?inning=N', '/health'],
                'gameIdRule': '^[A-Za-z0-9]{15,24}$',
                'inningRule': '1..15',
                'time': datetime.datetime.now(KST).isoformat(timespec='seconds'),
            })

        m = re.match(r'^/relay/([^/]+)$', path)
        if not m:
            return self._json(404, {'ok': False, 'error': 'not_found',
                                    'hint': 'GET /relay/{gameId}?inning=N or /health'})

        game_id = urllib.parse.unquote(m.group(1))
        if not GAME_ID_RE.match(game_id):
            return self._json(400, {'ok': False, 'error': 'invalid_game_id',
                                    'rule': '^[A-Za-z0-9]{15,24}$'})

        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        inning = (qs.get('inning') or ['1'])[0]
        if inning == '':
            inning = '1'
        if not INNING_RE.match(str(inning)):
            return self._json(400, {'ok': False, 'error': 'invalid_inning', 'rule': '1..15'})

        if STATE['mock']:
            try:
                status, obj = handle_mock(game_id, str(inning))
            except Exception as e:
                log('mock 오류 %s inning=%s: %s: %s' % (game_id, inning, type(e).__name__, e))
                return self._json(502, {'ok': False, 'error': 'mock_failed', 'detail': str(e)[:200]})
            return self._json(status, obj)

        try:
            up_status, raw = fetch_upstream(game_id, str(inning))
        except urllib.error.HTTPError as e:
            log('upstream HTTP %s %s inning=%s' % (e.code, game_id, inning))
            return self._json(502, {'ok': False, 'error': 'upstream_http_error',
                                    'upstream_status': int(e.code), 'gameId': game_id, 'inning': int(inning)})
        except Exception as e:
            aborted = isinstance(e, TimeoutError) or 'timed out' in str(e).lower()
            log('upstream 실패 %s inning=%s: %s: %s' % (game_id, inning, type(e).__name__, e))
            return self._json(504 if aborted else 502, {
                'ok': False, 'error': 'upstream_timeout' if aborted else 'upstream_fetch_failed',
                'detail': ('%s: %s' % (type(e).__name__, e))[:200],
            })

        try:
            parsed_json = json.loads(raw.decode('utf-8'))
        except Exception:
            return self._json(502, {'ok': False, 'error': 'upstream_not_json',
                                    'upstream_status': int(up_status)})
        trd = ((parsed_json or {}).get('result') or {}).get('textRelayData') if isinstance(parsed_json, dict) else None
        if not trd:
            return self._json(502, {'ok': False, 'error': 'upstream_no_relay_data',
                                    'upstream_status': int(up_status), 'gameId': game_id, 'inning': int(inning)})

        # 네이버 원문 그대로 반환 (변형·가공 없음)
        return self._send(200, raw, extra={'X-KBO-Relay-Proxy': 'passthrough'})


def main(argv=None):
    ap = argparse.ArgumentParser(description='KBO 실시간 라이브 중계 relay CORS 프록시 (한국 IP 용)')
    ap.add_argument('--host', default='0.0.0.0', help='바인드 주소 (기본 0.0.0.0)')
    ap.add_argument('--port', type=int, default=8787, help='포트 (기본 8787)')
    ap.add_argument('--upstream-base', default=DEFAULT_UPSTREAM,
                    help='업스트림 기본 URL (기본 네이버 api-gw)')
    ap.add_argument('--upstream-file', default='',
                    help='검증용: data/relay/{gameId}.json 파일을 업스트림 대신 사용')
    ap.add_argument('--timeout', type=float, default=12.0, help='업스트림 타임아웃 초 (기본 12)')
    args = ap.parse_args(argv)

    STATE['upstream_base'] = args.upstream_base
    STATE['timeout'] = args.timeout
    if args.upstream_file:
        try:
            STATE['mock'] = load_mock(args.upstream_file)
            STATE['upstream_file'] = args.upstream_file
            log('검증 모드(mock) — gameId=%s innings=%s (%s)' % (
                STATE['mock']['gameId'], ','.join(sorted(STATE['mock']['innings'].keys(),
                                                         key=lambda x: int(x) if str(x).isdigit() else 99)),
                args.upstream_file))
        except Exception as e:
            log('업스트림 파일 로드 실패: %s: %s' % (type(e).__name__, e))
            return 2

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    log('listening http://%s:%d  (mode=%s, upstream=%s)' % (
        args.host, args.port, 'upstream-file' if STATE['mock'] else 'upstream', upstream_base()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log('stop')
    finally:
        srv.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
