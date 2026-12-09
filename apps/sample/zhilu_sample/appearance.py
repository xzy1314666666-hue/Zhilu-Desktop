"""菜单与确认窗共用的灰蓝玻璃样式，不改变交互行为。"""

__all__ = ['MENU_STYLE', 'DIALOG_STYLE']


MENU_STYLE = '''
    QMenu {
        background:rgba(30,40,53,248); color:#dce8f4;
        border:1px solid rgba(199,219,239,80); border-radius:10px; padding:7px;
        font-family:"Microsoft YaHei UI"; font-size:16px;
    }
    QMenu::item {
        padding:9px 18px 9px 14px; margin:1px 2px; border-radius:7px;
        border:1px solid transparent; background:transparent;
    }
    QMenu::item:selected {
        color:#edf5ff; background:rgba(164,192,219,38);
        border-color:rgba(199,223,244,56);
    }
    QMenu::item:disabled { color:rgba(183,201,220,90); background:transparent; }
    QMenu::separator { height:1px; background:rgba(190,213,235,28); margin:6px 10px; }
'''


DIALOG_STYLE = '''
    QMessageBox {
        background:rgba(30,40,53,248); color:#dce8f4;
        border:1px solid rgba(199,219,239,70);
        font-family:"Microsoft YaHei UI"; font-size:16px;
    }
    QMessageBox QLabel {
        color:#dce8f4; background:transparent;
        font-family:"Microsoft YaHei UI"; font-size:16px;
    }
    QMessageBox QLabel#qt_msgbox_label { color:#e8f1fb; font-weight:600; }
    QMessageBox QTextEdit {
        color:#dce8f4; background:rgba(14,24,36,110);
        border:1px solid rgba(199,219,239,45); border-radius:8px; padding:8px;
        selection-background-color:#455d75;
        font-family:"Microsoft YaHei UI"; font-size:16px;
    }
    QMessageBox QPushButton {
        color:#bdcfe1; background:rgba(138,164,190,18);
        border:1px solid rgba(199,219,239,52); border-radius:10px;
        min-width:72px; min-height:28px; padding:5px 16px;
        font-family:"Microsoft YaHei UI"; font-size:16px;
    }
    QMessageBox QPushButton:default {
        color:#e4f0fc; background:rgba(160,192,222,33);
        border-color:rgba(202,227,249,91);
    }
    QMessageBox QPushButton:hover {
        color:#edf5ff; background:rgba(164,192,219,43);
        border-color:rgba(213,233,251,115);
    }
    QMessageBox QPushButton:focus {
        color:#edf5ff; border-color:rgba(220,240,255,165);
    }
    QMessageBox QPushButton:pressed { background:rgba(174,201,229,58); }
    QMessageBox QPushButton:disabled {
        color:rgba(183,201,220,90); background:rgba(122,146,172,8);
        border-color:rgba(188,211,232,24);
    }
'''
