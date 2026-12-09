"""本轮提问选用的资料；截图只在内存里裁剪。"""
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from PIL import Image, ImageOps
from PIL.ImageQt import fromqimage
from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QDialog, QRubberBand

from .attach import IMAGE_EXTS


TEXT_EXTS = {'.txt', '.md', '.csv', '.log', '.json'}
FORMATS = IMAGE_EXTS | TEXT_EXTS | {'.pdf', '.docx'}
WORD_NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}


class RegionPicker(QDialog):
    """等用户选择主屏或选区，关闭后再由调用方抓取画面。"""
    def __init__(self, screen):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle('指路 · 截取画面')
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.start_point = None
        self.region = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(16, 24, 34, 36))
        p.setPen(QColor('white'))
        p.setBrush(QColor(32, 49, 61, 240))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(12, 12, 304, 36, 8, 8)
        p.setPen(QColor('white'))
        p.drawText(24, 35, '左键截主屏   ·   右键拖动框选   ·   Esc 取消')

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.start_point = event.position().toPoint()
            self.band.setGeometry(QRect(self.start_point, QSize()))
            self.band.show()

    def mouseMoveEvent(self, event):
        if self.start_point is not None:
            self.band.setGeometry(self._selection_rect(event.position()))

    def _selection_rect(self, point):
        return QRectF(QPointF(self.start_point), point).normalized().toAlignedRect().intersected(self.rect())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.start_point is None:
            self.accept()
            return
        if self.start_point is None or event.button() != Qt.MouseButton.RightButton:
            return
        rect = self._selection_rect(event.position())
        self.start_point = None
        self.band.hide()
        if rect.width() < 3 or rect.height() < 3:
            return
        self.region = rect
        self.accept()

    def capture(self, screen):
        image = screen.grabWindow(0)
        if image.isNull() or self.region is None:
            return image
        x, y, width, height = self.region.getRect()
        scale = image.devicePixelRatio()
        left, top = round(x * scale), round(y * scale)
        right, bottom = round((x + width) * scale), round((y + height) * scale)
        return image.copy(QRect(left, top, right - left, bottom - top))


def read_materials(paths, region, checkpoint):
    images, labels, texts = [], [], []
    if region is not None:
        images.append(fromqimage(region).convert('RGB'))
        labels.append('用户主动截取的画面')
    for name in paths:
        checkpoint()
        path = Path(name)
        suffix = path.suffix.lower()
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError(f'{path.name} 超过 32 MB，请提取需要的部分。')
        if suffix in IMAGE_EXTS:
            with Image.open(path) as im:
                im.thumbnail((2400, 2400))
                images.append(ImageOps.exif_transpose(im).convert('RGB'))
            labels.append(path.name)
        elif suffix == '.pdf':
            from PyQt6.QtPdf import QPdfDocument
            doc = QPdfDocument(None)
            if doc.load(str(path)) != QPdfDocument.Error.None_ or not doc.pageCount():
                raise ValueError(f'无法打开 {path.name}，请检查文件或密码。')
            if doc.pageCount() > 12:
                raise ValueError('请先选取所需的 PDF 页面，每次最多读取 12 页。')
            for page in range(doc.pageCount()):
                checkpoint()
                size = doc.pagePointSize(page).toSize().scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio)
                image = doc.render(page, size)
                if image.isNull():
                    raise ValueError(f'{path.name} 第 {page+1} 页读取失败。')
                images.append(fromqimage(image).convert('RGB'))
                labels.append(f'{path.name} 第 {page+1} 页')
        elif suffix == '.docx':
            with ZipFile(path) as archive, archive.open('word/document.xml') as xml:
                data = xml.read(4 * 1024 * 1024 + 1)
                if len(data) > 4 * 1024 * 1024:
                    raise ValueError(f'{path.name} 内容过长，请提取需要的部分。')
            doc = ElementTree.fromstring(data)
            parts = [''.join(t.text or '' for t in p.findall('.//w:t', WORD_NS))
                     for p in doc.findall('.//w:body//w:p', WORD_NS)]
            texts.append((path.name, '\n'.join(parts)))
        elif suffix in TEXT_EXTS:
            raw = path.read_bytes()
            try:
                content = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                content = raw.decode('gb18030')
            texts.append((path.name, content))
        else:
            raise ValueError(f'暂不支持 {suffix} 文件。')
    if sum(len(body) for _, body in texts) > 90000:
        raise ValueError('文字资料过长，请选取与问题有关的部分再发送。')
    if len(images) > 12:
        raise ValueError('图片与 PDF 页面合计最多 12 张，请移除部分资料。')
    if not images and not any(body.strip() for _, body in texts):
        raise ValueError('选中的资料没有可读取的文字或图片。')
    return images, labels, '\n'.join(f'【{name}】\n{body}' for name, body in texts)
