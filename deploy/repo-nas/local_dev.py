"""Build on the local Docker daemon and serve only on 127.0.0.1:18768."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from stage import stage

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
STATE=Path.home()/'.local/state/icbc-repo-dev'
RUNTIME='icbc-repo-runtime:20261120'
RUNTIME_ID='sha256:d950b3ad53b0f3a9bf8b0940b2e1777908740fbe98e0af427c9e3d1e74204725'


def output(*args):
    return subprocess.check_output(args,text=True).strip()


def main():
    os.umask(0o077)
    if os.environ.get('DOCKER_HOST') or output('docker','context','inspect','--format','{{.Endpoints.docker.Host}}')!='unix:///var/run/docker.sock':
        sys.exit('请使用本机 WSL Docker socket。')
    if output('docker','image','inspect','--format','{{.Id}}', RUNTIME)!=RUNTIME_ID:
        sys.exit('本机缺少已核验的离线运行层。')
    STATE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not STATE.exists():
        with tempfile.TemporaryDirectory(dir=STATE.parent,prefix='.icbc-repo-dev-') as t:
            subprocess.run(['docker','run','--rm','--network','none','-v',t+':/bootstrap',
                '-v',str(ROOT)+':/src:ro','-w','/src','-e','PYTHONPATH=/src:/opt/repo/vendor',RUNTIME,
                '/opt/venv/bin/python','-B','deploy/repo-nas/prepare_local.py','/bootstrap/local'],check=True)
            (Path(t)/'local').rename(STATE)
    if STATE.is_symlink() or (STATE/'LOCAL_ONLY').read_text().strip()!='icbc-repo-dev':
        sys.exit('本机数据目录不是本项目的开发实例。')
    if subprocess.run(['docker','container','inspect','icbc-repo-dev'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
        if output('docker','inspect','--format','{{index .Config.Labels "icbc.environment"}}','icbc-repo-dev')!='local-development':
            sys.exit('同名容器不属于本机开发环境。')
    with tempfile.TemporaryDirectory(prefix='repo-local-build-') as t:
        context=Path(t)/'context';stage(context)
        manifest=(context/'source-manifest.json').read_bytes()
        tag='icbc-repo-dev:local-'+hashlib.sha256(manifest).hexdigest()[:16]
        subprocess.run(['docker','build','--pull=false','--network=none','--build-arg','REPO_RUNTIME='+RUNTIME,
                        '--label','icbc.environment=local-development','-t',tag,str(context)],check=True)
    env=STATE/'compose.env'
    env.write_text('REPO_DEV_IMAGE='+tag+'\nREPO_DEV_STATE='+str(STATE)+'\n')
    (STATE/'source-manifest.json').write_bytes(manifest)
    subprocess.run(['docker','compose','--project-name','icbc-repo-dev','--env-file',str(env),
        '-f',str(HERE/'compose.local.yaml'),'up','-d','--no-build','--pull','never'],check=True)
    print('本机开发测试入口 http://127.0.0.1:18768/repo/')
    print('本机账号 admin，密码文件',STATE/'local-password.txt')


if __name__=='__main__':
    main()
