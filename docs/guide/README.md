# 按操作查找界面截图

这些 PNG 来自当前版工作台的真实组件，画面中的账号名、设备、报告和数值都是离线合成样例。截图用于认出按钮和核对操作范围，不代表真实测试结果。需要完整步骤，请看[图文手册 PDF](../../static/docs/manual.pdf)或[文字使用说明](../../README.md)。

| 我想做什么 | 打开原尺寸截图 |
| --- | --- |
| 找到入口、切换平台 | [工作台导航](images/overview.png) · [顶栏与使用说明](images/topbar.png) · [平台侧栏](images/platforms.png) |
| 添加报告和挑选任务 | [粘贴报告](images/import.png) · [按任务选择](images/task.png) · [筛选任务中的报告](images/task-filters.png) |
| 核对一次导入了哪些报告、场景与设备 | [报告与场景](images/reports.png) · [连接方式](images/connections.png) · [结果表中的设备列](images/device-fields.png) · [查找设备参数](images/device-params.png) |
| 选择指标和性能标准 | [指标与阈值入口](images/template.png) · [Android 参数](images/metrics.png) · [iOS 参数](images/ios.png) · [阈值规则](images/rules.png) · [档位与设备](images/tiers.png) |
| 保存同一套报表配置，下次复用 | [模板管理](images/templates.png) |
| 看结果、挑出关心的行列 | [原表预览](images/results.png) · [结果区工具](images/features.png) · [翻到下一页](images/pagination.png) · [搜索报告或场景](images/search.png) · [筛选指标](images/filters.png) |
| 调整显示、复制选区 | [显示列与行号](images/columns.png) · [框选单元格](images/selection.png) · [数字格式与行高](images/format.png) · [格式调整后的表格](images/format-table.png) |
| 比较基线、下载正确的 Excel | [基线对比](images/baseline.png) · [报告导出选项](images/export.png) · [含分析页的工作簿](images/workbook.png) · [批量导出有缺失时的清单](images/partial.png) |
| 编辑分析页、分享结果 | [工作簿工具栏](images/workbook-tools.png) · [工作簿整列移动说明](images/column-guide.png) · [快照有效期](images/snapshot-expiry.png) |
| 查看其他 PerfDog 工具 | [MCP 工具入口](images/mcp.png) · [工具与权限说明](../MCP能力清单.md) |

## 维护者：换图后同步更新 PDF

在仓库根目录操作。工作台夹具使用项目 Python 环境；制图需要已有的 Python `playwright`、Pillow 和 Chromium/Edge，PDF 排版另需 PyMuPDF。这些不是普通用户启动工作台的依赖。

1. 在第一个终端启动只监听回环地址的夹具：

   ```powershell
   .\.venv\Scripts\python.exe -B -X utf8 tests/serve_workspace_fixture.py --manual --port 8898
   ```

2. 在第二个终端，用安装了上述制图依赖的 Python 运行：

   ```powershell
   python -B -X utf8 tools/render_guide_images.py --port 8898
   python -B -X utf8 tools/build_user_guide.py --output build/docs/manual.pdf
   python -B -X utf8 tools/verify_user_guide.py --pdf build/docs/manual.pdf
   ```

   不指定图名会生成全部 33 幅；只更新某张时，在截图命令末尾加该图名即可。要看单个场景，可在本机打开 `http://127.0.0.1:8898/fixture/manual/results`，把最后一段替换为图名（不含 `.png`）。不要输入真实 Token、分享密码或报告链接。截图工具只截取场景标出的可见区域，并使用独立的浏览器上下文，不使用已有个人资料。结束后在夹具终端按 `Ctrl+C`。

3. 逐张看原图，尤其核对筛选行数、页码、导出按钮以及工作簿是否已加载。在 PDF 中再核对图题、文字、目录跳转和是否有裁切。确认无敏感内容后，将审阅过的 `build/docs/manual.pdf` 更新为 `static/docs/manual.pdf`，并将该文件的 SHA-256（64 位小写十六进制，一行）写入相邻的 `manual.pdf.sha256`。一起提交图片、PDF、摘要和有变化的文字说明；包内手册选择规则见[架构说明](../ARCHITECTURE.md)。

正式文档只链接本目录的配图。已有旧工作区如仍需刷新历史图名，可在审阅正式 PNG 后单独运行 `python -B -X utf8 tools/sync_legacy_guide.py --apply`。它先将被替换的旧图备份到 Git 忽略的本地目录；**全新克隆无需此步骤**。切勿将旧 `docs/manual/`、验收截图或本地备份整目录复制到公开仓库。

分发带图手册的 EXE 时，从干净工作区按[主指南的打包步骤](../../README.md#开发测试与-windows-打包)运行 `perfdog.spec`。打开成品中的「使用说明」核对 PDF，不要把文字回退当作图文版验收通过。只交付已核验的 EXE 和同版本 PDF，不发送旧 `dist/` 整目录、旧批处理可能另外复制的 `使用说明.txt` 或运行数据。
