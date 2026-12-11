"""Authenticated repo diligence service for the independent NAS application."""
import argparse
import base64
import binascii
import re
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
from pathlib import Path
import signal
import threading
import time
from urllib.parse import quote, urlsplit

from .repo_nas_auth import SessionAuth, AuthError
from .repo_registry import RepoStore, RepoVersionError
from .repo_intake import validate_upload, recognize

MAX_BODY = 24 * 1024 * 1024
WEB_ROOT = Path(__file__).resolve().parent.parent / 'web' / 'repo-nas'
LOG = logging.getLogger('icbc_repo')
COOKIE = 'icbc_repo_session'


class RepoApp:
    def __init__(self, root, auth_file, template_path, public_url='http://127.0.0.1:18768/repo', clock=time.time):
        url = urlsplit(public_url)
        if url.scheme not in ('https', 'http') or not url.netloc or url.username or url.password or url.query or url.fragment or url.path.rstrip('/') != '/repo':
            raise ValueError('公开地址必须为http(s)://主机/repo')
        if url.scheme == 'http' and url.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('非本机部署必须使用HTTPS')
        self.origin, self.base = f'{url.scheme}://{url.netloc}', '/repo'
        self.secure = url.scheme == 'https'
        self.auth = SessionAuth(Path(root) / 'auth', auth_file, clock=clock)
        self.store = RepoStore(root, template_path)

    @staticmethod
    def response(status, value, mime='application/json; charset=utf-8', extra=None):
        body = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        headers = {'Content-Type': mime, 'Content-Length': str(len(body)), 'Cache-Control': 'no-store',
                   'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
                   'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}
        headers.update(extra or {})
        return status, headers, body

    def _cookie(self, token, expire=False):
        value = f'{COOKIE}={token}; Path=/repo/; Max-Age={0 if expire else 86400}; HttpOnly; SameSite=Strict'
        return value + ('; Secure' if self.secure else '')

    @staticmethod
    def _token(headers):
        raw = headers.get('cookie', '')
        if len(raw) > 8192:
            return ''
        cookies = SimpleCookie()
        try:
            cookies.load(raw)
            return cookies[COOKIE].value if COOKIE in cookies else ''
        except CookieError:
            return ''

    def handle(self, method, target, headers, body, peer='local'):
        try:
            return self._handle(method, target, {k.lower(): v for k, v in headers.items()}, body, peer)
        except AuthError as exc:
            return self.response(exc.status, {'error': str(exc), 'code': 'AUTH_REQUIRED' if exc.status == 401 else 'LOGIN_LIMIT'})
        except RepoVersionError as exc:
            result = {'error':str(exc),'code':exc.code}
            if exc.items is not None:
                result['items'] = exc.items
            return self.response(409, result)
        except KeyError:
            return self.response(404, {'error': '资源不存在'})
        except (ValueError, TypeError, UnicodeError):
            return self.response(400, {'error': '请求格式无效'})
        except Exception as exc:
            LOG.error('request_failed stage=http code=REQUEST_FAILED type=%s', type(exc).__name__)
            return self.response(500, {'error': '服务处理失败，请稍后重试'})

    def _handle(self, method, target, headers, body, peer):
        if not isinstance(body, bytes) or len(body) > MAX_BODY:
            return self.response(413, {'error': '请求超过24MB'})
        parsed = urlsplit(target)
        if parsed.netloc or parsed.scheme or '%' in parsed.path or '//' in parsed.path:
            raise KeyError(target)
        if parsed.path == self.base and method == 'GET':
            return self.response(308, b'', extra={'Location': self.base+'/'})
        if not parsed.path.startswith(self.base+'/'):
            raise KeyError(target)
        route = parsed.path[len(self.base):]
        if method not in ('GET', 'POST'):
            return self.response(405, {'error': '不支持该方法'}, extra={'Allow': 'GET, POST'})
        public = {'/login': ('login.html', 'text/html; charset=utf-8'),
                  '/login.js': ('login.js', 'text/javascript; charset=utf-8'),
                  '/style.css': ('style.css', 'text/css; charset=utf-8')}
        if method == 'GET' and route in public:
            name, mime = public[route]
            return self.response(200, (WEB_ROOT/name).read_bytes(), mime)
        token = self._token(headers)
        session = self.auth.session(token)
        if method == 'GET' and route == '/api/session':
            return self.response(200, session or {'authenticated': False})
        if method == 'POST':
            if headers.get('origin') != self.origin:
                return self.response(403, {'error': '请求来源不匹配', 'code': 'ORIGIN_REJECTED'})
            if headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
                return self.response(415, {'error': '请求必须使用JSON'})
        if method == 'POST' and route == '/api/login':
            if len(body) > 4096:
                return self.response(413, {'error': '登录请求过大'})
            value = json.loads(body or b'{}')
            if not isinstance(value, dict):
                raise ValueError('login')
            new_token, value = self.auth.login(value.get('username'), value.get('password'), peer)
            if token:
                self.auth.logout(token)
            return self.response(200, value, extra={'Set-Cookie': self._cookie(new_token)})
        if not session:
            if method == 'GET' and route == '/':
                return self.response(303, b'', extra={'Location': self.base+'/login'})
            return self.response(401, {'error': '请登录，登录有效期24小时', 'code': 'AUTH_REQUIRED'})
        payload = {}
        if method == 'POST':
            csrf = headers.get('x-csrf-token', '')
            if not isinstance(csrf, str) or not hmac.compare_digest(csrf, session['csrf_token']):
                return self.response(403, {'error': '会话校验失败，请刷新页面', 'code': 'CSRF_REJECTED'})
            payload = json.loads(body or b'{}')
            if not isinstance(payload, dict):
                raise ValueError('payload')
        if method == 'POST' and route == '/api/logout':
            self.auth.logout(token)
            return self.response(200, {'authenticated': False}, extra={'Set-Cookie': self._cookie('', True)})
        if method == 'GET' and route in ('/', '/app.js'):
            name, mime = ('index.html', 'text/html') if route == '/' else ('app.js', 'text/javascript')
            return self.response(200, (WEB_ROOT / name).read_bytes(), mime + '; charset=utf-8')
        try:
            return self._business(method, route, payload, session['username'])
        except RepoVersionError:
            raise
        except ValueError as exc:
            return self.response(400, {'error': str(exc)[:260] or '输入无效'})

    def _business(self, method, route, payload, actor):
        if route == '/api/reviews/preview' and method == 'POST':
            return self.response(200, self.store.preview_reviews(payload))
        if route == '/api/reviews/commit' and method == 'POST':
            return self.response(200, self.store.commit_reviews(payload,actor))
        if route == '/api/results' and method == 'GET':
            return self.response(200, self.store.list())
        if route == '/api/documents' and method == 'POST':
            encoded = payload.get('file_base64')
            if not isinstance(encoded, str) or len(encoded) > 4*((16*1024*1024+2)//3):
                raise ValueError('请选择16 MiB以内的文件')
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise ValueError('上传文件内容无效') from None
            filename = payload.get('filename')
            if not isinstance(filename, str) or not filename or len(filename)>250:
                raise ValueError('请选择有效文件')
            validate_upload(data, filename)
            return self.response(201, self.store.ingest(data, filename))
        if route == '/api/ledger.xls' and method == 'GET':
            return self.attachment(self.store.export_ledger(), '入库交易对手清单.xls', 'application/vnd.ms-excel')
        add = re.fullmatch(r'/api/documents/([a-f0-9]{32})/products', route)
        if add and method == 'POST':
            return self.response(201,self.store.add_product(add[1],payload.get('values'),payload.get('institution','')))
        doc_route = re.fullmatch(r'/api/documents/([a-f0-9]{32})(?:/(download|pages/([1-9][0-9]{0,2})[.]png|products/([a-f0-9]{32})/review))?', route)
        if not doc_route:
            raise KeyError(route)
        ident, action, page, product = doc_route.groups()
        if product and method == 'POST':
            return self.response(200, self.store.review(ident, product, payload))
        if method == 'GET' and action is None:
            return self.response(200, self.store.get(ident))
        if method == 'GET' and action == 'download':
            doc = self.store.get(ident)
            return self.attachment(Path(self.store.path(ident)).read_bytes(), doc['filename'], 'application/octet-stream')
        if method == 'GET' and page:
            doc = self.store.get(ident)
            if int(page) > doc['pages']:
                raise KeyError(page)
            path = Path(self.store.preview_dir(ident)) / ('page-' + page + '.png')
            if not path.is_file():
                raise KeyError(page)
            return self.response(200, path.read_bytes(), 'image/png')
        return self.response(405, {'error':'不支持该方法'})

    def attachment(self, data, filename, mime):
        disposition = "attachment; filename=repo-file; filename*=UTF-8''" + quote(filename, safe='')
        return self.response(200, data, mime, {'Content-Disposition':disposition})


class RepoWorker:
    def __init__(self, app):
        self.app = app
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name='repo-recognition', daemon=True)

    def run_once(self):
        item = self.app.store.claim()
        if item is None:
            return False
        ident = item['id']
        try:
            result = recognize(Path(item['path']), Path(self.app.store.preview_dir(ident)))
            self.app.store.complete(ident, result)
        except Exception as exc:
            LOG.error('repo_recognition_failed id=%s type=%s', ident, type(exc).__name__)
            self.app.store.fail(ident, '文件处理失败，请检查原件或重新提交。')
        return True

    def run(self):
        while not self.stop_event.is_set():
            try:
                if not self.run_once():
                    self.stop_event.wait(1)
            except Exception as exc:
                LOG.error('queue_unavailable type=%s', type(exc).__name__)
                self.stop_event.wait(3)


def make_server(app, host, port):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'IcbcRepo'
        sys_version = ''

        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def dispatch(self):
            try:
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) > 1:
                    self.send_error(400)
                    return
                length = int(self.headers.get('Content-Length', 0))
                if not 0 <= length <= MAX_BODY:
                    self.send_error(413)
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    self.send_error(400)
                    return
                status, headers, payload = self.server.app.handle(self.command, self.path, dict(self.headers), body, self.client_address[0])
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload)
            except (ValueError, TimeoutError, ConnectionError):
                self.close_connection = True

        do_GET = dispatch
        do_POST = dispatch

        def log_message(self, *_args):
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

        def __init__(self):
            self.app, self.slots = app, threading.BoundedSemaphore(16)
            super().__init__((host, port), Handler)

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    return Server()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--auth-file', required=True, type=Path)
    parser.add_argument('--template', required=True, type=Path)
    parser.add_argument('--public-url', default='http://127.0.0.1:18768/repo')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=18768)
    args = parser.parse_args()
    import fcntl
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (args.data_dir/'.repo.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        httpd = make_server(None, args.host, args.port)
        try:
            app = RepoApp(args.data_dir, args.auth_file, args.template, args.public_url)
            httpd.app = app
            app.store.recover()
            stop = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            worker = RepoWorker(app)
            worker.thread.start()
            serving = threading.Thread(target=httpd.serve_forever, daemon=True)
            serving.start()
            stop.wait()
            httpd.shutdown()
            worker.stop_event.set()
            worker.thread.join(275)
        finally:
            httpd.server_close()


if __name__ == '__main__':
    main()
