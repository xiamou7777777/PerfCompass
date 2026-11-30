"""将工作台自己提供的无凭据、只读文档场景输出为 PNG；不连接用户的浏览器。"""
import argparse
import io
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from PIL import Image, ImageStat
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCENES = ('overview', 'reports', 'metrics', 'rules', 'templates', 'results',
                  'filters', 'baseline', 'export', 'workbook', 'partial', 'mcp',
                  'import', 'task', 'connections', 'template', 'ios', 'tiers', 'pagination',
                  'columns', 'selection', 'format', 'topbar', 'device-fields', 'device-params',
                  'format-table', 'features', 'search', 'task-filters', 'platforms',
                  'snapshot-expiry', 'workbook-tools', 'column-guide')


def browser_executable(chromium, configured):
    """只使用已安装的无头排版引擎；不下载安装浏览器，不读取已有用户配置。"""
    paths = [Path(configured)] if configured else [Path(chromium.executable_path)]
    if not configured:
        for env in ('ProgramFiles(x86)', 'ProgramW6432', 'ProgramFiles'):
            if env in os.environ:
                paths.extend(Path(os.environ[env]) / suffix for suffix in
                             ('Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe'))
    for path in paths:
        if path.is_file():
            return str(path)
    raise SystemExit('未找到可用的 Chromium；请用 --browser 指定已安装的浏览器可执行文件。')


def render(chromium, origin, scene, output):
    # 每个图都是独立的干净上下文。仅渲染开发夹具明确标出的区域；没有鼠标、键盘、
    # 点击、登录、真实账号或业务写入。既不读取旧截图，也不访问任何桌面标签页。
    context = chromium.new_context(viewport={'width': 1440, 'height': 960}, device_scale_factor=1.5,
                                   locale='zh-CN', color_scheme='light', reduced_motion='reduce',
                                   service_workers='block')
    try:
        page = context.new_page()

        def local_only(route):
            parts = urlsplit(route.request.url)
            if parts.scheme in ('data', 'blob') or f'{parts.scheme}://{parts.netloc}' == origin:
                route.continue_()
            else:
                route.abort()

        context.route('**/*', local_only)
        response = page.goto(f'{origin}/fixture/manual/{scene}', wait_until='domcontentloaded', timeout=30000)
        if not response or response.status != 200:
            raise ValueError(f'{scene}: 请先启动 --manual 合成夹具；HTTP {response and response.status}')
        page.wait_for_selector('html[data-manual-status="ready"],html[data-manual-status="error"]', state='attached', timeout=40000)
        if page.locator('html').get_attribute('data-manual-status') != 'ready':
            raise ValueError(f'{scene}: 场景未就绪：{page.locator("html").get_attribute("data-manual-error")}')
        # 工作簿工具条位于同源 iframe。只查本次合成页面及它加载的本机子文档，
        # 不以扩大取图范围代替短小的真实控件（例如快照有效期下拉框）。
        figures = []
        for frame in page.frames:
            if frame.url.startswith(origin + '/'):
                figures.extend(frame.locator(f'[data-manual-figure="{scene}"]').all())
        if len(figures) != 1 or not figures[0].is_visible():
            raise ValueError(f'{scene}: 没有唯一、可见的正式出图区域')
        figure = figures[0]
        if figure.locator('input[type=password],[autocomplete=current-password],[autocomplete=new-password]').count():
            raise ValueError(f'{scene}: 区域含凭据输入控件，拒绝生成')
        # 一个展开的列表不应变成几万像素长的图；这也能及时发现选错了页面外层。
        box = figure.bounding_box()
        min_height = 16 if scene == 'column-guide' else (24 if scene in ('snapshot-expiry','workbook-tools','pagination','platforms','topbar') else 50)
        if not box or not (150 <= box['width'] <= 1650 and min_height <= box['height'] <= 1750):
            raise ValueError(f'{scene}: 出图区域尺寸异常 {box}')
        page.evaluate('document.fonts.ready.then(()=>true)')
        png = figure.screenshot(animations='disabled', timeout=25000, type='png')
        with Image.open(io.BytesIO(png)) as im:
            im.load()
            if max(ImageStat.Stat(im.convert('RGB')).stddev) < 4:
                raise ValueError(f'{scene}: 图像几乎为空白')
            print(f'{scene}: {im.width} x {im.height} px', flush=True)
        output.write_bytes(png)
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8898, help='仅接受本机回环测试夹具的端口')
    parser.add_argument('--browser', help='可选：已安装的 Chromium / Edge 可执行文件')
    parser.add_argument('--output-dir', type=Path, default=ROOT/'docs/guide/images')
    parser.add_argument('scenes', nargs='*', help='只生成指定合成场景；默认生成整套手册配图')
    args = parser.parse_args()
    scenes = args.scenes or DEFAULT_SCENES
    if not 1 <= args.port <= 65535 or not all(re.fullmatch(r'[a-z][a-z0-9-]{0,39}', name) for name in scenes):
        parser.error('端口或场景名无效')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    # 整批先写临时副本；任何一张失败均不覆盖已有的一套正式图片。
    with TemporaryDirectory(dir=args.output_dir) as tmp, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_executable(driver.chromium,args.browser),
                                         headless=True, chromium_sandbox=True)
        try:
            for name in scenes:
                render(browser, f'http://127.0.0.1:{args.port}', name, Path(tmp)/f'{name}.png')
        finally:
            browser.close()
        for name in scenes:
            (Path(tmp)/f'{name}.png').replace(args.output_dir/f'{name}.png')


if __name__ == '__main__':
    main()
