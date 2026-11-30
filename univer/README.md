# PerfDog Univer 工作簿

## 整列拖动

先点 A/B/C 等列字母选中整列，再拖动同一列字母到目标位置；原始页可把报告名称移到时长后、Avg(FPS)前。只允许报告列之间整列重排，原值/表头内容、增删和局部移格继续保护。生成的分组表头自动拆合；原生移动同步列宽、样式、链接和公式引用，支持撤销/重做、本机/JSON恢复与工作簿 Excel 新列序。

`src/column-reorder.mjs` 使用 SDK 原生移动命令与公开权限服务，不提前解析渲染控制器。只有手势/撤销事务临时租用 SetCellValue（原生移列检查要求），业务 guard 始终禁止原始值/公式/粘贴写入，包括租用期；Insert/Delete 始终关闭，结束/取消/失焦/异常/超时/卸载归还。模型与 Python 通过稳定 pdColumn 映射完整列排列，真实链接按 pdRow/pdColumn 重置。列序属于浏览器工作簿，不改变原表模板或「报告导出选项」的列序。


项目：https://github.com/dream-num/univer 。使用 Apache-2.0 开源 SDK，不克隆整个 monorepo，不接商业服务。
本目录专门存放固定版本依赖、源码、测试和构建配置。SDK/presets 固定为 **1.6.1**。

## 用户行为

- 首次查看结果默认进入「原表预览」，每页 50 行，不需要加载 Univer。需要编辑时切换到「Univer 工作簿」；工作簿使用原表筛选后的全部行，不受原表页码限制。当前浏览器会记住主动选择的视图和每页行数。
- 「原始数据」页：数值、表头和行列关联受保护；可调整格式、边框、行高列宽、筛选及完整行排序。排序不能只选部分列或移动两行表头。
- 「分析」页：独立可编辑副本，可修改值、写公式、合并、添加页、调整字体、底色、数字格式、冻结、排序、筛选、条件格式和超链接。
- 在工作簿中框选后 Ctrl+C 使用 Univer 自己的剪贴板。工作簿栏「不带样式复制」默认关闭；勾选后通过原 SDK writeText 只复制显示内容和行列，不带样式/公式/链接；取消恢复原 SDK text/plain + text/html + custom MIME。偏好保存在 localStorage.pd_univer_copy_plain，不修改工作簿或导出。上方「复制原始报告」仍按旧报告口径，不包括分析页，也不受此开关影响。
- 工作簿视图的主按钮「导出工作簿（含分析页）」和簿内 Excel 按钮导出当前工作簿，保留支持的分析公式和格式。无论在哪种视图，「报告导出选项」始终只导出原报告，不含分析页；PNG、打印也按原表筛选后的全部行，不是当前页或工作簿视图。
- 自动/手动保存到当前浏览器 IndexedDB（perfdog-univer-v1/books），不保存 token，草稿保存不会上传分析编辑。仅在点击导出工作簿时，把所需工作簿数据发给当前工作台服务生成 Excel。本机账号/工作区/平台和实际原始投影独立隔离。筛选或模板变化会打开对应工作簿；切回相同投影可恢复。
- 切换到另一份数据、恢复备份或准备离开工作簿时，会先处理未保存修改。若保存失败，继续显示原工作簿和草稿。可「重试保存」或「备份当前草稿 JSON」；当有待执行的切换时，可「留在当前工作簿」，或确认「放弃修改并继续」。下载备份不是保存成功，也不会自动授权丢弃草稿。
- 下载「备份 JSON」；恢复时要求同一原始投影。清浏览器数据、换浏览器/电脑/站点端口会失去本机记录，服务器 data 目录备份不包含工作簿。跨电脑请携带 JSON、先加载相同报告/模板再恢复。

## 开源范围与出口边界

开源 SDK 提供画布、编辑、公式、格式、合并/冻结、筛选、排序、超链接和条件格式。
官方高级 XLSX 导入导出、图表、透视表、协作、版本历史等商业能力未安装。**不支持任意 XLSX 导入**；JSON 备份恢复不是 XLSX 导入。
本项目 `core/univer_excel.py` 是本地 openpyxl 转换桥，不是官方商业转换器，也不承诺 Excel 全特性逐项无损。

本地 XLSX 支持单元格值/显式安全公式、字体/底色/常见边框/对齐/数字格式、行高列宽/隐藏、合并/冻结、HTTP(S)链接、值/自定义筛选、常见高亮/2或3色色阶/基础数据条。图标集、颜色筛选等未映射特性会明确报错，建议保留 JSON，不静默丢弃。富文本导出为文本加单元格样式，不保留所有 run 级样式；高级数据条效果可能不同。
公式出口使用函数白名单，拒绝 DDE、外部工作簿、WEBSERVICE、HYPERLINK 和 INDIRECT；普通以 `=` 开头的文本仍是文本。openpyxl 不计算公式，XLSX 请求 Excel 打开时重算。空指标保持空，不写成 0；序列号保持文本与前导零。
最多 12 页、500,000 个已有单元格，每页最多 50,000 行/512 列；备份/导出快照最多 30 MB。原始数据服务器会重新按权限重建并验证，而非相信客户端只读标记。

## 维护与构建

普通使用者不需要执行下面的命令：发行版 EXE 和带有 `static/univer/` 的源码都已包含工作簿前端。安装、登录和第一次导出见[主使用指南](../README.md)。只有维护工作簿源码或需要重新生成前端时，才从项目根目录打开 PowerShell，执行：

```powershell
cd univer
npm.cmd ci --ignore-scripts --no-audit --no-fund
npm.cmd test
npm.cmd run build
cd ..
```

如果还需要制作 Windows EXE，请在已安装项目 Python 依赖与 PyInstaller 的环境中，从根目录运行 `python -m PyInstaller --noconfirm --clean perfdog.spec`。

产物在 `static/univer`，许可证自动归集为 THIRD_PARTY_NOTICES.txt。所有脚本/CSS/字典 chunk 随 exe 离线打包，不需要 Node、npm、CDN 或商业服务器。获取 PerfDog 报告仍需要网络与本人的 token。
只改 Python/原工作台不必重建 SDK；改本目录源码必须先 build，再打包；不要把 node_modules 或 .npm-cache 加入 PyInstaller。

## 文件分工

- src/model.mjs：原始投影→快照、稳定签名、身份校验、插件状态提取。
- src/main.js：SDK 注册、源保护、本机保存、同源父页消息桥、分析页与 JSON 操作。
- `src/draft-guard.mjs`、`tests/workbook-draft.test.mjs`：切换前的保存、失败恢复、连续请求与重试；父页 `../static/workbook-bridge.js` 仅采用子页确认载入的导出上下文。
- src/storage.mjs：仅本机 IndexedDB。
- src/clipboard.mjs：经 UniverUIPlugin 配置 override/useFactory 注入的系统写入适配器（createUniver 的顶层 override 只作用于 core，不能覆盖此服务），选择原 SDK write/writeText；不改 node_modules、不取消复制绕过权限、不修改临时事件 html。
- `tests/clipboard.test.mjs`：用模拟剪贴板检查纯文本与带样式复制的分流，不写入系统剪贴板。
- src/style.css / index.html：独立 iframe 界面，避免 React/Canvas 与原 Vue 企业样式冲突。
- vite.config.mjs：构建到 static/univer。
- scripts/licenses.mjs：打包许可证。
- tests/model.test.mjs：映射与原值不可变单测。
- ../core/univer_excel.py：本地 XLSX 与安全校验。
- `../tests/test_univer_api.py`、`../tests/test_univer_excel.py`：Python 接口与工作簿转换测试。前面的 `npm.cmd test` 只运行本目录的 JavaScript 单元测试，不启动浏览器。

消息通道 perfdog-univer-v1 验证 origin/source；只传表格/模板/opaque 工作区键，**不传 token**。iframe 用于样式与运行环境隔离，因同源不是对恶意第三方脚本的安全沙箱。
