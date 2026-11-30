"""区分本版本发布的图文手册与工作目录中同名的旧 PDF，仅依赖标准库。"""
import hashlib
from pathlib import Path
from typing import List, Optional, Tuple


def published_pdf(root: Path) -> Optional[Path]:
    """只有与本次发行摘要相符的 PDF 才是正式手册；摘要用于版本配对，不是签名。"""
    pdf = root / 'static' / 'docs' / 'manual.pdf'
    marker = pdf.with_suffix('.pdf.sha256')
    if not marker.is_file() or not pdf.is_file():
        return None
    try:
        with marker.open('rb') as fh:
            expected = fh.read(67).strip()  # SHA-256 为 64 个十六进制字符；兼容 LF/CRLF。
            if len(expected) != 64 or fh.read(1):
                return None
        digest = hashlib.sha256()
        with pdf.open('rb') as fh:
            for chunk in iter(lambda: fh.read(256 * 1024), b''):
                digest.update(chunk)
        return pdf if digest.hexdigest().encode('ascii') == expected else None
    except OSError:
        return None  # 精简、损坏或正在更新的本地分发仍可显示根目录文字指南。


def packaged_data(root: Path) -> List[Tuple[str, str]]:
    """返回 PyInstaller datas，明确排除 static/docs 目录中没有审核的历史资料。"""
    static = root / 'static'
    entries = [(str(root / 'README.md'), '.')]
    for item in sorted(static.iterdir()):
        if item.name != 'docs':
            entries.append((str(item), 'static/' + item.name if item.is_dir() else 'static'))

    pdf = published_pdf(root)
    marker = static / 'docs' / 'manual.pdf.sha256'
    if pdf is not None:
        entries.extend((str(path), 'static/docs') for path in (pdf, marker))
    elif marker.exists():
        # 已有发行记录却不匹配时，构建必须显式失败；仅有旧 PDF 的机器仍可制作文字版。
        raise ValueError('图文手册与发行摘要不符：请核对 static/docs/manual.pdf 和 manual.pdf.sha256')
    return entries
