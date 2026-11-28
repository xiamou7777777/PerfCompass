# 工作台如何从报告生成 Excel

入口有两个：浏览器通过 `app.py` 提供的 FastAPI 服务发请求；`perfdog_export.py` 在命令行直接调用核心模块。两条路径共享报告解析、指标、表格和 Excel 生成逻辑。调试时请选择离问题最近的一层，不必从界面一路单步进去。

| 现象 | 首先查看 | 核对什么 |
| --- | --- | --- |
| 链接无法识别、场景或整场数据缺失 | `core/parse.py`、`core/fetch.py`、`perfdog_mcp.py` | 报告标识、上游响应、场景与整场统计；分别处理缺值和数值零。 |
| 平台列不对、阈值或档位不生效 | `core/catalog.py`、`core/rules.py`、`core/storage.py` | 指标 ID、模板平台、规则范围和优先级。 |
| 网页结果或原始 Excel 行列不对 | `static/app.js`、`core/table.py`、`core/excel.py` | 核对平台、已选 Label、整场开关、筛选和显示列；结果预览与下载使用相同的行列选择。 |
| 仅分析页的公式或样式导出异常 | `univer/src/`、`core/univer_excel.py` | 这里走编辑后工作簿的导出路径，不是上方的原始报告导出。 |
| 模板或报告集换机后找不到 | `core/storage.py` | 服务端持久化目录与浏览器本地工作簿是两种存储，分别备份。 |

## 对照浏览器请求

以单账号为例，`POST /api/login` 验证当前账号；`POST /api/reports` 解析报告；`POST /api/catalog` 给出指标目录；`POST /api/table` 按所选场景及模板产生结果；`POST /api/export` 输出原报告 XLSX。编辑后的工作簿另走 `POST /api/univer/export`。多账号的报告、表格与导出有独立的 `/api/multi/…` 路由，不能混用来源账号。

`GET /api/mcp/capabilities` 和 `POST /api/mcp/run` 属于显式选择的工具工作台，并不是生成原报告所必需的调用。官方写操作与本地模板、快照不同，详见 [MCP 能力清单](MCP能力清单.md)。不要用真实 Token 录制请求样本。

## 给改动配什么回归

- Python 逻辑修改后，从根目录运行 `python -m unittest discover -s tests -p "test_*.py" -v`。这些用例使用合成/模拟数据，不是线上服务的可用性探针。
- 页面流程用 `python tests/serve_workspace_fixture.py --port 8875` 在回环地址验证；演示数据与预期结果见[使用指南](../README.md#demo)。不要为回归拷贝浏览器用户资料。
- 改工作簿源码后先跑 `univer/` 的 npm 测试和构建，再打包。原始表格与编辑后的工作簿应分别导出并读回核对；仅看到下载按钮可用不代表文件内容正确。
