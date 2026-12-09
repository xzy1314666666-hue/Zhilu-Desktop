"""生成项目自绘的指路罗盘 ICO。"""

from pathlib import Path

from PIL import Image, ImageDraw


def main():
    icon = Image.new('RGBA', (256, 256))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((9, 9, 246, 246), radius=50, fill='#182737',
                           outline='#c0d6e5', width=7)
    draw.ellipse((48, 48, 208, 208), outline='#7e9bab', width=6)
    for start, end in (((128, 57), (128, 69)), ((128, 187), (128, 199)),
                       ((57, 128), (69, 128)), ((187, 128), (199, 128))):
        draw.line((start, end), fill='#c0d6e5', width=5)
    draw.polygon(((177, 79), (146, 144), (111, 110)), fill='#eaf7ff')
    draw.polygon(((79, 177), (146, 144), (111, 110)), fill='#91caee')
    draw.ellipse((120, 120, 136, 136), fill='#182737')
    assets = Path(__file__).resolve().parents[1] / 'apps/sample/zhilu_sample/assets'
    icon.save(assets / 'zhilu.ico', sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])


if __name__ == '__main__':
    main()
