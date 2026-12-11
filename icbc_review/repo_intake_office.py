"""Validate inactive Office packages and convert inside the offline NAS worker."""

import io
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile


def _xml(data):
    if b'\x00' in data or re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', data, re.I):
        raise ValueError('Office XML 不允许 DTD 或实体声明')
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError('Office XML 损坏') from exc


def validate_package(data, ext):

    main, mime = {
        '.docx': ('word/document.xml', 'wordprocessingml.document'),
        '.xlsx': ('xl/workbook.xml', 'spreadsheetml.sheet'),
    }[ext]
    try:
        with ZipFile(io.BytesIO(data)) as z:
            entries = z.infolist()
            if len(entries) > 2048 or sum(e.file_size for e in entries) > 64 << 20:
                raise ValueError('Office 解包规模超过限制')
            names = set()
            for entry in entries:
                name = entry.filename
                key = name.casefold()
                if (
                    key in names
                    or entry.flag_bits & 1
                    or '\\' in name
                    or ':' in name
                    or name.startswith('/')
                    or '..' in PurePosixPath(name).parts
                    or entry.file_size > 32 << 20
                ):
                    raise ValueError('Office 包含重复、加密或无效的部件')
                names.add(key)
                if any(
                    s in key
                    for s in (
                        'vbaproject',
                        'activex/',
                        'embeddings/',
                        'externallinks/',
                        'macrosheets/',
                        'querytables/',
                        'connections.xml',
                        'customui/',
                    )
                ):
                    raise ValueError('Office 包含活动内容或外部数据源')
                if key.endswith(('.xml', '.rels')):
                    root = _xml(z.read(entry))
                    if key == '[content_types].xml':
                        types = {n.get('PartName'): n.get('ContentType', '') for n in root}
                        if (
                            types.get('/' + main)
                            != 'application/vnd.openxmlformats-officedocument.' + mime + '.main+xml'
                        ):
                            raise ValueError('Office 主文档格式不符')
                        if any(
                            re.search(r'macro|vba|activex|oleobject', v, re.IGNORECASE)
                            for v in types.values()
                        ):
                            raise ValueError('Office 包含活动内容')
                    elif key.endswith('.rels'):
                        parent = posixpath.dirname(posixpath.dirname(name))
                        for rel in root:
                            target = unquote(rel.get('Target', ''))
                            if (
                                rel.get('TargetMode', '').lower() == 'external'
                                or re.search(r'[:\\]', target)
                                or target.startswith('//')
                                or posixpath.normpath(posixpath.join(parent, target)).startswith('..')
                            ):
                                raise ValueError('Office 包含外部关系')
                    else:
                        for n in root.iter():
                            tag = n.tag.rsplit('}', 1)[-1]
                            if tag.lower() in ('altchunk', 'oleobject', 'ddelink', 'externalbook'):
                                raise ValueError('Office 包含外部嵌入对象')
                            if tag in ('instrText', 'fldSimple', 'f') and re.search(
                                r'\b(?:DDE(?:AUTO)?|INCLUDETEXT|INCLUDEPICTURE|WEBSERVICE|RTD)\b',
                                (n.text or '') + ' ' + ' '.join(n.attrib.values()),
                                re.IGNORECASE,
                            ):
                                raise ValueError('Office 包含外部取数域')
            if not {'[content_types].xml', '_rels/.rels', main} <= names:
                raise ValueError('Office 主文档缺失')
            if z.testzip() is not None:
                raise ValueError('Office 文件校验失败')
    except (BadZipFile, KeyError, RuntimeError, OSError, NotImplementedError) as exc:
        raise ValueError('Office 文件损坏') from exc


def validate_binary(data, ext):
    from xlrd.compdoc import CompDoc

    if not data.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):
        raise ValueError('文件不是二进制 Office 文档')
    try:
        c = CompDoc(data, logfile=io.StringIO())
        names = {node.name.casefold() for node in c.dirlist}
        if any(
            'vba' in n or n in ('macros', 'objectpool', 'encryptedpackage', 'encryptioninfo') for n in names
        ):
            raise ValueError('Office 文件包含宏、活动对象或加密内容')
        if ext == '.doc':
            stream = c.get_named_stream('WordDocument')
            if (
                not stream
                or len(stream) < 32
                or stream[:2] != b'\xec\xa5'
                or struct.unpack_from('<H', stream, 10)[0] & 0x8100
            ):
                raise ValueError('Word 文件损坏或已加密')
        else:
            stream = c.get_named_stream('Workbook') or c.get_named_stream('Book')
            if not stream or stream[:2] not in (b'\x09\x08', b'\x09\x04', b'\x09\x02', b'\x09\x00'):
                raise ValueError('Excel 工作簿流缺失')
            offset = 0
            while offset + 4 <= len(stream):
                kind, size = struct.unpack_from('<HH', stream, offset)
                start = offset + 4
                if start + size > len(stream):
                    raise ValueError('Excel 工作簿记录损坏')
                if (
                    kind == 0x2F
                    or (kind == 0x85 and size >= 6 and stream[start + 5] in (1, 6))
                    or (
                        kind == 0x1AE
                        and size >= 4
                        and stream[start + 2 : start + 4] not in (b'\x01\x04', b'\x01\x3a')
                    )
                ):
                    raise ValueError('Excel 含加密、宏表或外部连接')
                offset = start + size
    except (IndexError, KeyError, struct.error, AssertionError) as exc:
        raise ValueError('旧版 Office 文件损坏') from exc
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError('旧版 Office 复合文档损坏') from exc


CONVERSION_TIMEOUT = 90
MAX_BYTES = 64 << 20


def _offline_exec(command):
    """Linux child-only entry: inherited seccomp policy survives exec and fork.

    No preexec_fn in the threaded server, privileged namespace, Docker socket,
    or host firewall mutation. Fail closed on unsupported architectures.
    """
    import ctypes
    import platform
    import resource
    import signal

    architecture = {'x86_64': (0xC000003E, 41, 53), 'aarch64': (0xC00000B7, 198, 199)}
    arch, socket_call, socketpair_call = architecture[platform.machine()]

    class Filter(ctypes.Structure):
        _fields_ = [
            ('code', ctypes.c_ushort),
            ('jt', ctypes.c_ubyte),
            ('jf', ctypes.c_ubyte),
            ('k', ctypes.c_uint32),
        ]

    class Program(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ushort), ('filter', ctypes.POINTER(Filter))]

    # seccomp_data offsets: arch=4, nr=0, args[0]=16. Permit only AF_UNIX
    # sockets; deny io_uring (which can otherwise create sockets) and x32 ABI.
    instructions = [
        (0x20, 0, 0, 4),
        (0x15, 1, 0, arch),
        (0x06, 0, 0, 0x80000000),
        (0x20, 0, 0, 0),
        (0x35, 6, 0, 0x40000000),
        (0x15, 3, 0, socket_call),
        (0x15, 2, 0, socketpair_call),
        (0x15, 3, 0, 425),
        (0x06, 0, 0, 0x7FFF0000),
        (0x20, 0, 0, 16),
        (0x15, 1, 0, 1),
        (0x06, 0, 0, 0x00050001),
        (0x06, 0, 0, 0x7FFF0000),
    ]
    filters = (Filter * len(instructions))(*(Filter(*row) for row in instructions))
    program = Program(len(filters), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    # Keep the converter bound to its owning service even if that service exits.
    # The service is legitimately PID 1 inside a container. Compare against the
    # parent's explicit identity rather than mistaking every PPID 1 for an orphan.
    owner = int(os.environ.get('ICBC_CONVERTER_PARENT_PID', os.getppid()))
    for option, arg in ((1, signal.SIGKILL), (38, 1)):
        if libc.prctl(option, arg, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'conversion isolation unavailable')
    if owner <= 0 or os.getppid() != owner:
        raise RuntimeError('conversion owner exited')
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(CONVERSION_TIMEOUT + 10)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES, MAX_BYTES))
    if libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'conversion seccomp unavailable')
    os.execve(command[0], command, os.environ)


def convert(source, root, target='pdf'):
    if sys.platform != 'linux':
        raise RuntimeError('Office 离线转换需要 NAS Linux 运行环境')
    found = os.environ.get('ICBC_LIBREOFFICE') or shutil.which('soffice')
    if not found:
        raise RuntimeError('缺少 LibreOffice Writer/Calc')
    executable = Path(found).resolve().with_name('soffice.bin')
    profile = root / 'profile'
    (profile / 'user').mkdir(mode=0o700, parents=True, exist_ok=True)
    (profile / 'user' / 'registrymodifications.xcu').write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop><prop oor:name="Field" oor:op="fuse"><value>false</value></prop><prop oor:name="Chart" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>""",
        encoding='utf-8',
    )
    out = root / ('converted-' + target)
    out.mkdir()
    fmt = target
    if target == 'pdf':
        fmt = (
            'pdf:calc_pdf_Export:{"SinglePageSheets":{"type":"boolean","value":"true"}}'
            if source.suffix in ('.xlsx', '.xls')
            else 'pdf:writer_pdf_Export'
        )
    command = [
        sys.executable,
        '-I',
        str(Path(__file__).resolve()),
        str(executable),
        '-env:UserInstallation=' + profile.as_uri(),
        '--headless',
        '--nologo',
        '--nodefault',
        '--nofirststartwizard',
        '--norestore',
        '--convert-to',
        fmt,
        '--outdir',
        str(out),
        str(source),
    ]
    env = dict(
        PATH=os.defpath,
        HOME=str(root),
        TMPDIR=str(root),
        LC_ALL='C.UTF-8',
        SAL_USE_VCLPLUGIN='svp',
        ICBC_CONVERTER_PARENT_PID=str(os.getpid()),
    )
    for attempt in range(2):
        proc = subprocess.run(
            command,
            env=env,
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=CONVERSION_TIMEOUT,
        )
        if proc.returncode != 81 or attempt:
            break
    result = out / (source.stem + '.' + target)
    if proc.returncode or not result.is_file() or not 0 < result.stat().st_size <= MAX_BYTES:
        raise ValueError('Office 离线转换失败或文档超限')
    return result


if __name__ == '__main__':
    _offline_exec(sys.argv[1:])
