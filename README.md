# 工银理财 · 逆回购交易对手尽调入库复核台

经办人在浏览器上传交易对手盖章的《回购业务尽职调查表》，服务在本地离线识别印章、填报机构、落款日期和产品明细行（A–M 列），经人工复核后登记进 BIFF8 底表，并可随时导出已提交工作簿。

支持 PDF、扫描件、PNG/JPG 图片（含屏幕截图、浏览器整窗截图）、DOC/DOCX、XLS/XLSX。未识别到印章的文件只留存、不提取业务字段。

## 目录

| 路径 | 内容 |
| --- | --- |
| `icbc_review/` | 服务端：HTTP 与鉴权（`repo_nas_server.py`、`repo_nas_auth.py`）、台账与导出（`repo_registry*.py`）、识别流水线（`repo_intake*.py`、`table_layout.py`、`ocr.py`） |
| `web/repo-nas/` | 浏览器前端（登录、上传、复核、导出） |
| `scripts/ppocr-bridge.cjs` | 调用离线 PP-OCR 的 Node 桥接脚本 |
| `deploy/repo-nas/` | 镜像构建、运行层、Compose、反向代理示例、本机开发脚本 |
| `tests/` | 单元测试、端到端识别矩阵、浏览器测试脚本与合成数据 |
| `release/app.sha256` | 本仓库应用文件清单 |

## 构建与运行

```bash
python3 deploy/repo-nas/stage.py /path/to/build      # 按白名单暂存 18 个运行文件并生成 source-manifest.json
docker build --build-arg REPO_RUNTIME=icbc-repo-runtime:20261120 -t icbc-repo:local /path/to/build
```

运行层（Ubuntu 24.04、Python、Pillow、Poppler、LibreOffice、xlrd/xlwt/xlutils、Node 与离线 PP-OCR 模型）由 `deploy/repo-nas/Dockerfile.runtime` 构建，步骤见 [deploy/repo-nas/README.md](deploy/repo-nas/README.md)。

部署目录放置 `compose.yaml`、`.env`（`REPO_IMAGE=`）、`seed/initial.xls`（初始底表）、`secrets/admin.json`（凭据摘要，0600）和可写的 `data/`。容器以 UID 1000 运行、根文件系统只读、不发布宿主端口，由反向代理转发 `/repo/`。对外服务须用 `--public-url` 显式指定浏览器实际访问的 HTTPS 地址（代码默认值为本机回环示例 `http://127.0.0.1:18768/repo`）。

新建凭据：

```bash
PYTHONPATH=. python3 -c 'import getpass,sys; from icbc_review.repo_nas_auth import write_credentials; write_credentials(sys.argv[1], getpass.getpass())' secrets/admin.json
```

本机开发可用 `deploy/repo-nas/prepare_local.py` 与 `compose.local.yaml` 起独立实例（独立数据和随机凭据）。

## 测试

在应用镜像内运行（运行层自带依赖，`/opt/repo/vendor` 提供 xlutils）：

```bash
docker run --rm --network none -e PYTHONPATH=/w:/opt/repo/app:/opt/repo/vendor -w /w \
  -v "$PWD/tests:/w/tests:ro" --entrypoint /opt/venv/bin/python icbc-repo:local \
  -B -m unittest tests.test_repo_nas_workflow tests.test_repo_nas_ledger tests.test_repo_nas_batch_review
```

- `tests/repo_nas_dataset.py` 由授权样本生成私有测试集（样本本身不在仓库中），`tests/repo_nas_stamp_cases.py` 补充黑白真章与页眉空心椭圆两类反例。
- `tests/repo_nas_matrix.py --dataset 数据集 --output 新目录` 通过真实上传、后台识别、原件与预览，逐格核对 A–M。
- `tests/repo_nas_browser_server.py` 与 `repo_nas_browser.cjs` 用隔离服务验证多选上传、修订和下载。

## 版本记录

### 2026-12-11（生产镜像 `icbc-repo:20261211-01`）

修复“图片上传识别不到章、同一张图转成 PDF 后又能识别”：

1. **截图识别不到印章**（`repo_intake_layout.py`）：屏幕截图的黑字带 ClearType 红蓝色边，下采样后被当作彩色印迹，与压在“机构盖章/签字”上的红色印章环连在一起，圆环判定失败；PDF 经 JPEG 色度抽样恰好去掉了色边，所以能识别。现在找章前先在色度通道做 3×3 中值滤波，去掉 1 像素色边，保留真实印章笔画。
2. **识别到章但表格行为空**（`table_layout.py`）：表头“请填写实际管理人”折行后末字“人”落在格线边缘，截图 OCR 易漏读，整张表因表头不匹配被放弃。该列表头接受“实际管理”。
3. **浏览器 / PDF 阅读器整窗截图识别不出表格**（`repo_intake.py`）：深色工具栏、侧栏被当成表格横线。图片中最大的白色页面区域四周存在明显深色边框时，先裁出页面再识别；普通扫描件、照片与整页渲染不受影响。

回归：既有识别矩阵 26 + 2 例、单元测试 41 项全部通过；真实失败样本全部恢复识别。

### 2026-11-26（`icbc-repo:20261126-01`）

逆回购交易对手入库管理改版：批量复核、经办与历史修订、SQLite 结构 v3。

### 2026-11-20（`icbc-repo:20261120-01`）

NAS 独立服务首发：上传、离线识别、印章门槛、复核登记与 BIFF8 导出。
