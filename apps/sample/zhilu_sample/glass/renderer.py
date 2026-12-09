"""渲染控件：只输出边缘光学效果的 QOpenGLWidget（不含任何背景）。

它只做"读 uniform → 画图"这一件事，不含窗口 / 状态 / 手势逻辑 —— 那些在 overlay.py。
"""
import ctypes
import struct

# 直接加载需要的 OpenGL 版本模块，减少冷启动时加载的扩展接口。
from OpenGL.raw.GL.VERSION.GL_1_0 import GL_COLOR_BUFFER_BIT, GL_FALSE, GL_FLOAT, GL_TRIANGLE_STRIP, glClear, glClearColor
from OpenGL.raw.GL.VERSION.GL_1_1 import glDrawArrays
from OpenGL.raw.GL.VERSION.GL_1_5 import GL_ARRAY_BUFFER, GL_STATIC_DRAW, glBindBuffer, glBufferData, glGenBuffers
from OpenGL.raw.GL.VERSION.GL_2_0 import (
    GL_COMPILE_STATUS, GL_FRAGMENT_SHADER, GL_INFO_LOG_LENGTH, GL_VERTEX_SHADER,
    glAttachShader, glCompileShader, glCreateProgram, glCreateShader, glEnableVertexAttribArray,
    glGetAttribLocation, glGetShaderInfoLog, glGetShaderiv, glGetUniformLocation, glLinkProgram,
    glShaderSource, glUniform1f, glUniform2f, glUniform4f, glUseProgram, glVertexAttribPointer,
)
from OpenGL.raw.GL.VERSION.GL_3_0 import (
    GL_COLOR_ATTACHMENT0, GL_FRAMEBUFFER, GL_FRAMEBUFFER_ATTACHMENT_ALPHA_SIZE,
    glBindVertexArray, glGenVertexArrays, glGetFramebufferAttachmentParameteriv,
)
from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtOpenGLWidgets import QOpenGLWidget

from ..win32.shell import screen_px_per_mm
from .shaders import FRAGMENT_SHADER, VERTEX_SHADER

class LiquidGlassWidget(QOpenGLWidget):
    """纯渲染控件：不含任何背景，只输出边缘光学效果"""

    frame_invalidated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._frame_has_alpha = None
        self.aboutToResize.connect(self.invalidate_frame)
        # 初始位置放到屏幕外，避免启动瞬间 (0,0) 被误判成"贴着左上角"而亮起
        self.mouse_pos = QPoint(-10000, -10000)
        self.button = 0.0

        # 玻璃矩形 (cx, cy, halfW, halfH)，p 空间。None = 视口矩形本身（全屏态）。
        # 收缩态由 GlassOverlay 每帧写入。
        self.frame  = None
        self.radius = 0.0    # 圆角半径(p 空间)。全屏态必须是 0：直角贴屏幕是硬要求
        self.shrink = 0.0    # 收缩进度 0..1（已缓动），0 = 全屏态
        self.phase  = 0.0    # 扫掠亮带相位(圈)
        self.sel    = None   # 拖拽中的选区预览框 (cx, cy, halfW, halfH)，None = 不显示
        # 小目标箭头：(尾点x, 尾点y, 头点x, 头点y)，p 空间；None = 不画。
        # 摆位（八档候选 / 贴边兜底）在 `overlay._set_arrow`，这里只负责传。
        self.arrow   = None
        self.arrow_a = 0.0   # 箭头显形程度 0..1。着色器里再乘 u_shrink ⇒ 随框淡入/淡出

        # 悬浮球 / 展开面板。默认 None = 不画：直接实例化这个控件的量测脚本
        # （_verify_shrink.py / _bands.py 都是）拿到的就是没有球的那一层，
        # 于是它们量出的历史数字一个都不会动。球由 GlassOverlay 每帧写入。
        self.ball      = None     # (cx, cy, halfW, halfH) p 空间；None 或 halfW=0 表示不画
        self.ball_r    = 0.0      # 圆角半径(p 空间)
        self.ball_a    = 0.0      # 显形程度 0..1
        self.ball_p    = 0.0      # 按住/录音程度 0..1
        self.ball_icon = 0.0      # 悬浮入口图案不透明度 0..1
        self.ball_panel = 0.0     # 面板完成度 0..1（关闭 ✕ 的显形）
        self.ball_x    = (0.0, 0.0)  # 关闭 ✕ 的中心，p 空间

        # 磨砂显现程度 0..1（u_frost）。★ 合仓 P2-3b 起由状态机驱动（3a 时恒 0）：
        # overlay 的 _ball_step 推进 _frost、_push_ball 写到这里。它 + u_ball_panel
        # 是 12 项外观层（底板/斜边/染色）的可见门。
        # 字段摆在这里，让"着色器有 u_frost、Python 传什么"这件事有唯一出处。
        self.frost     = 0.0

        # 四个顶点直接打包为 OpenGL 所需的 32 位浮点数。
        self.vertices = struct.pack('=8f',
            -1.0, -1.0,   1.0, -1.0,
            -1.0,  1.0,   1.0,  1.0
        )

    def invalidate_frame(self):
        self._frame_has_alpha = None
        self.frame_invalidated.emit()

    def initializeGL(self):
        self.invalidate_frame()
        self.context().aboutToBeDestroyed.connect(self.invalidate_frame)
        # 毫米↔像素的换算，着色器里的尺寸参数都靠它
        self.px_per_mm = screen_px_per_mm()

        # 编译着色器
        self.shader_program = glCreateProgram()
        vs = self.compile_shader(VERTEX_SHADER, GL_VERTEX_SHADER)
        fs = self.compile_shader(FRAGMENT_SHADER, GL_FRAGMENT_SHADER)
        glAttachShader(self.shader_program, vs)
        glAttachShader(self.shader_program, fs)
        glLinkProgram(self.shader_program)

        # Core Profile 必须绑定 VAO，否则设置顶点属性和绘制都会失效
        # 明确输出缓冲，避免 PyOpenGL 为单个整数初始化 NumPy 数组处理器。
        handle = (ctypes.c_uint * 1)()
        glGenVertexArrays(1, handle)
        self.vao = handle[0]
        glBindVertexArray(self.vao)

        # 设置顶点缓冲
        glGenBuffers(1, handle)
        self.vbo = handle[0]
        glBindBuffer(GL_ARRAY_BUFFER, self.vbo)
        glBufferData(GL_ARRAY_BUFFER, len(self.vertices), self.vertices, GL_STATIC_DRAW)

        self.pos_attrib = glGetAttribLocation(self.shader_program, b"position")
        glEnableVertexAttribArray(self.pos_attrib)
        # 顶点的位置属性从缓冲区开头读取。
        glVertexAttribPointer(self.pos_attrib, 2, GL_FLOAT, GL_FALSE, 0, ctypes.c_void_p(0))

    def frame_uniform(self):
        """玻璃矩形。没被显式设置过就是视口矩形本身——全屏态，和改之前完全等价。

        数值必须精确等于着色器里的 vec2(aspect, 1.0)：halfW = (W/W)*aspect = aspect、
        halfH = H/H = 1.0，中心 (0,0)。差一点点都会让全屏态出现一圈缝。
        """
        if self.frame is not None:
            return self.frame
        w, h = self.width(), self.height()
        return (0.0, 0.0, (w / h) if h else 1.0, 1.0)

    def compile_shader(self, source, shader_type):
        shader = glCreateShader(shader_type)
        text = ctypes.create_string_buffer(source.encode('utf-8'))
        sources = (ctypes.POINTER(ctypes.c_char) * 1)(text)
        glShaderSource(shader, len(sources), sources, None)
        glCompileShader(shader)
        status = (ctypes.c_int * 1)()
        glGetShaderiv(shader, GL_COMPILE_STATUS, status)
        if not status[0]:
            glGetShaderiv(shader, GL_INFO_LOG_LENGTH, status)
            log = ctypes.create_string_buffer(max(1, status[0]))
            glGetShaderInfoLog(shader, len(log), None, log)
            raise RuntimeError(log.value.decode('utf-8', errors='replace') or '着色器编译失败。')
        return shader

    def paintGL(self):
        frame_has_alpha = self._frame_has_alpha
        if not frame_has_alpha:
            # Qt 的格式是请求值，实际窗口合成要从这一帧正使用的缓冲确认。
            alpha_bits = (ctypes.c_int * 1)()
            glGetFramebufferAttachmentParameteriv(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                                                  GL_FRAMEBUFFER_ATTACHMENT_ALPHA_SIZE, alpha_bits)
            frame_has_alpha = alpha_bits[0] >= 8
        # alpha 必须是 0，窗口才是真透明
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glClear(GL_COLOR_BUFFER_BIT)
        glUseProgram(self.shader_program)

        glUniform2f(glGetUniformLocation(self.shader_program, b"u_resolution"), self.width(), self.height())
        glUniform2f(glGetUniformLocation(self.shader_program, b"u_mouse"), self.mouse_pos.x(), self.mouse_pos.y())
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_button"), self.button)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_px_per_mm"), self.px_per_mm)

        cx, cy, hw, hh = self.frame_uniform()
        glUniform4f(glGetUniformLocation(self.shader_program, b"u_frame"), cx, cy, hw, hh)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_radius"), self.radius)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_shrink"), self.shrink)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_phase"), self.phase)
        # sel 是 None 时传全 0：着色器用 u_sel.z > 0 判断是否显示，0 表示不画
        glUniform4f(glGetUniformLocation(self.shader_program, b"u_sel"), *(self.sel or (0.0, 0.0, 0.0, 0.0)))
        # 箭头同理：None 时传全 0 + α 0。着色器的门是 α（还要乘 u_shrink）**且**
        # 两点不重合 —— 两道都挡着，零长线段不会走到 sdSegment 的 0/0 上去
        glUniform4f(glGetUniformLocation(self.shader_program, b"u_arrow"), *(self.arrow or (0.0, 0.0, 0.0, 0.0)))
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_arrow_a"), self.arrow_a)

        # 球同理：ball 是 None 时传全 0，着色器用 u_ball.z > 0 判断是否显示
        glUniform4f(glGetUniformLocation(self.shader_program, b"u_ball"), *(self.ball or (0.0, 0.0, 0.0, 0.0)))
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_ball_r"), self.ball_r)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_ball_a"), self.ball_a)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_ball_p"), self.ball_p)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_ball_icon"), self.ball_icon)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_ball_panel"), self.ball_panel)
        glUniform2f(glGetUniformLocation(self.shader_program, b"u_ball_x"), *self.ball_x)
        glUniform1f(glGetUniformLocation(self.shader_program, b"u_frost"), self.frost)

        # 绘制矩形
        glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
        self._frame_has_alpha = frame_has_alpha
