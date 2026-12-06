"""把公开的合成场景截图排成中文操作手册；只依赖 PyMuPDF，不需要访问网络。

在项目根运行 python -X utf8 tools/build_user_guide.py --output build/docs/manual.pdf。
生成和校验都成功才替换输出；默认写到 build，不动已发布版本和历史原件。
"""
import argparse
import os
from pathlib import Path
import re
import struct
import tempfile
from typing import NamedTuple, Tuple

import fitz  # PyMuPDF，使用自带可嵌入的 CJK 字体，不依赖阅读者安装中文字体。


ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / 'docs/guide/images'
W, H = 1080, 720  # 横向屏幕阅读；截图保持原像素，不以 PDF 预览尺寸重采样。
FONT = fitz.Font('cjk')
FONT_BUFFER = FONT.buffer
RESOURCE = 'GuideCJK'


class Topic(NamedTuple):
    scene: str
    group: str
    title: str
    intro: str
    caption: str
    steps: Tuple[Tuple[str, str], ...]


# 结构固定为“一页一个操作、一幅真实截图”；插图只从显式清单读取，绝不扫描历史截图目录。
TOPICS = (
    Topic('overview', '准备', '启动工作台，连接自己的账号',
          '工作台读取已有的 PerfDog 报告；打开网页表示本地服务已启动，不代表已经连上 PerfDog。',
          '工作区标题和平台提示；首次使用时还须在页眉验证自己的账号。', (
              ('个人电脑上启动', '在 EXE 所在目录用 PowerShell 运行下方命令。打开控制台打印的「本机访问」地址，使用期间不要关闭控制台。'),
              ('验证自己的 Token', '在 PerfDog 网页生成本人账号的 MCP Token，在工作台右上「设置 Token」→「保存并验证」。分享密码不是 Token。右上账号名取自本人报告的创建者，可在设置改名。'),
              ('不要公开服务', '双击 EXE 默认允许局域网访问。只给自己用时监听 127.0.0.1；工作台使用 HTTP，不要向公网映射端口。'))),
    Topic('reports', '导入', '添加报告，决定每一行代表什么',
          '一份报告可以有多个场景；一个选中的 Label 是一行，整场结果是另一行。',
          '「报告与场景」以报告卡片和场景勾选项组成待分析的数据。', (
              ('从链接或任务添加', '在「粘贴链接」每行输入一个报告链接、UUID 或数字 caseId，点「解析报告」。带密码的分享链接整条粘贴（含 ?password=）自动解锁。也可在「按任务选择」中筛选后点「添加选中报告」。'),
              ('检查平台和场景', '在左侧切 Android、iOS 或 PC。只分析场景就勾相应 Label；若报告提供整场数据，勾「整场(All)」会另加一行。'),
              ('别把查找当筛选', '「查找报告」只是找到卡片，不改变导出行。要少导几行，取消相应场景，或在结果页使用搜索和行筛选。'))),
    Topic('metrics', '配置', '在参数显示设置中选列',
          '先选同平台的参考报告，再决定 Excel 里真正需要哪些指标。',
          '「参数显示设置」按平台出列，自适应覆盖全平台：PC 用 WorkingSet 内存、按卡 GPU/磁盘列（GTemp0/DiskRead0，显存换算 MB）；Android/iOS/Switch 按官方指标出列，主机/自定义/流量数据自动展开。新字段或新 GPU 架构（NVIDIA/AMD）自动按名字出列，无需样本适配。', (
              ('从参考报告开始', '进入「指标与阈值」→「参数显示设置」，核对当前平台和参考报告，再勾选报告名、场景以及要比较的指标。'),
              ('空值不是零', '参考报告可以帮助选列，但别的报告不一定采到相同指标。空白不表示 CPU、内存或帧率为零。'),
              ('设备与采集方式', '设备型号、设备别名是不同信息。PC 设备型号显示显卡（如 RTX 3060 ×2）、设备显示机器名。移动端有线／无线是推断：采到 Battery 功耗（功率/电流/电压，只有无线能采到）判为无线，否则判为有线；电池温度、电量不算依据，可人工标记。'))),
    Topic('rules', '配置', '用阈值给指标作判定',
          '阈值回答「是否达标」；它与后面用于算差值的版本基线不是同一件事。',
          '阈值规则按指标、范围和比较条件设置。', (
              ('先定指标和方向', '在「阈值规则」选择指标和条件。例如平均 FPS 至少 55：示例中的 60 达标、46 不达标。以上数字仅用于演示。'),
              ('档位优先于平台', '「档位与设备」用来分设备组及设置别名。规则按档位、平台、全部的顺序优先取更具体的配置。'),
              ('留意「未判定」', '没有适用规则或缺少所需数值时，不要把「未判定」当成合格。开启「只看不合格」前，先核对汇总和规则。'))),
    Topic('templates', '配置', '复用模板，还是保存报告集？',
          '模板复用「怎么算、显示哪些列」；报告集复用「这一批报告和基线是谁」。',
          '模板用于复用列与规则，不是本机工作簿的备份。', (
              ('同一套标准重复用', '列、阈值、档位等配置就绪后，可「另存为」命名模板，需要交给同事时使用模板导出。注意模板适用的平台。'),
              ('下次继续比较同一批', '在结果区用「报告集」保存选择以及主基线、设备基线。重新打开时仍须有原报告的权限，它不是报告副本。'),
              ('哪种 JSON？', '「导出模板」保存配置；「备份 JSON」保存工作簿和分析页。拿工作簿备份去导入模板，不能恢复分析公式。'))),
    Topic('results', '查看', '用原表预览快速检查结果',
          '首次使用默认一页 50 行；翻页只改变屏幕所见，不会把默认 Excel 截成这一页。',
          '「原表预览」有独立页码。用行列计数确认整张结果表的范围。', (
              ('先看报表是否齐全', '点「查看结果」。核对平台、场景、总行数和关键列；点击「下一页」或输入页码。工作台记住当前浏览器主动选过的视图和每页行数。'),
              ('复制报告数值', '原表可框选矩形后复制选区，也可复制整表。工作簿中改用工作簿自己的 Ctrl+C；「不带样式复制」只复制显示值和行列。'),
              ('图片和纸张', '「导出 PNG」和「打印」输出原表筛选后的全部行，不含分析页。数据太多无法生成图片时，缩小筛选范围或改用 Excel。'))),
    Topic('filters', '查看', '筛选结果，不误删报告',
          '先核对筛选条件，再决定将筛选后的全部行、当前页还是选区交给同事。',
          '结果筛选作用于原表结果，而不是左侧的报告卡片列表。', (
              ('搜索与按列筛选', '在结果区搜索报告名、设备或场景，或者设置列筛选；需要时勾「只看不合格」。多个条件可能让结果变成 0 行。'),
              ('验证筛选结果', '查看筛选后的行数和将导出的列数，用一个报告名或场景做交叉核对。没有结果时先清除筛选，不必重新导入。'),
              ('保留原报告', '筛选不删除原报告。要忽略结果区筛选，使用「报告导出选项」中的「未筛选全部行」；它不会自动添加其他报告。'))),
    Topic('baseline', '对比', '同设备的差值，要对同设备的基线',
          '先匹配所选设备基线，找不到才用主基线；工作台不会自动替你判断两个场景是否可比。',
          '「多报告对比」查看差异。基线在结果区的「基线与对比」中选择。', (
              ('先确定参照', '选择一行作主基线，或为不同型号分别指定基线。同一型号指定多条时，优先用选择顺序中的第一条。'),
              ('用数字核验方向', '图中 Galaxy S24 的基线为 46 FPS，复测为 49 FPS，提升 3 FPS。不要拿另一台设备的 60 FPS 作比较。只选设备基线时，未匹配的行不比较。'),
              ('导出后追溯', '网页和原表 Excel 使用同一套匹配。即使结果筛选隐藏了基线行，导出仍按原基线；「基线对比」页注明各行实际使用的基线。'))),
    Topic('export', '交付', '导出报告数据：先确认行和列',
          '「导出报告数据」交付原始结果。工作簿中写的公式和新增分析页不走这个出口。',
          '「报告导出选项」显示范围、行列与文件名，确认后点「下载 Excel」。', (
              ('最快的一键下载', '在「原表预览」点「导出报告数据」：取当前平台、已选场景、结果筛选后的全部行和可见数据列，不限于当前页。'),
              ('需要精确的范围', '点「报告导出选项」选当前页、筛选后全部行、未筛选全部行，或先在原表框选再选仅导出选区。核对预览，再下载。'),
              ('打开文件核对', '在下载记录打开 .xlsx，核对行数、场景和关键指标。仅导出选区时不附基线对比页；要带公式请改用工作簿导出。'))),
    Topic('workbook', '交付', '工作簿：编辑公式并保住草稿',
          '工作簿按需加载。它包含当前原表筛选后的全部行，不只是屏幕显示的那一页。',
          '「原始数据」受保护，「分析」可编辑。上方或簿内的工作簿导出都带分析页。', (
              ('在哪里改', '切到「Univer 工作簿」。原始页的数据值受保护；可整列移动报告列，在「分析」写公式、调整格式或新增页。'),
              ('保存和备份', '回原表只会隐藏工作簿。切换报告、筛选或账号时若本机保存失败，原簿保留；可重试、备份草稿 JSON 或留下继续编辑。确定不要草稿才放弃。'),
              ('交付公式', '点「导出工作簿（含分析页）」。导出支持的公式和格式；不支持的转换有提示。遇到错误先备份 JSON，不用原表导出来替代草稿。'))),
    Topic('partial', '交付', '任务导出缺报告时，先看清单',
          '此页仅指网页的「导出本任务」。部分成功时不会悄悄下载一个看似完整的文件。',
          '核对请求、成功、失败数以及缺失原因，再决定是否交付部分结果。', (
              ('报告未全部就绪', '任务筛选后点「导出本任务」。有缺失时，查看失败的报告 ID、账号信息（如有）和原因；此时还没有文件下载。'),
              ('重试或部分导出', '优先重试失败项；成功项在缓存仍有效时复用。若接受缺失，明确选择仅导出成功项，文件会附「缺失清单」工作表。'),
              ('名单改变需再确认', '若确认前任务范围或失败名单改变，必须重新核对。全部失败不生成 Excel；全部恢复则按完整结果正常导出。'))),
    Topic('mcp', '扩展', 'MCP 工具与本地导出是两条路径',
          '右上角的工具用于调用 PerfDog 能力；生成普通报告 Excel 不需要打开它。',
          'MCP 工具按账号调用官方能力。本地模板与官方网页展示模板是不同对象。', (
              ('按问题挑能力', '例如先查报告可用指标，再查询时序或同一账号可访问的报告对比。工具返回的候选原因不是已经证实的因果结论。'),
              ('多账号别混用', '右上角「账号」最多连接 5 个账号。调用前核对来源；能登录不代表有权查看每一份报告。'),
              ('写操作要确认', '创建官方对比／快照、设置或删除官方模板可能修改远端。核对目标、范围和权限后再确认；超时先检查远端，不盲目重复提交。'))),
)

INK = (0.08, 0.14, 0.19)
MUTED = (0.23, 0.31, 0.37)
ACCENT = (0.02, 0.36, 0.42)
PALE = (0.92, 0.96, 0.96)
RULE = (0.80, 0.85, 0.86)
LIGHT = (0.98, 0.985, 0.98)
WHITE = (1, 1, 1)
NAVY = (0.045, 0.15, 0.20)
MINT = (0.49, 0.86, 0.78)
TOTAL = len(TOPICS) + 4
BACKUP_PAGE, FAQ_PAGE = TOTAL - 1, TOTAL


def text(page, x, y, value, size: float = 15, color=INK):
    """统一字体资源、测量和绘制；文字始终是真文本，不把中文烧进截图。"""
    width = FONT.text_length(value, fontsize=1) * size
    if x < 0 or x + width > W - 8 or y > H - 10:
        raise ValueError('文字越界：' + value)
    page.insert_text((x, y), value, fontsize=size, fontname=RESOURCE, color=color)


def rule(page, x0, y, x1, color=RULE):
    page.draw_line((x0, y), (x1, y), color=color, width=0.8)


def fill(page, rect, color):
    page.draw_rect(fitz.Rect(rect), color=None, fill=color)


def wrap(value, size, width):
    """中文逐字、英文保留词边界；收尾标点随前字，不让整行从逗号开始。"""
    tokens = re.findall(r'[A-Za-z0-9][A-Za-z0-9_+./:%\\=@-]*|\s+|.', value)
    grouped = []
    for t in tokens:
        if t in '，。、；：！？）」》’”' and grouped:
            grouped[-1] += t
        else:
            grouped.append(t)
    lines, current = [], ''
    for t in grouped:
        if FONT.text_length(current + t, fontsize=size) > width and current.strip():
            lines.append(current.rstrip()); current = ''
        if t.strip() or current:
            current += t
        if FONT.text_length(current, fontsize=size) > width + 0.1:
            raise ValueError('不可断行的文字过长：' + current)
    if current.strip():
        lines.append(current.rstrip())
    return lines


def para(page, x, y, value, width, size: float = 15, leading: float = 24, color=MUTED):
    for line in wrap(value, size, width):
        text(page, x, y, line, size, color); y += leading
    return y


def sheet(doc, number, section):
    p = doc.new_page(width=W, height=H)
    p.insert_font(fontname=RESOURCE, fontbuffer=FONT_BUFFER)
    if number != 1:
        rule(p, 38, 46, W - 38)
        text(p, 38, 33, 'PerfCompass   /   工作台操作手册', 13, ACCENT)
        text(p, 873, 33, 'USER GUIDE     /     ' + section, 12, MUTED)
        rule(p, 38, H - 42, W - 38)
        text(p, 38, H - 20, 'PERFCOMPASS     /     产品使用说明', 11, MUTED)
        text(p, W - 100, H - 20, f'{number:02d}   /   {TOTAL:02d}', 12, MUTED)
    return p


def cover(doc):
    p = sheet(doc, 1, '')
    fill(p, p.rect, NAVY)
    text(p, 56, 64, 'PERFCOMPASS', 22, WHITE)
    text(p, 743, 63, '产品使用说明    /    USER GUIDE', 17, MINT)
    rule(p, 56, 90, 1024, (0.29, 0.46, 0.48))
    text(p, 56, 181, 'PerfDog 性能报告工作台', 28, MINT)
    text(p, 52, 293, '从报告到 Excel', 84, WHITE)
    text(p, 58, 363, '把多份报告按场景排成一张表，', 27, WHITE)
    text(p, 58, 405, '再决定交付原始结果，还是带公式的工作簿。', 27, WHITE)
    rule(p, 56, 484, 1024, (0.29, 0.46, 0.48))
    for i, (title, detail) in enumerate((('确定范围', '选平台、报告与场景。'), ('核对口径', '看指标、阈值和设备基线。'), ('选择交付物', '报告数据或含分析页的工作簿。'))):
        x = 57 + i * 325
        text(p, x, 529, '0' + str(i + 1), 15, MINT)
        text(p, x, 570, title, 27, WHITE)
        text(p, x, 607, detail, 17, WHITE)
    text(p, 57, 683, '本册使用离线合成报告演示，不含真实账号或业务数据。', 14, MINT)


def contents(doc):
    p = sheet(doc, 2, '导航')
    text(p, 38, 111, '按你要做的事查阅', 41)
    text(p, 40, 153, '第一次使用，从左上开始；只想交付 Excel，可以直接看「导出报告数据」或「工作簿」。', 18, MUTED)
    toc = [(t.title, i + 3) for i, t in enumerate(TOPICS)] + [('备份、分享与迁移', BACKUP_PAGE), ('遇到问题，从哪里查', FAQ_PAGE)]
    links = []
    for i, (title, dest) in enumerate(toc):
        col, row = divmod(i, 7); x, y = 39 + col * 520, 205 + row * 56
        rule(p, x, y + 28, x + 476)
        text(p, x + 4, y + 9, f'{dest:02d}', 17, ACCENT)
        text(p, x + 51, y + 9, title, 17.5)
        links.append((fitz.Rect(x, y - 16, x + 476, y + 26), dest - 1))
    text(p, 40, 645, '点击目录可跳页；也可使用 PDF 阅读器的书签。每张截图均可放大查看。', 14, MUTED)
    return links


def image_data(path):
    # 直接交给 PDF 编码器嵌入原图。像素保留，截图的 UI 小字放大后仍可读。
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'缺少公开截图，或路径是符号链接：{path}')
    raw = path.read_bytes()
    if not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) < 24 or raw[12:16] != b'IHDR':
        raise ValueError(f'不是 PNG：{path.name}')
    width, height = struct.unpack('>II', raw[16:24])
    # 宽而矮的工具栏是完整的真实 UI，不是缩略图。仍要求足以阅读的横向像素；
    # 对一般面板则保留原有的双边分辨率门槛。
    if (min(width, height) < 320 and not (width >= 640 and height >= 72 and width >= 3.2 * height)):
        raise ValueError(f'截图分辨率过小：{path.name}')
    return raw, width, height


def topic_page(doc, number, t, image):
    p = sheet(doc, number, t.group)
    text(p, 38, 107, t.title, 36)
    text(p, 40, 145, t.intro, 17, MUTED)
    raw, iw, ih = image
    if iw / ih >= 3.2:
        # 原样嵌入宽横条，用整页宽度展示小字；三步说明横排在图下，不把一条栏挤进高空框。
        w = min(W - 80, 260 * iw / ih); h = w * ih / iw
        left = (W - w) / 2
        img = fitz.Rect(left, 170, left + w, 170 + h)
        p.insert_image(img, stream=raw); p.draw_rect(img, color=RULE, width=0.7)
        text(p, 40, img.y1 + 24, f'FIG. {number - 2:02d}', 13, ACCENT)
        para(p, 108, img.y1 + 24, t.caption, w - 69, size=14, leading=19)
        y = max(365, img.y1 + 63)
        for i, (head, body) in enumerate(t.steps):
            x = 40 + i * 340
            rule(p, x, y, x + 316); text(p, x, y + 27, f'0{i + 1}', 13, ACCENT)
            text(p, x + 32, y + 27, head, 17)
            if para(p, x, y + 60, body, 315, size=14.5, leading=20) - 20 > 650:
                raise ValueError('横幅操作栏超出版心：' + t.scene)
        if t.scene == 'overview':
            text(p, 40, 660, r"PowerShell    & '.\PerfDog报告导出.exe' --host 127.0.0.1", 15)
        return
    x0, y0, x1, y1 = 38, 173, 744, 593
    fill(p, (x0, y0, x1, y1), LIGHT)
    scale = min((x1 - x0 - 2) / iw, (y1 - y0 - 2) / ih)
    w, h = iw * scale, ih * scale
    left, top = (x0 + x1 - w) / 2, (y0 + y1 - h) / 2
    box = fitz.Rect(left, top, left + w, top + h)
    p.insert_image(box, stream=raw); p.draw_rect(box, color=RULE, width=0.7)
    text(p, x0, 618, f'FIG. {number - 2:02d}', 13, ACCENT)
    para(p, x0 + 68, 618, t.caption, x1 - x0 - 68, size=14, leading=19)
    if t.scene == 'overview':
        text(p, 40, 657, r"PowerShell    & '.\PerfDog报告导出.exe' --host 127.0.0.1", 15)
    y = 186
    for i, (head, body) in enumerate(t.steps, 1):
        rule(p, 772, y - 12, 1042)
        text(p, 772, y + 11, f'0{i}', 13, ACCENT)
        text(p, 803, y + 11, head, 17)
        y = para(p, 773, y + 41, body, 267, size=14.5, leading=21.5) + 19
    if y - 20 > 674:
        raise ValueError(f'操作栏超出版心，请精简 {t.scene} 正文')


def reference(doc, number, title, sub, blocks):
    p = sheet(doc, number, '速查')
    text(p, 38, 111, title, 40); text(p, 40, 151, sub, 17, MUTED)
    for index, (head, body, hint) in enumerate(blocks, 1):
        col, row = (index - 1) % 2, (index - 1) // 2
        x, y = 40 + col * 520, 189 + row * 227
        rule(p, x, y, x + 478)
        text(p, x, y + 36, f'0{index}  /', 16, ACCENT); text(p, x + 52, y + 36, head, 23)
        end = para(p, x + 1, y + 73, body, 473, leading=24)
        end = para(p, x + 1, end + 12, hint, 473, size=14, leading=21, color=ACCENT)
        if end > y + 215:
            raise ValueError('附录文字超出版心：' + head)


def build(output, images_dir=IMAGES):
    images = {t.scene: image_data(images_dir / (t.scene + '.png')) for t in TOPICS}
    with fitz.open() as doc:
        cover(doc); links = contents(doc)
        for number, t in enumerate(TOPICS, 3):
            topic_page(doc, number, t, images[t.scene])
        reference(doc, BACKUP_PAGE, '备份、分享与迁移', '关键是认清数据放在哪里：浏览器、服务的数据目录，还是已下载的文件。', (
            ('浏览器里的工作簿', '分析页在当前浏览器、站点和工作区保存。清站点数据或更换电脑、浏览器、端口前，先在工作簿工具栏「备份 JSON」。', '恢复时先打开相同的报告、模板和原始行列，再用「恢复 JSON」。'),
            ('服务端的配置', '个人设置、模板、报告集、快照存放在服务端 data/。源码启动时在项目根目录，EXE 启动时通常在 EXE 同级，可通过 PERFDOG_DATA_DIR 更改。', '迁移前停止服务再备份；这份备份不含浏览器中的分析工作簿。'),
            ('发出去的是什么', 'Excel、PNG 和本地快照可能含报告名、原始数值与链接。分享快照是只读网页，不是 Excel；持链接者可能无需 PerfDog 账号即可查看。', '分享前确认受众、密码和有效期；访问快照需要服务保持运行。'),
            ('网络与账号边界', '局域网同事访问的是服务机地址，不是他们自己的 127.0.0.1。普通工作台不应暴露在不可信网络；不要复制浏览器配置或借用他人的 Token。', '不要将凭据、真实业务截图、报告或 data/ 放入公开仓库。')))
        reference(doc, FAQ_PAGE, '遇到问题，从哪里查', '先定位是访问、选择、导出范围，还是工作簿保存的问题。', (
            ('登录或报告打不开', '用本人账号在 PerfDog 网页确认能否打开同一报告。再核对 Token、网络以及加密分享所需的独立密码。源码演示服务不接受真实账号。', '本机网页打不开：检查控制台和本次实际端口，别沿用旧书签。'),
            ('结果是零行或空值', '确认平台、场景和整场开关；清除结果筛选与「只看不合格」。同一指标始终为空时，检查原报告是否采到它。', '示例只选「冷启动」「商店漫游」两行时，平均 FPS 应为 60、46。'),
            ('Excel 行数或公式不对', '查「报告导出选项」中预览的行列数。想导本页必须选当前页；想导公式和分析页必须选工作簿导出。任务导出另请核对有无缺失清单。', '核对下载文件而不是只看下载提示；再次交付前检查具体单元格。'),
            ('每周重复导同一批', '可从网页导出模板，在 CLI 批处理时使用同平台模板。用 python perfdog_export.py --help 或 --list-metrics 查看本版本支持的参数。', '完整命令、离线两报告演示、构建和数据保护说明见仓库 README。')))
        # 必须等所有目标页都建立后再插入内部链接；页码展示为一基，PDF 链接使用零基。
        for rect, dest in links:
            doc[1].insert_link({'kind': fitz.LINK_GOTO, 'from': rect, 'page': dest})
        outline = [[1, 'PerfCompass 工作台操作手册', 1], [1, '目录', 2]]
        outline += [[1, t.title, i + 3] for i, t in enumerate(TOPICS)]
        outline += [[1, '备份、分享与迁移', BACKUP_PAGE], [1, '遇到问题，从哪里查', FAQ_PAGE]]
        doc.set_toc(outline)
        doc.set_metadata({'title': 'PerfCompass · PerfDog 性能报告工作台使用说明', 'author': 'PerfCompass 项目',
                          'subject': '报告、基线、分页、Excel、工作簿草稿与批量导出', 'creator': 'PerfCompass 用户手册生成器'})
        doc.subset_fonts()
        output = output.resolve(); output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix='.pdf', dir=output.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            doc.save(pending, garbage=4, deflate=True, no_new_id=True)
            with fitz.open(pending) as check:
                destinations = [link.get('page') for link in check[1].get_links() if link['kind'] == fitz.LINK_GOTO]
                if len(check) != TOTAL or check.get_toc() != outline or destinations != list(range(2, TOTAL)):
                    raise ValueError('页数、书签或目录链接不完整')
                for i, t in enumerate(TOPICS, 2):
                    if t.title not in check[i].get_text() or len(check[i].get_images()) != 1:
                        raise ValueError('正文／截图校验失败：' + t.scene)
            os.replace(pending, output)
        finally:
            if pending.exists():
                pending.unlink()
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'build/docs/manual.pdf', help='新 PDF 的输出路径')
    args = parser.parse_args()
    print(f'{build(args.output)}  ({TOTAL} 页，{len(TOPICS)} 幅实图)')
