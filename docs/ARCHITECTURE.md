# 工作台如何从报告生成 Excel

入口有两个：浏览器通过 `app.py` 提供的 FastAPI 服务发请求；`perfdog_export.py` 在命令行直接调用核心模块。两条路径共享报告解析、指标、表格和 Excel 生成逻辑。调试时请选择离问题最近的一层，不必从界面一路单步进去。

| 现象 | 首先查看 | 核对什么 |
| --- | --- | --- |
| 链接无法识别、场景或整场数据缺失 | `core/parse.py`、`core/fetch.py`、`perfdog_mcp.py` | 报告标识、上游响应、场景与整场统计；分别处理缺值和数值零。 |
| 平台列不对、阈值或档位不生效 | `core/catalog.py`、`core/rules.py`、`core/storage.py` | 指标 ID、模板平台、规则范围和优先级。 |
| 网页结果或原表 Excel 行列不对 | `static/app.js`、`core/table.py`、`core/excel.py` | 核对平台、已选 Label、整场开关、筛选、显示列及导出范围。原表默认渲染 50 行，但默认报告导出、PNG、打印取筛选后的全部行；「当前页」才取本页。 |
| 预览和 Excel 的差值不一致 | `static/app.js`、`core/compare.py`、`core/excel.py` | 完整表先按设备基线、再按主基线匹配，之后才投影导出范围；按列 ID 对齐取值，基线可在当前页外。核对每行基线的账号、报告、场景键。 |
| 网页任务导出漏报告 | `app.py`、`core/fetch.py`、`core/taskbatch.py` | 比较任务清单、成功数、失败数；核对 409 确认流程及部分 Excel 内的「缺失清单」，不要只验下载状态。 |
| 分析页公式或切换时草稿丢失 | `static/workbook-bridge.js`、`univer/src/draft-guard.mjs`、`univer/src/main.js`、`core/univer_excel.py` | 工作簿由同源 iframe 按需加载，导出采用已成功载入的那一簿。旧簿保存失败时不得挂载新簿；备份、重试、留在原簿和明确放弃须区分。 |
| 模板或报告集换机后找不到 | `core/storage.py` | 服务端持久化目录与浏览器本地工作簿是两种存储，分别备份。 |

## 对照浏览器请求

以单账号为例，`POST /api/login` 验证当前账号；`POST /api/reports` 解析报告；`POST /api/catalog` 给出指标目录；`POST /api/table` 按所选场景及模板产生结果；`POST /api/export` 输出原报告 XLSX。编辑后的工作簿另走 `POST /api/univer/export`。多账号的报告、表格与导出有独立的 `/api/multi/…` 路由，不能混用来源账号。

- 原表导出请求的 `row_keys` 和 `column_ids` 指定要交付的精确行及列序。`baseline` 是可选主基线，`device_baselines` 是有序的设备基线行引用。同型号取第一条，不推断场景；只设设备基线时，不比较未匹配行。旧报告集的 `报告|场景` 主基线仅在唯一匹配时升级，设备基线另存为 `device_baseline_keys`。原表框选导出不发送基线引用。
- `POST /api/task-export`（多账号 `/api/multi/task-export`）会核对所选范围。仍有失败时，先返回 `409 task_export_incomplete`：含 `requested`、`succeeded`、`failed`、`failures` 和本次 `confirmation`，不是 XLSX。可重新请求以重试；成功项在对应账号缓存有效时复用。仅在明确接受缺失名单、至少成功一份，并同时回传 `allow_partial: true` 和有效确认值后，才发部分文件；范围或失败项改变则重新确认。全部成功正常出表，不需确认。
- `GET /guide` 优先以内联 `application/pdf` 返回[图文手册](../static/docs/manual.pdf)。`core/guide.py` 将 PDF 与同目录 `manual.pdf.sha256` 比对，避免误用旧版或私有同名文件；该摘要用于版本核对，不是数字签名。未匹配时回退到根 `README.md`（UTF-8 `text/plain`）；若文字版也缺失则返回 404。
- [配图](guide/images/results.png)只采用离线演示数据。换图后要同步重建 PDF，逐页审阅，再从最终成品生成发行摘要，三者一起提交。PyInstaller 复用同一套校验，`static/docs/` 不整目录收录；缺摘要的旧 PDF 不入包，已有摘要但 PDF 缺失或不匹配时停止构建。

`GET /api/mcp/capabilities` 和 `POST /api/mcp/run` 属于显式选择的工具工作台，并不是生成原报告所必需的调用。官方写操作与本地模板、快照不同，详见 [MCP 能力清单](MCP能力清单.md)。不要用真实 Token 录制请求样本。

排查等待时间时，可在当前页面的浏览器开发者工具中查看 User Timing 的 `PerfCompass:工作台就绪`、`PerfCompass:报告列表更新`、`PerfCompass:结果表更新`。它们只记录本页最近一次相应操作的耗时，不上传遥测，也不是远端 SLA 或逐份报告的进度。

## 给改动配什么回归

- Python 逻辑修改后，从根目录运行 `python -m unittest discover -s tests -p "test_*.py" -v`。这些用例使用合成/模拟数据，不是线上服务的可用性探针。
- 在仓库根运行 `node --test tests/workspace-output.test.cjs tests/device_baselines.test.mjs tests/workbook-bridge.test.mjs`，检查主界面的分页和输出范围、工作簿桥接、精确基线及报告集恢复。可再用 `python tests/serve_workspace_fixture.py --port 8875` 在回环地址手动验证；数据与预期结果见[使用指南](../README.md#demo)。不要为回归拷贝浏览器用户资料。
- 验收大表时，在上述夹具命令末尾加 `--large`，打开它打印的 `/fixture/large` 地址。导入 20 份各带 50 个场景的合成报告后，核对原表首屏只有 50 个数据行、下一页从第 51 行开始，以及首次切入工作簿前没有加载工作簿资源。
- 改工作簿源码后，在 `univer/` 运行 `npm.cmd test` 和 `npm.cmd run build` 后再打包（新环境先按[工作簿说明](../univer/README.md)安装锁定依赖）。原始表格与编辑后的工作簿应分别导出并读回核对；仅看到下载按钮可用不代表文件内容正确。

## 清理本地工作区时保留什么

- `build/` 是 PyInstaller 的中间目录，不是用户启动的 EXE。在没有构建任务时可以清理；项目源码旁的 `__pycache__/` 也可以重新生成。
- `.npm-cache/` 和 `univer/.npm-cache/` 是下载缓存，不是已安装的依赖。清理它们不影响现有离线工作台；以后重新安装依赖可能需要联网。
- `static/vendor/`、`static/univer/` 和许可声明是发行内容；`univer/src/` 和锁文件用于重建工作簿。不要因为它们看起来像第三方或编译文件就删除。
- `dist/` 可能同时有 EXE 和运行时 `data/`。下载的 Excel、工作簿备份和历史验收资料也不一定能重新生成；不要按 `.gitignore` 批量清空这些内容。
