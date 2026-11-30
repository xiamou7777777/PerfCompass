"""同步仍留在本机的旧版手册入口。默认只比较；加 --apply 才备份并替换。"""
import argparse
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from typing import Dict, Optional


ROOT = Path(__file__).resolve().parents[1]
BACKUPS = Path('release-studio/guide-history')
HTML = Path('docs/manual/manual.html')
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'

# 左边始终是旧文件名，右边是经过审阅的新场景。不能按相似文件名猜测、也不遍历旧目录。
ROOT_ALIASES = {
    'main': 'features', 'platforms': 'platforms', 'search': 'search', 'task': 'task',
    'params': 'metrics', 'params-ios': 'ios', 'rules': 'rules', 'tiers': 'tiers',
    'templates': 'templates', 'columns': 'columns', 'selection': 'selection',
}
MANUAL_ALIASES = {
    '01-overview': 'import', '02-task': 'task', '03-template': 'template',
    '04-params-android': 'metrics', '05-rules': 'rules', '06-tiers': 'tiers',
    '07-results': 'results', '08-search': 'search', '09-columns': 'columns',
    '10-selection': 'selection', '11-templates': 'templates', '12-params-ios': 'ios',
    '13-topbar': 'topbar', '14-filters': 'task-filters', '15-features': 'features',
    '16-connections': 'connections', '16-permanent-snapshot': 'snapshot-expiry',
    '17-format': 'format', '17b-format-table': 'format-table',
    '18-device-fields': 'device-fields', '18b-device-params': 'device-params',
    '19-univer': 'workbook', '20-plain-copy': 'workbook-tools', '21-column-move': 'column-guide',
}
LANDING = '''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PerfCompass · 新版图文手册</title>
<style>body{max-width:42rem;margin:10vh auto;padding:0 1.25rem;font:18px/1.75 system-ui,sans-serif;color:#142e38}h1{line-height:1.2}a{color:#006b76}</style>
<main><h1>PerfCompass 图文手册</h1><p>这是旧手册地址。请从下面打开与当前工作台一起维护的离线说明。</p>
<ul><li><a href="../../static/docs/manual.pdf">打开新版 PDF 操作手册</a></li>
<li><a href="../guide/README.md">查看新版截图索引</a>，或直接打开<a href="../guide/images/results.png">原表预览</a>、
<a href="../guide/images/export.png">导出选项</a>、<a href="../guide/images/workbook.png">工作簿</a>截图。</li></ul>
<p>图片仅使用合成演示数据。此入口不再展示历史截图或旧功能说明。</p></main></html>
'''.encode('utf-8')


def checked_path(relative):
    """拒绝任何路径分量上的符号链接或 Windows 重解析点，避免把写入送到工作区外。"""
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError(f'路径超出工作区：{relative}')
    path = ROOT
    for part in relative.parts:
        path = path / part
        if not os.path.lexists(path):
            continue
        attrs = path.lstat()
        if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, 'st_file_attributes', 0) & 0x400:
            raise ValueError(f'拒绝链接或重解析点：{relative}')
    path.resolve().relative_to(ROOT)
    return path


def read_file(path):
    if not stat.S_ISREG(path.lstat().st_mode) or path.lstat().st_nlink > 1:
        raise ValueError(f'拒绝非普通文件或多重硬链接：{path.relative_to(ROOT)}')
    return path.read_bytes()


def digest(data):
    return hashlib.sha256(data).digest()


def make_plan():
    aliases: Dict[Path, Optional[str]] = {Path(folder) / (name + '.png'): scene for folder, mapping in
               [('docs', ROOT_ALIASES), ('docs/manual', MANUAL_ALIASES)] for name, scene in mapping.items()}
    aliases[HTML] = None
    changes, missing, unchanged = [], 0, 0
    for target, scene in aliases.items():
        path = checked_path(target)
        if not path.exists():
            missing += 1
            continue  # 从未存在的历史路径不应在干净 clone 中被补造。
        old = read_file(path)
        new = LANDING if scene is None else read_file(checked_path(Path('docs/guide/images') / (scene + '.png')))
        if scene and not (old.startswith(PNG_SIGNATURE) and new.startswith(PNG_SIGNATURE)):
            raise ValueError(f'文件不是预期的 PNG，停止：{target}')
        if digest(old) == digest(new):
            unchanged += 1
        else:
            changes.append((target, old, new))
            print(f'{target.as_posix()} <- {scene + ".png" if scene else "新版离线入口"}')
    return changes, missing, unchanged


def require_ignored(paths):
    # 兼容资料与备份均不发布。若项目改为跟踪任一目标，让维护者显式处理，不批量覆盖。
    names = {path.as_posix() for path in paths}
    blob = b''.join(name.encode('utf-8') + b'\0' for name in sorted(names))
    checked = subprocess.run(['git', 'check-ignore', '--stdin', '-z'], input=blob,
                             cwd=ROOT, stdout=subprocess.PIPE, check=False)
    found = {item.decode('utf-8') for item in checked.stdout.split(b'\0') if item}
    if checked.returncode != 0 or found != names:
        raise ValueError('Git 未确认全部目标都被忽略；未执行覆盖。')


def apply(changes):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive = BACKUPS / stamp
    require_ignored([p for p, _, _ in changes] + [archive / p for p, _, _ in changes])
    checked_path(archive).mkdir(parents=True, exist_ok=False)
    # 先完整保留所有旧文件和它们在仓库内的路径，逐一读回；备份全部成功之前不替换任何文件。
    for name, old, _ in changes:
        if digest(read_file(checked_path(name))) != digest(old):
            raise ValueError(f'目标已被并发修改：{name}')
        backup = checked_path(archive / name)
        backup.parent.mkdir(parents=True, exist_ok=True)
        with backup.open('xb') as stream:
            stream.write(old)
        if digest(read_file(backup)) != digest(old):
            raise IOError(f'备份读回失败：{name}')
    print('原件已逐份验证：' + archive.as_posix(), flush=True)

    staged = []
    try:
        for name, _, new in changes:
            path = checked_path(name)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.guide-sync-', suffix='.tmp', delete=False) as stream:
                stage = Path(stream.name)
                staged.append(stage)
                stream.write(new)
            if digest(read_file(stage)) != digest(new):
                raise IOError(f'候选副本读回失败：{name}')
        for (name, old, new), stage in zip(changes, staged):
            path = checked_path(name)
            if digest(read_file(path)) != digest(old):
                raise ValueError(f'目标在替换前被修改，停止；已完成文件的旧版见上述备份：{name}')
            os.replace(stage, path)  # 同一目录内原子替换单个文件；旧内容已完整归档。
            if digest(read_file(path)) != digest(new):
                raise IOError(f'替换后指纹不匹配：{name}')
    finally:
        for stage in staged:
            if stage.exists():
                stage.unlink()  # 只清理本次临时文件，不枚举、不删除其他资料。


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='确认本机旧入口属于上述白名单后，备份并替换')
    args = parser.parse_args()
    changes, missing, unchanged = make_plan()
    if args.apply and changes:
        apply(changes)
    print(f'{"已同步" if args.apply else "仅预览，待同步"} {len(changes)}；已一致 {unchanged}；原本不存在 {missing}（不创建）。')


if __name__ == '__main__':
    main()
