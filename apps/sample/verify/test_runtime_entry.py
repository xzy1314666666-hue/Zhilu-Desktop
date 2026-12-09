"""打包检查入口不得启动正常桌面应用。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
from unittest.mock import patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run


class RuntimeEntryTest(unittest.TestCase):
    def test_runtime_check_exits_without_creating_overlay_or_hotkeys(self):
        with patch.object(sys,'argv',['指路.exe','--check-runtime','report.json']), \
             patch('zhilu_sample.runtime_check.check_runtime',return_value=0) as check, \
             patch('zhilu_sample.overlay.GlassOverlay') as overlay,patch.object(run,'register_hotkeys') as hotkeys:
            self.assertEqual(run.main(),0)
        check.assert_called_once_with('report.json')
        overlay.assert_not_called()
        hotkeys.assert_not_called()

    def test_missing_report_path_does_not_launch_product(self):
        with patch.object(sys,'argv',['指路.exe','--check-runtime']),patch('zhilu_sample.overlay.GlassOverlay') as overlay:
            self.assertEqual(run.main(),2)
        overlay.assert_not_called()

    def test_door_exercise_opens_directly_without_the_main_overlay(self):
        argv = ['指路.exe', '--door-exercise']
        with patch.object(sys, 'argv', argv), patch('zhilu_sample.overlay.GlassOverlay') as overlay, \
                patch.object(run, 'AppInstance') as instance, patch.object(run, 'QApplication') as app, \
                patch('zhilu_sample.door_lab.DoorLab') as lab:
            app.return_value.exec.return_value = 0
            self.assertEqual(run.main(), 0)
        app.assert_called_once_with(argv)
        lab.return_value.show.assert_called_once_with()
        instance.assert_not_called()
        overlay.assert_not_called()


if __name__=='__main__':unittest.main()
