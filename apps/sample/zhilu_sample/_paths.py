"""为同进程 zhilu 包引入 apps/sidecar/src；产品和离线检查共用此路径。"""
import sys
from pathlib import Path

# `__file__` = <root>/apps/sample/zhilu_sample/_paths.py
#   parents[0]=zhilu_sample  [1]=sample  [2]=apps  [3]=<root>
_SIDECAR_SRC = None if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[3] / "apps" / "sidecar" / "src"

# 幂等：模块只执行一次，但重复 import 的另一条路径（reload / 被别的引导点先插过）
# 也不该在 sys.path 里堆第二条一模一样的。
if _SIDECAR_SRC is not None and str(_SIDECAR_SRC) not in sys.path:
    sys.path.insert(0, str(_SIDECAR_SRC))
