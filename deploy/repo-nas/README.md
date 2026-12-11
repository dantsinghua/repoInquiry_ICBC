# 回购尽调 NAS 服务

应用模块为 `icbc_review.repo_nas_server`。服务仅需一份初始 BIFF8 工作簿、独立的管理员凭据摘要与可写的数据卷。识别在 NAS 本地运行。Windows 企点、活期利率函服务和银行余额库独立维护。

## 构建

从回购程序目录执行 `python3 deploy/repo-nas/stage.py 新目录`。暂存目录只包含应用白名单内的 Python、页面及模型调用脚本，`source-manifest.json` 记录逐文件 SHA-256。以该目录为 Docker build context，并传入通过验证的 REPO_RUNTIME 镜像。

首发运行层采用 Ubuntu 24.04、已有本地 PP-OCR 的 Node/模型文件、Pillow、Poppler、LibreOffice Writer/Calc 及 BIFF8 读取写入依赖。Dockerfile.runtime 从模型源镜像构建依赖阶段，最终层选择系统组件、Python 环境和 OCR 资产，运行目录为 /opt/repo/app。发布目录和镜像均不包含业务底表或凭据。

重建运行层时，在 Ubuntu Noble amd64 准备机上保存实际 MODEL_IMAGE 中的 `/var/lib/dpkg/status`；运行 `prepare_debs.py status文件 构建目录/debs`，按本机受信 APT 索引校验包摘要。将 xlutils 2.0.0 安装到该构建目录的 `vendor/`（xlwt 与其余依赖由系统包或固定 Python 环境提供）。把 Dockerfile.runtime 复制为构建目录的 Dockerfile，再执行 `docker build --network none -t icbc-repo-runtime:20261120 构建目录`。源镜像与目标应用运行镜像标识在首发报告中记录。

## 运行和清单

NAS 部署目录内放置 `compose.yaml`、`.env`（REPO_IMAGE）、`seed/initial.xls`、`secrets/admin.json`、`data/`。凭据文件权限 0600；本应用进程 UID 1000。初始模板和凭据以只读挂载提供。实际始发工作簿为 15 列，A–M 对应产品及联系人信息，N、O 存复核通过时间和手填经办。初始模板的版本必须与数据库中的基线一致。导出接口返回已提交的 BIFF8 工作簿。

生产流量经现场 HTTPS 反向代理进入。nginx-repo.conf 为只包含回购路径的示例，上游指向本应用独立内部网络中容器的 18768 端口。Compose 不发布宿主端口，对外地址通过 --public-url 显式配置。浏览器使用 /repo/；Cookie 为 icbc_repo_session、Path=/repo/、有效期 24 小时。回购和活期的账号设置可相同，会话库及业务卷各自独立。

升级前在隔离卷验证并记录镜像摘要，核对容器数据挂载、模板摘要和在途任务。备份业务卷（含原件、预览、registry.sqlite3）、认证库、种子及部署配置。切换后核对已通过修订、清单字节及下载。撤回版本时保留用户新增数据；涉及数据库版本变化应先在副本验证恢复。公网巡检用正常页面和鉴权 GET，模拟上传、修改、审批在隔离服务执行。

## 验收入口

- `tests/repo_nas_dataset.py` 基于授权的三份样本生成私有测试文件与独立 oracle；`tests/repo_nas_stamp_cases.py` 补充黑白真章与页眉空心椭圆。
- `tests/repo_nas_matrix.py --dataset 私有数据集 --output 新证据目录` 通过真实上传、worker、原件与预览，逐格检查 A–M。测试目录挂载在最终应用容器中，同一容器内导入交付的应用模块。
- `python -B -m unittest tests.test_repo_nas_workflow tests.test_repo_nas_ledger -v` 核对审批、经办、历史记录、重复覆盖、初始行绑定、并发及失败回滚。`repo_nas_browser_server.py` 与 `repo_nas_browser.cjs` 用隔离真实服务验证多选上传、修订和实际下载。
