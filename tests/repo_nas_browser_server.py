"""Serve a disposable real application for repo_nas_browser.cjs, with its own worker."""
import argparse
import json
from pathlib import Path
import secrets
import threading
import time

from icbc_review.repo_nas_auth import write_credentials
from icbc_review.repo_nas_server import RepoApp, RepoWorker, make_server


def serve(dataset, root, listen, port, browser_port):
    root.mkdir(mode=0o700,exist_ok=False)
    secret = secrets.token_urlsafe(24)
    nonce = secrets.token_hex(16)
    write_credentials(root/'admin.json',secret)
    class OwnedFixture(RepoApp):
        def handle(self, method, target, headers, body, peer='local'):
            if method == 'GET' and target == '/repo/qa-fixture':
                return self.response(200, {'nonce':nonce})
            return super().handle(method,target,headers,body,peer)

    with make_server(None,listen,port) as server:
        origin = f'http://127.0.0.1:{browser_port or server.server_port}/repo'
        app = OwnedFixture(root/'data',root/'admin.json',dataset/'ledger.xls',public_url=origin)
        server.app = app
        worker = RepoWorker(app)
        http = threading.Thread(target=server.serve_forever,daemon=True)
        worker.thread.start()
        http.start()
        try:
            ready = root/'ready.tmp'
            ready.touch(mode=0o600)
            ready.write_text(json.dumps(dict(url=origin+'/',nonce=nonce,password=secret)),encoding='utf-8')
            ready.replace(root/'ready.json')
            deadline = time.monotonic()+900
            while time.monotonic()<deadline and not (root/'stop').is_file():
                time.sleep(1)
        finally:
            server.shutdown()
            http.join()
            worker.stop_event.set()
            worker.thread.join(120)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--listen', choices=['127.0.0.1','0.0.0.0'], default='127.0.0.1')
    p.add_argument('--port',type=int,default=0)
    p.add_argument('--browser-port',type=int)
    args=p.parse_args()
    serve(args.dataset,args.out,args.listen,args.port,args.browser_port)
