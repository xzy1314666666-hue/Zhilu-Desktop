"""在途线程退出检查；子进程只有 QCoreApplication 和短暂假请求。"""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class ShutdownTest(unittest.TestCase):
    def test_detached_cancelled_worker_survives_application_destruction_then_exits_cleanly(self):
        code = '''
import time
from PyQt6.QtCore import QCoreApplication, QThread
from PyQt6 import sip
from zhilu_sample.pipeline import retire_worker
class Worker(QThread):
    def run(self): time.sleep(.2)
    def cancel(self): self.requestInterruption()
app=QCoreApplication([])
worker=Worker(app)
worker.start()
retire_worker(worker)
assert worker.parent() is None
sip.delete(app)
print('application_destroyed_worker_retained',flush=True)
'''
        result = subprocess.run([sys.executable,'-X','utf8','-B','-c',code],
                                cwd=str(Path(__file__).resolve().parents[1]),
                                capture_output=True,timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        self.assertIn(b'application_destroyed_worker_retained',result.stdout)


if __name__=='__main__': unittest.main()
