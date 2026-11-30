"""验收候选图文手册：比对嵌入图片、目录和文字，并输出逐页渲染的验收拼图。"""
import argparse
from pathlib import Path
import re

import fitz
from PIL import Image, ImageDraw, ImageOps

from build_user_guide import IMAGES, ROOT, TOPICS, TOTAL


def contact_sheets(pictures, folder, prefix, cell, columns, per_sheet):
    """不将验收缩略图混入发布的原尺寸截图。"""
    width, height = cell
    for start in range(0, len(pictures), per_sheet):
        group = pictures[start:start + per_sheet]
        canvas = Image.new('RGB', (columns * width, ((len(group)+columns-1)//columns)*height), '#dce3e8')
        draw = ImageDraw.Draw(canvas)
        for i, (label, img) in enumerate(group):
            x, y = i % columns * width, i // columns * height
            thumb = ImageOps.contain(img, (width-12, height-29))
            canvas.paste(thumb, (x+5, y+21)); draw.text((x+6,y+3),label,fill='#172e38')
        canvas.save(folder / f'{prefix}-{start//per_sheet+1:02}.png')


def verify(pdf, previews):
    previews.mkdir(parents=True,exist_ok=True)
    gallery = sorted(IMAGES.glob('*.png'))
    guide = (ROOT/'docs/guide/README.md').read_text(encoding='utf-8-sig')
    linked = set(re.findall(r'\]\(images/([\w-]+\.png)\)',guide))
    if linked != {p.name for p in gallery}:
        raise ValueError(f'截图索引与文件不一致：{linked ^ {p.name for p in gallery}}')
    pictures=[]
    for path in gallery:
        with Image.open(path) as im:
            pictures.append((path.stem,ImageOps.contain(im.convert('RGB'),(770,500))))
    contact_sheets(pictures,previews,'screens',(480,290),3,9)

    with fitz.open(pdf) as doc:
        if len(doc)!=TOTAL or [row[2] for row in doc.get_toc()]!=list(range(1,TOTAL+1)):
            raise ValueError('PDF 页码或书签异常')
        if sorted(link.get('page',-1) for link in doc[1].get_links())!=list(range(2,TOTAL)):
            raise ValueError('目录未逐一链接到正确页码')
        pages=[]
        for i,page in enumerate(doc):
            if not re.search('[\u4e00-\u9fff]',page.get_text()):
                raise ValueError(f'第 {i+1} 页没有可检索中文')
            if 2 <= i < len(TOPICS)+2:
                topic = TOPICS[i-2]
                images = page.get_images()
                if len(images)!=1 or topic.title not in page.get_text():
                    raise ValueError(f'题图不符：{topic.scene}')
                embedded = fitz.Pixmap(doc, images[0][0]); source = fitz.Pixmap(IMAGES/f'{topic.scene}.png')
                if embedded.digest != source.digest:
                    raise ValueError(f'PDF 嵌入的像素不是当前图库的原图：{topic.scene}')
            pix = page.get_pixmap(matrix=fitz.Matrix(0.8,0.8),alpha=False)
            pages.append((f'{i+1:02d} / {TOTAL}', Image.frombytes('RGB',(pix.width,pix.height),pix.samples)))
        contact_sheets(pages,previews,'pages',(620,431),2,4)
    print(f'{len(gallery)} 张索引图，{TOTAL} 页，{len(TOPICS)} 幅 PDF 插图逐像素匹配；验收渲染：{previews}')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf',type=Path,default=ROOT/'static/docs/manual.pdf')
    parser.add_argument('--previews',type=Path,default=ROOT/'build/docs/verify')
    args=parser.parse_args(); verify(args.pdf,args.previews)
