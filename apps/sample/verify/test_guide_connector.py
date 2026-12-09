"""连接线几何和生命周期；不采集画面、不注入桌面输入。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PyQt6.QtWidgets import QApplication
from zhilu_sample.guide_connector import connector_path
from zhilu_sample.inline_guide import InlineGuide, place_card


class GuideConnectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_curve_never_crosses_card_text_or_target_in_four_directions(self):
        target=QRectF(500,300,80,40)
        for card in (QRectF(640,180,300,220),QRectF(120,180,300,220),
                     QRectF(380,420,300,220),QRectF(380,20,300,220)):
            path,head,start=connector_path(card,target)
            for i in range(101):
                point=path.pointAtPercent(i/100)
                self.assertFalse(card.contains(point))
                self.assertFalse(target.contains(point))
            self.assertFalse(target.contains(head.currentPosition()))

    def test_overlap_and_tiny_gap_do_not_draw_over_user_content(self):
        self.assertIsNone(connector_path(QRect(10,10,100,100),QRect(20,20,20,20)))
        self.assertIsNone(connector_path(QRect(45,10,100,100),QRect(10,10,30,30)))
        self.assertIsNone(connector_path(QRectF(416,322,380,220),QRectF(796,532,146,9)))

    def test_placement_avoids_main_panel_when_space_available(self):
        target=QRect(500,300,80,40); bounds=QRect(0,0,1400,900)
        obstacle=QRect(620,200,380,520)
        card=place_card(target,QSize(380,260),bounds,[obstacle])
        self.assertFalse(card.intersects(target))
        self.assertFalse(card.intersects(obstacle))
        self.assertTrue(bounds.contains(card))

    def test_card_move_hide_and_plain_explanation_control_connector(self):
        card=InlineGuide();self.addCleanup(card.close)
        card.set_connector_enabled(True)
        card.set_answer('导出格式','请选择 PDF。',QRect(500,300,80,40),QRect(0,0,1400,900))
        card.show();self.app.processEvents()
        line=card._connector
        self.assertTrue(line.isVisible())
        self.assertTrue(line.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        old=line.geometry()
        card.move(card.pos()+QPoint(25,20));self.app.processEvents()
        self.assertNotEqual(line.geometry(),old)
        card.hide()
        self.assertFalse(line.isVisible())
        card.show();card.set_connector_enabled(False)
        self.assertFalse(line.isVisible())


if __name__=='__main__':unittest.main()
