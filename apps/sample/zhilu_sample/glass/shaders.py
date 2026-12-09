"""GLSL 源码，以及与着色器**同源**的 Python 数学。

为什么数学和着色器同住一个模块：下面这几个函数（smoothstep / sd_round_rect /
target_frame / anim_state）全部属于"必须和着色器里那套公式逐字一致"的东西。
命中判定和画出来的形状一旦分成两处各写一遍，表现是「看着在球上、点不中」，
而且只在某些尺寸下偏几像素，查起来毫无头绪 —— 所以宁可多这几个函数。

★ 明确不做：透明窗口**采样不到身后的桌面像素**，这是物理边界，不是没实现。
  所以不存在真模糊、真折射、真采样 —— 所有效果必须是自足解析式 + 预乘 alpha。
  不要试图用 glCopyTexSubImage 之类的手法去"抓"身后的内容。

★ 着色器里**没有任何时间量**：同一组 uniform 永远画出同一张图。呼吸、扫掠这些
  随时间变化的东西，相位一律由 Python 算好塞进 uniform。量测脚本靠这一条才能
  对着某一张图说清楚"它是什么"。

★ 单位：送进着色器的坐标有两种 —— 逻辑像素（UI 控件：按钮/球/面板）与 p 空间
  （与屏幕物理尺寸挂钩的东西：毫米换算出来的光带）。两者不许混，见 geom 约定。
"""
import math
import re

VERTEX_SHADER = """
#version 330 core
in vec2 position;
out vec2 v_uv;
void main() {
    v_uv = position * 0.5 + 0.5; // 将坐标从 [-1, 1] 映射到 [0, 1]
    gl_Position = vec4(position, 0.0, 1.0);
}
"""

# 片段着色器 (全屏透明玻璃层：内部完全透明，只在光标贴近屏幕边缘时显形)
FRAGMENT_SHADER = """
#version 330 core
in vec2 v_uv;
out vec4 FragColor;

uniform vec2  u_resolution;
uniform vec2  u_mouse;
uniform float u_button;      // 顶部关闭按钮的显形程度 0..1
uniform float u_px_per_mm;   // 每毫米多少逻辑像素，由 Python 按屏幕面板物理尺寸算好
uniform vec4  u_frame;       // 玻璃矩形 (cx, cy, halfW, halfH)，p 空间
uniform float u_radius;      // 玻璃矩形圆角半径(p 空间)
uniform float u_shrink;      // 收缩进度 0..1（已缓动）：0 = 全屏态，1 = 收缩态
uniform float u_phase;       // 扫掠亮带的旋转角，单位「圈」
uniform vec4  u_sel;         // 拖拽中的选区预览框 (cx, cy, halfW, halfH)；halfW = 0 表示不显示
uniform vec4  u_arrow;       // 小目标箭头：xy = 尾点、zw = 头点(p 空间)。几何全在 Python
                             // 摆好（`overlay._set_arrow`），这里只吃两个点
uniform float u_arrow_a;     // 箭头显形程度 0..1。**着色器里再乘 u_shrink** —— 随框一起
                             // 淡入/淡出，清屏（截图前）结构性消失，见下面箭头那一段

// 悬浮球 / 展开后的功能面板。球和面板是**同一个元素**的两端：展开过程中它连续从
// 一个圆长成「向左拉出的搜索框」再长成「向上展开的长方形面板」，所以这里只认一个
// 矩形 + 圆角，不区分是哪一态——分两套画法一定会在衔接处露缝。
uniform vec4  u_ball;        // 形状矩形 (cx, cy, halfW, halfH)，p 空间；halfW = 0 表示不画
uniform float u_ball_r;      // 圆角半径(p 空间)。等于 min(halfW, halfH) 时就是圆/药丸
uniform float u_ball_a;      // 整体显形程度 0..1
uniform float u_ball_p;      // 按住/录音程度 0..1，驱动那圈向外呼吸的环
uniform float u_ball_icon;   // 镜片图标的不透明度，随面板展开淡出
uniform float u_ball_panel;  // 面板完成度 0..1，面板右上角那个关闭 ✕ 的显形程度
uniform float u_frost;       // 磨砂显现程度 0..1。**只在面板长成之后才升起来**，
                             // 升的过程中系统那层模糊跟着一起淡入（BlurPlate 的
                             // setWindowOpacity，_fadespike.py 验过是可逆的连续量）。
                             // 和 u_ball_panel 分开：那个管 ✕，这个管磨砂。
                             // ★ 合仓（2026-10-07）：BlurPlate 不落地（合仓红线②）⇒
                             //   升 u_frost 不再有系统模糊跟淡入，"准玻璃"这一半照旧。
uniform vec2  u_ball_x;      // 关闭 ✕ 的中心，p 空间。位置由 Python 算好传进来：
                             // 命中判定要用同一个点，两处各算一遍迟早变成「看得见但点不中」

// 矩形 SDF：负值在内部，0 在边界（直角，无圆角）
float sdBox(vec2 p, vec2 b) {
    vec2 d = abs(p) - b;
    return length(max(d, 0.0)) + min(max(d.x, d.y), 0.0);
}

// 圆角矩形 SDF（关闭按钮药丸底）
float sdRoundRect(vec2 p, vec2 b, float r) {
    vec2 d = abs(p) - b + vec2(r);
    return min(max(d.x, d.y), 0.0) + length(max(d, 0.0)) - r;
}

// 线段 SDF（关闭按钮的 x 图标）
float sdSegment(vec2 p, vec2 a, vec2 b, float r) {
    vec2 pa = p - a, ba = b - a;
    float h = clamp(dot(pa, ba) / dot(ba, ba), 0.0, 1.0);
    return length(pa - ba * h) - r;
}

// ---------------- 可调参数 ----------------
// 和屏幕尺寸有关的都用毫米，由 u_px_per_mm 换算。这样换一台 PPI 不同的显示器，
// "3 毫米"还是 3 毫米，而不是跟着逻辑像素跑掉
const float RIM_MM       = 0.86;  // 边缘光带半宽(毫米)
const float SOFT_MM      = 1.15;  // 向内侧渗透的柔光宽度(毫米)：只裹住光带内缘
const float DARK_MM      = 1.20;  // 内侧暗线宽度(毫米)
const float INNER_MM     = 3.00;  // 第二层玻璃距屏幕边缘的距离(毫米)
const float INNER_AMT    = 0.45;  // 第二层玻璃亮线的相对强度
const float INNER_HALO_MM = 0.45; // 第二层玻璃周围那圈晕的宽度(毫米)
const float INNER_HALO_AMT = 0.10;// 那圈晕的相对强度
const float INNER_FRINGE = 0.15;  // 第二层线的色散强度：外层光带的一半

// 玻璃板截面：外层光带 ↔ 3 毫米第二层线之间那层"介质"
//
// 这一层只能有一个作者。SOFT_MM 原来铺到 5.74 毫米、几乎盖满整条带子，带子里就有
// 两个人说话：柔光是一层不衰减的常数蓝、还带着自己的 SOFT_REL，截面形状变成两层
// 遮罩偶然叠出来的，谁动一下 SOFT_REL 就整体跑形。现在柔光只裹住光带内缘，
// 剩下的由下面这几个参数说了算。
const float BODY_AMT     = 0.62;  // 截面整体强度
const float BODY_FLOOR   = 0.18;  // 截面衰减的地板(相对强度)：显式的"不能归零"保证
const float BODY_FALL    = 1.90;  // 衰减系数(每单位 t)：单指数，中段约为峰值的一半
const float BODY_TAPER   = 0.14;  // 起手段长度(t)：贴边处收到 0，不动外层光带的峰值
const float BODY_EXIT    = 0.86;  // 收尾起点(t)：到第二层线之前平滑归零
const float BODY_TINT    = 0.075; // 色偏幅度（每通道几个百分点，大了就成彩虹）
const float COOL_SPAN    = 0.62;  // 冷色往内衰减到中性的宽度(t)

// 这里原来还有带内的两处二次反射（2.70 / 4.02 毫米）。3 毫米放不下，已删：
// 整条带子只剩 14 个设备像素，两处反射间距会掉到 6 个像素，读出来是摩尔纹不是反射。
// 薄到没有地方长纹路，这就是"薄"的代价——3 毫米之内只允许有一条单调衰减。
//
// 如果要加回来：带内用的变量名必须避开 d1/d2。d2 在下面被第二层玻璃的 SDF 占用了，
// 同名会直接编译失败（error C1038），而那个错误在 PyQt6 里表现为一个没有任何输出的
// abort（0xC0000409），极难定位——先跑 _glcheck.py 把编译日志掏出来。

const float EDGE_INSET   = 0.0;   // 相对屏幕的内缩(p 空间)，0 = 完全贴合屏幕边界
const float REVEAL_RANGE = 0.30;  // 光标离边界多近才开始显形(p 空间)
const float REVEAL_SIGMA = 0.45;  // 光斑沿边界扩散的范围(p 空间)
const float CORE_AMT     = 1.00;  // 光标正下方光斑强度
const float SPREAD_AMT   = 0.10;  // 整条边的基础显形强度
const float SOFT_REL     = 0.40;  // 内渗透柔光相对强度
const float FRINGE_AMT   = 0.30;  // 边缘色散强度
const float DARK_AMT     = 0.45;  // 内侧暗线不透明度

// 收缩态：玻璃不再靠光标显形，改成常态微亮 + 一条过框心的亮带扫过。
// 带子过心 → 环上那两个亮斑隔着框心相对（对角对称），见下面 dv 那段注释。
// 全屏态（u_shrink = 0）下这些值乘 0，一点不影响——这是回归基线。
const float WHIRL_BASE   = 0.34;  // 常态显形强度（收缩态下替代光标 proximity）
const float WHIRL_AMT    = 0.62;  // 亮带额外贡献
const float WHIRL_W      = 0.085; // 亮带半宽（u 单位）。单带之后不再受"两条会糊成一片"的约束，可以放宽
const float TAU          = 6.283185307179586;

// 关闭按钮属于 UI 控件，跟屏幕物理尺寸无关，所以还是按逻辑像素（跟着 DPI 缩放）
const float BTN_W_PX     = 120.0; // 关闭按钮宽(像素)
const float BTN_H_PX     = 34.0;  // 关闭按钮高(像素)
const float BTN_TOP_PX   = 8.0;   // 关闭按钮距屏幕顶部(像素)
const float BTN_R_PX     = 9.0;   // 关闭按钮圆角(像素)

// 悬浮球以灰蓝磨砂底托住图标，并保留一圈细亮边。
const float BALL_GLOW_PX  = 5.5;  // 球外柔光半宽(像素)：让它贴在任何壁纸上都有轮廓
const float BALL_CORE_PX  = 15.0; // 球心暗底半径(像素)：远小于球半径，边缘仍然通透
const float BALL_INNER_PX = 4.2;  // 内侧细线距边缘多远(像素)
const float BALL_EDGE_PX  = 1.3;  // 边缘冷光半宽(像素)

// 面板边缘那圈**玻璃斜边**。为什么需要它：
// 系统的丙烯酸模糊是按**窗口矩形**糊的，认不出圆角（SetWindowRgn 不裁它、DWM 圆角在
// WS_POPUP 上没作用，两条路都实测堵死）。而画出来的形状又必须**包住**那个窗口，
// 否则窗口的方角会露在弧外面 —— 四个角各一块 10 设备像素深的糊斑，还压着 21 灰阶染色。
// 两条合起来只有一个解：**窗口 = 弧的内接矩形，四角顶在弧上。**
//
// 代价是弧和窗口之间必然空出一圈宽 δ 的缺口，那一圈没有模糊（桌面在那儿是原样清晰的）。
// 这层斜边就是拿来盖它的：外缘薄、往内加厚，到内边界（正好是窗口边界）≈ 不透明。
//
//   δ = r·(1 − 1/√2) + 保险        ← BALL_BAND_K = 1 − 1/√2 = 0.2928932
//
// 保险 1.5 逻辑像素**不能省**：理论最小值下窗口的角正好**切**在弧上（相切），
// 缺口在四个 45° 对角线上会收成零宽，斜边在那儿是断的。
//
// 这两个数 Python 侧缩窗口时也要用。两边各写一遍迟早漂移，而漂移的表现是
// 「弧和窗口对不上，露一条没盖住的糊边」，还随 r 变 —— 所以 Python 用正则从这份
// 源码里读回去，和 INNER_MM 同一套路（见 FRAGMENT_SHADER 之后那段）。
//
// **取整方式两边必须一样**：Python 是 int()、这里是 floor()，正数下等价。
// 早先这里写的是 ceil（想着"斜边取上界就一定盖得住窗口"），配 Python 的 int
// 反着凑 —— 实测两边差 1 逻辑像素，而且差值随 r 变（_bandscan.py：逐像素剖面上
// 斜边的满强度点落在窗口边界**里侧** 1 逻辑像素，那条糊/不糊的硬线差一点露出来）。
// 现在两边同一个式子，差恒等于 0，"盖得住"是结构上成立的，不用凑。
// ★ 合仓（2026-10-07）：上文"模糊窗口"那半不落地（红线②删 BlurPlate/_sync_plate）⇒
//   δ 式暂无 Python 消费者；常量本身照旧是斜边层（下面球块里）的画法参数。
const float BALL_BAND_K      = 0.2928932;
const float BALL_BAND_PAD_PX = 1.5;
// 内边界（窗口边界）上的透明度。它压着"糊 / 不糊"那条硬线，所以必须接近实心 ——
// 这是这一层存在的理由，也是唯一一条不能让步的约束。
const float BALL_BAND_IN_A   = 0.92;
// 弧上的透明度。外缘必须薄，厚到边上去就成了给面板套了一圈框。
const float BALL_BAND_OUT_A  = 0.10;
// 过了内边界再往内淡出的宽度(逻辑像素)。那一段已经是磨砂玻璃了，不淡出的话
// 0.92 的斜边会盖住玻璃本身，面板里浮出一整圈白框。
// 1.0 太窄：黑底上量到的是一条 194→25 的**硬台阶**（放大图里一眼一条亮边）。
const float BALL_BAND_FADE_PX = 3.0;
// 斜边里的颗粒：格子边长(逻辑像素)和强度。0 就是一块刷白的漆，看得出是贴上去的。
// 格子**不能太小**：0.75 逻辑像素 = 1.0 设备像素时颗粒退化成逐像素的数字噪点
// （放大图里是静电，不是玻璃）。而且必须走 vnoise21 的**平滑**噪声 ——
// 直接用 hash21 会撒出一格格的方块，读起来是马赛克。
const float BALL_BAND_CELL_PX = 3.0;
const float BALL_BAND_GRAIN   = 0.10;

// 面板里的磨砂染色。**模糊不是这里做的** —— 真·背景模糊由面板窗口的
// accent（ACCENT_ENABLE_ACRYLICBLURBEHIND + AccentFlags=0）提供，那是系统逐窗口做的，
// 着色器拿不到身后的桌面，做不了。这里只负责往上压一层染色，因为系统那一档
// "只模糊不染色"（带 AccentFlags 的 bit 2 才会染色，而那一档浓到不可调）。
//
// 0.10 是你在第三轮里对着真实桌面挑的（"0 和 1 之间"）。
// 注意着色器收的是**预乘 alpha**（第三轮实测），写成直通 alpha 会暗一大截。
// ★ 合仓（2026-10-07）：accent 那半不落地（红线②）⇒ 这层染色就是面板底色本身。
const float FROST_TINT    = 0.10;

// ---------- 面板底板：文字后面那层灰 ----------
// 第四轮加的，起因是"字在高亮环境下有点模糊"。
//
// **面板内部原先只有"系统模糊的桌面 + 上面那层白纱"**，于是面板里的字能不能看清，
// 取决于用户壁纸是什么颜色：亮壁纸上糊出来的底子本身就亮，白纱还在往上提，而面板里的
// 字是 92% 的冷白 —— 白字压亮底，对比度接近零，肉眼就是"字发糊"。同一个面板丢到暗壁纸上
// 反而清清楚楚。字清不清楚由用户的壁纸决定，这不能接受。
//
// 这一层就是给面板内部垫的半透明冷灰：alpha 越高，底下壁纸能透上来的越少，
// 字和底的对比越稳定；到 1.0 就完全与壁纸无关。代价是玻璃的通透感，所以取中间值 ——
// 具体多少是对着真实桌面挑的（对照表见 `_panelbase.py`）。
//
// ---------- 第五轮：0.82 → 0.74，灰度 0.09 → 0.05 ----------
// 起因是你嫌它"太灰、太不透明"。**这两个常量不是同一个旋钮，贵贱差很多**，
// 别再笼统地"往下调一档"（`_panelbase.py` 第一轮就是按 2×2 拆开量的）：
//
//   降灰度 C：白赚。0.09→0.05 让亮底上的对比度从 5.51 **升到 6.05**
//            （底板越黑，白字越清楚，正好抵消一点降 A 的损失）。
//            但它在**画面上几乎看不见** —— 亮底上的底板只从 79.7 变到 73.7，
//            就 6 个灰阶。0.09×255 本来才 23 灰阶，再乘个 0.82 的浓度，
//            它对最终画面只占两成贡献，剩下八成是"透上来多少桌面"。
//   降浓度 A：很贵。0.82→0.70 就把亮底对比度打到 4.21，破了 AA 的 4.5。
//
// 所以改观感的只有 A，而 A 的预算已经被"亮壁纸上字要看得清"这条卡死了。
// 实测（`python -u _panelbase.py`，亮底 240 那一列）：
//   A=0.82 → 5.51 ✅      A=0.74 → 4.77 ✅ ← 第五轮选的，能守的最透明的一档
//   A=0.78 → 5.34 ✅      A=0.72 → 4.49 ⚠️ 正好压在线上，没余量
//                         A=0.70 → 4.21 ❌ 破线
// 0.74 是把 1−A（桌面透上来的比例）从 0.18 抬到 0.26（+44%），
// 同时给最坏情况留了 0.27 的余量。再往下就没有余量了。
//
// ---------- 第七轮：灰度 0.05 → 0.10，浓度 A 不动（仍是 0.74） ----------
// 起因：你说面板"过于灰黑"，要"更白通透"。**"更白"和"更透"不是同一个旋钮**，
// 而且贵贱差很多 —— 这一轮把两个轴拆开又量了一遍（`_panelbase.py` 第六轮候选）：
//
//   抬灰度（更白）：任何壁纸上都更白。**便宜** —— 底板自己变亮，加到亮底上只是等比例。
//   降浓度（更透）：暗壁纸上反而更黑（透上来的是暗桌面）；亮壁纸上则把底子顶到 241，
//                  白字当场糊掉。**贵。**
//
// 你这台机器的桌面上这两件事**方向相同**，所以只抬灰度就把"更白"吃满了：
// 壁纸是暗的（屏角 41.3），面板内部才 47 灰，而"底板整个关掉"是 78.8 ——
// 这层灰板在暗壁纸上其实是在**压暗**面板，不是在提亮。
//
//   实测（`python -u _panelbase.py`）        真实桌面   强制亮底 240   跨度
//     灰0.05 A=0.74（旧值）                    47.0      89.0 / 4.77    56
//     灰0.10 A=0.74 ← **现值**                 56.4      96.4 / 4.24    56
//     灰0.10 A=0.66                            56.9     109.7 / 3.48    73
//     灰0.12 A=0.58                            61.2     126.0 / 2.76    90
//
// "跨度"= 强制亮底减强制暗底的底板亮度，是"桌面能透上来多少"的代理量；A 不动它就一个数不变。
// 后两行的"通透"是拿亮底上的对比度换的，而且**这三档都破了 AA 的 4.5**，
// 只是这一档破得最少（4.77 → 4.24，掉 0.53）。想严格守住 4.5 的话灰度最多只能
// 抬到 0.072 —— 真实桌面上 47 → 51，只亮 4 个灰阶，等于没改。
// **在这层板上，"看得见的变化"和"守住 AA"不可兼得**，这一轮选了前者。
// 破线的那一格是"纯白窗口铺在面板后面"，平时是暗壁纸，用不到那么亮。
// 真要坐实它，就照下面第三条办（先想清楚白色壁纸那一格怎么办）。
//
// ---------- 第八轮：浓度 A 0.74 → 0.66，灰度不动（仍是 0.10） ----------
// 第七轮只买了"更白"，你说还要"通透"，这一轮补上另一半 —— 把灰度**钉死在 0.10**、
// 只在 A 上扫了一遍（0.74→0.58 五档，`_panelbase.py` 第八轮）：
//
//   A（灰度一律 0.10）    真实桌面   强制亮底 240   强制暗底 0   跨度
//     0.74（第七轮的值）     55.1     96.4 / 4.24     40.4      56
//     0.70                  55.7    103.7 / 3.81     38.7      65
//     0.66 ← **现值**        55.7    109.7 / 3.48     36.7      73
//     0.62                  56.7    117.7 / 3.10     35.7      82
//     0.58                  57.7    124.6 / 2.81     34.6      90
//
// 两件事这轮量清楚了，都跟直觉相反：
//
//   ① **降浓度不让面板变白。** 整段 0.74→0.58 在真实桌面上只有 **+2.6 灰阶**，
//      单步 0.0~1.0 全贴着"真实桌面"那一列的噪声底；而抬灰度一步就是 +7.4。
//      方向确实是从暗变亮（底板在暗壁纸上是在压暗面板），但量级差一个数量级 ——
//      **要"更白"只有抬灰度这一条路**，别指望动 A。
//   ② **它是一笔直线买卖，没有拐点。** 每降 0.04：跨度 +8.5、亮底对比度 −0.35。
//      所以"选哪个 A"不是找一个合适档位，是"愿意为'透'付多少白字可读性"。
//
// 0.66 是"跨度变化还看得出来"的最小一档（56 → 73，+30%）。再往下 0.62 / 0.58
// 只是把"纯白窗口铺在面板后面"那一格继续拉坏（3.10 / 2.81），跨度多换的那点看不出来。
// 代价认下来：**亮底对比度 4.24 → 3.48，AA 的 4.5 从第七轮起就破了**，
// 这一轮是明确拿它换通透。平时是暗壁纸，破线的那一格用不到。
//
// ---------- 第九轮：关掉真模糊（拆板子）+ A 0.66 → 0.94、灰度 0.10 → 0.14 ----------
// 甲档：液态玻璃那个 **BlurPlate 不再上台面**（`PLATE_ON = False`，见那一处和 `start()`
// 里的注释），面板从此没有模糊兜底，得**自己**扛住透底。
//
// 为什么必须同时抬底板：模糊在的时候，背后不管是什么都被糊成一片中间调，
// 底板淡一点照样读得出来；模糊关掉之后，"纯白窗口铺在面板后面"那一格就是
// **真·白底**，底板淡就直接糊成一片。所以这一轮是把第八轮那笔账**赎回来** ——
// 0.66 买来的通透，用 0.94 还回去，再抬一档灰度补"更白"。
//
// 实测（`python -u _panelbase.py`；亮底/暗底两列，板子开与关**逐位相同**）：
//   A / 灰度               亮底240对比度   亮底底板   暗底底板   跨度
//     0.66 / 0.10（第八轮）     3.48 ❌       109.7      36.7     73
//     0.74 / 0.10               4.24 ❌        96.4      40.4     56
//     0.86 / 0.10               5.94 ✅        75.4      45.4     30
//     0.94 / 0.10               7.28 ✅        62.5      49.5     13
//     0.94 / 0.14 ← **现值**     6.30 ✅        72.1      59.1     13
//
// 三件事：
//   ① **AA 回来了**：第八轮认下来的破线（3.48）补到 6.30。关掉模糊之后这不是
//      "顺手改善"，是"不补就没法看"。
//   ② **灰度那一步很便宜**：0.10→0.14 只花 0.98（7.28→6.30），**跨度一点没动**
//      （13 → 13 —— 抬灰度把亮底和暗底一起抬高）。贵的仍然是浓度：
//      0.66→0.94 一步花掉 3.80。
//   ③ **跨度 73 → 13**：面板不再被壁纸牵着走。关掉模糊之后，这是"看起来还是一块
//      玻璃"和"一块随壁纸变色的塑料板"之间的分界线。代价是"桌面透上来"这件事
//      基本没有了 —— 这正是甲档本身的取舍（真模糊换成准玻璃）。
//
// 改的时候别越过这三条：
//   ① 颜色留在现有的冷色系里（和下面 cA 那层的 vec3(0.06,0.08,0.12) 同族）。换成中性灰
//      或暖灰会跟冷白的字、冷白的光边打架。
//   ② alpha 不要上到 1.0。到 1.0 面板就是一块实心板，背后的桌面被整个吃掉，
//      "液态玻璃"这个设计语言就没了 —— 那就不是这一轮要的东西。
//   ③ A 已经上到 0.94，离 ② 那条 1.0 的线**只剩 0.06**，别再往上推。要回头找
//      可读性只有两个方向：抬 A（余量快用完了）或**降**灰度（底板压暗、白字差变大，
//      但那是往回走第七轮"更白"的反方向，别默认它更优 —— 先在 `_panelbase.py` 上量）。
// ★ 合仓（2026-10-07）：上面第九轮的"关掉真模糊"在合仓里是结构事实（BlurPlate
//   不入库，红线②），不再是"一轮取舍"；底板层本身照旧，A=0.94 / 灰度 0.14 即现值。
const vec3  PANEL_BASE_RGB = vec3(0.14, 0.168, 0.21);
const float PANEL_BASE_A   = 0.94;
// ------------------------------------------

// ---------- 小目标箭头（AI 答到小目标时的"看这里"记号）----------
// 出处：**用户 2026-10-08 拍板**「只给小目标出箭头」（判据 = 选区短边 < 64 逻辑像素，
// 划在 Python 那边：`overlay.ARROW_SMALL_SIDE_PX`；当晚三个目标 23/28/32 全中）。
// ★ PRD 里另有一个"箭头"（`Zhilu-Demo\指路-产品需求文档.md:53`），但那个是**滚动**
//   绑定（"当需要用户滚动屏幕（上拉/下拉）时"才生成）而且**没进 schema**
//   （`Zhilu-Demo\对接.md:111` 记"未做"）—— 与本记号不是一件事，别把两处当同一个。
//
// 尺寸按毫米：和 RIM_MM 那一族同一条理由 —— "看得见"这件事不该跟着逻辑像素跑。
// 摆位（尾点/头点）全在 Python 算；下面这几个数 Python 那边 `_set_arrow` 要靠正则
// **读回去**（和 INNER_MM 同一套路）："整支在屏内 / 不压住框"这两条判据必须用与
// 画出来**同一份**尺寸，两处各写一遍，漂移的表现是"看着在屏内、其实尖端露在外面"。
const float ARROW_W_MM          = 1.20;  // 杆的笔画半宽(毫米)
const float ARROW_HEAD_SPREAD_K = 2.40;  // 头展宽：笔画半宽的倍数（垂直于杆）
const float ARROW_HEAD_BACK_K   = 3.20;  // 头回折：笔画半宽的倍数（沿杆往尾方向）
const float ARROW_LEN_MM        = 11.0;  // 杆长(毫米)。★ 着色器**自己不用**它
                                         //   （两点由 Python 摆好）—— 放这儿只为
                                         //   四个箭头参数住一起，调参一眼看全

// 一格一个值的高频哈希，给玻璃斜边撒颗粒用。就地算，不加载贴图
// （这个着色器至今没有任何纹理输入，加一个会多一条要同步的路径）。
// 用 Dave Hoskins 那一套而不是 fract(sin(dot(...)))：后者在参数一大时
// sin 的自变量精度不够，颗粒会退化成有条纹的规则花样。
float hash21(vec2 v) {
    vec3 p3 = fract(vec3(v.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

// 平滑值噪声：在 hash21 的格子之间做双线性 + 平滑插值。
//
// 为什么不直接用 hash21：它是**一格一个常数**，格子边缘就是一条硬台阶 ——
// 撒在斜边上会读成一格格的方块马赛克（放大图里看得很清楚，格子形状都数得出来），
// 那是瓷砖不是玻璃。插值之后格子边界化开，才像磨砂面上的一层霜。
// f*f*(3-2f) 那一步不能省：只用线性插值的话，格子边界上的**一阶导**是断的，
// 斜着看会浮出网格线。
float vnoise21(vec2 v) {
    vec2 i = floor(v);
    vec2 f = fract(v);
    f = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

// 镜片自身使用预乘 alpha，桌面内容由系统合成器从玻璃下面透出。
void lensOver(inout vec4 lens, vec3 color, float opacity) {
    lens = vec4(color * opacity, opacity) + lens * (1.0 - opacity);
}

vec4 launcherLens(vec2 offset, float radius, float distance, float pixel) {
    vec2 q = offset / radius;
    float aa = 0.60 * pixel / radius;
    float edge = distance / pixel;
    float edgeAA = 0.60;
    float inside = 1.0 - smoothstep(-edgeAA, edgeAA, edge);
    vec4 lens = vec4(0.0);

    // 取展开面板的蓝灰为底色。内侧暗线压住白底，钢蓝亮边托住暗底。
    lensOver(lens, PANEL_BASE_RGB + vec3(0.035, 0.045, 0.060) * (0.5 + 0.5 * q.y),
             0.76 * inside);
    float bevel = (edge + 2.0) / 0.94;
    lensOver(lens, vec3(0.09, 0.13, 0.18), 0.62 * exp(-bevel * bevel) * inside);
    float innerRim = (edge + 2.75) / 0.78;
    lensOver(lens, vec3(0.73, 0.82, 0.91), 0.22 * exp(-innerRim * innerRim) * inside);
    float facing = clamp(0.55 + dot(q, vec2(-0.19, 0.18)), 0.0, 1.0);
    float rim = (edge + 0.78) / 0.86;
    vec3 steel = mix(vec3(0.46, 0.57, 0.69), vec3(0.91, 0.95, 0.99), facing);
    lensOver(lens, steel, 0.90 * exp(-rim * rim) * inside);
    float outer = (edge + 0.13) / 0.48;
    lensOver(lens, vec3(0.34, 0.44, 0.55), 0.59 * exp(-outer * outer) * inside);

    // 四角共享同一条圆角路径。折叠坐标后绘制一次，横竖等长并指向圆心。
    vec2 f = abs(q);
    vec2 turn = vec2(0.441);
    float segment = min(sdSegment(f, vec2(0.192, 0.52), vec2(turn.x, 0.52), 0.0),
                        sdSegment(f, vec2(0.52, 0.192), vec2(0.52, turn.y), 0.0));
    vec2 arc = f - turn;
    float stroke = segment;
    if (arc.x >= 0.0 && arc.y >= 0.0) {
        stroke = min(stroke, abs(length(arc) - 0.079));
    }
    lensOver(lens, vec3(0.22, 0.31, 0.40), 0.94 * (1.0 - smoothstep(0.065 - aa, 0.065 + aa, stroke)));
    float frost = 1.0 - smoothstep(0.044 - aa, 0.044 + aa, stroke);
    vec3 glassWhite = mix(vec3(0.67, 0.76, 0.84), vec3(0.93, 0.96, 0.98),
                         1.0 - smoothstep(0.006, 0.044, stroke));
    lensOver(lens, glassWhite, 0.98 * frost);

    // 箭翼关于 45° 轴镜像。短箭尾给左下框角留出净空，尖端落在圆心。
    vec2 arrow = vec2(abs(q.x - q.y), -(q.x + q.y)) * 0.70710678;
    vec2 shoulder = vec2(0.183, 0.356);
    float triangle = min(sdSegment(arrow, vec2(0.0, 0.027), shoulder, 0.0),
                         sdSegment(arrow, shoulder, vec2(0.0, shoulder.y), 0.0));
    if (arrow.y <= shoulder.y && arrow.x <= (arrow.y - 0.027) * shoulder.x / (shoulder.y - 0.027)) {
        triangle = -triangle;
    }
    float tail = sdSegment(arrow, vec2(0.0, 0.322), vec2(0.0, 0.454), 0.058);
    float pointer = min(triangle - 0.012, tail);
    float focus = dot(q, q);
    // 扩散半径在上一版基础上再乘 1.4，径向衰减按半径平方换算。
    const float glowRadiusScale = 1.96;
    float halo = exp(-focus * (48.0 / (glowRadiusScale * glowRadiusScale)));
    lensOver(lens, vec3(0.42, 0.86, 0.88), 0.43 * halo);
    lensOver(lens, vec3(0.81, 0.98, 0.98), 0.95 * (1.0 - smoothstep(0.025 - aa, 0.025 + aa, pointer)));
    lensOver(lens, vec3(0.075, 0.15, 0.23), 1.0 - smoothstep(-aa, aa, pointer));
    float coreLight = 0.988 * exp(-focus * 420.0);
    // 光心接近白色，增加曝光并平滑压缩高光，保留亮点的渐变。
    float exposedCore = 1.0 - pow(1.0 - coreLight, 1.3);
    lensOver(lens, vec3(0.83, 1.0, 0.98), exposedCore);
    return lens;
}

void main() {
    vec2  uv     = v_uv;
    float aspect = u_resolution.x / u_resolution.y;

    // 等比坐标：p 中 1 个单位在两个方向上等长
    vec2 p = (uv - 0.5) * 2.0;
    p.x *= aspect;

    // 玻璃层边界 = 一块可动的圆角矩形。全屏态它就是视口矩形本身（直角、贴合屏幕形状），
    // 由 Python 传 (0, 0, aspect, 1.0) 和半径 0 进来。
    //
    // 半径 0 时 sdRoundRect 逐位退化成 sdBox：d = abs(p) - b，返回
    // min(max(d.x,d.y),0) + length(max(d,0)) - 0.0 —— 和 sdBox 的加法项顺序相反，
    // 但浮点加法可交换、减 0 精确，所以全屏态与改之前逐像素一致。这是回归基线。
    vec2  frameC   = u_frame.xy;
    vec2  halfSize = u_frame.zw - EDGE_INSET;
    float d = sdRoundRect(p - frameC, halfSize, u_radius);

    // 一个逻辑像素 / 一毫米 在 p 空间中的长度
    float px   = 2.0 / u_resolution.y;
    float mm   = px * u_px_per_mm;
    float rimW = mm * RIM_MM;

    // ---------- 显形条件：光标靠近边界 ----------
    vec2 m = (u_mouse / u_resolution - 0.5) * 2.0;
    m.x *= aspect;
    m.y = -m.y; // 反转鼠标 Y 轴

    // 光标到边界的距离（屏幕内、外都取绝对值），远离边界 → proximity 归零
    float mDist     = abs(sdRoundRect(m - frameC, halfSize, u_radius));
    float proximity = 1.0 - smoothstep(0.0, REVEAL_RANGE, mDist);

    // 光斑沿边界衰减，只在光标正下方附近最亮
    vec2  toP  = p - m;
    float core = exp(-dot(toP, toP) / (2.0 * REVEAL_SIGMA * REVEAL_SIGMA));

    // 显形强度：光标贴近边界 + 靠近光标的位置，两个条件同时成立才亮
    float localCursor = proximity * (CORE_AMT * core + SPREAD_AMT);

    // ---------- 收缩态：常态微亮 + 一条过心的亮带顺时针扫过 ----------
    //
    // 先理解这条带"长什么样"，不然调参一定调错：local 被 aLight / aSoft / aDark /
    // aBody / aInner 全部乘一遍，而这五项又各自被边界门控在离框 3 毫米内。
    // 所以框内部完全透明，这条带**不是**一条横穿玻璃的可见线，
    // 而是「环上哪里亮」的调制：带子扫过去时，环被照亮的那一段显形。
    //
    // 一条直线穿过矩形边界恰好交两点，所以「一条带」在环上就是两个亮斑。
    // 关键在这条线过不过框心：
    //
    //   abs(u)       → 线过框心。两个交点关于框心**中心对称**，隔着框心相对；
    //                  转到与对角线重合时，正好压在**对角的那两个角**上。
    //                  这就是要的"对角发光"。
    //   abs(u - 0.5) → 线偏心。两个交点**不对称**（一上一下错开），
    //                  是"一道光扫过玻璃"，不是对角。走过一次弯路，别再退回去。
    //
    // 对称还有个能直接量出来的后果：图案周期是**半圈**，不是整圈。
    // 因为 abs(u) 在 dir → -dir 下不变，所以相位 0 和相位 0.5 画出来的
    // 亮斑位置完全相同（_bands.py 实测）。配合 TURNS_PER_SEC = 0.11，
    // 视觉周期 = 9.1 秒 / 2 ≈ 4.55 秒。
    //
    // 更早的写法是 abs(abs(u) - 0.5)：镜像对称的两条带（±0.5 各一条），
    // 每条交两点、共 4 个亮斑，看起来是两根竖柱（_bands.py 实测 8 个相位恒为 4 个亮区）。
    //
    // 用 abs(u) 而不是 fract：fract 在绕回处有硬接缝，而
    // exp(-u^2 / 2w^2) 在接缝外并不为零，会留下一道能看见的刀口。
    //
    // 半对角线归一化：不归一化的话，同一个参数在大选区上出现很多条带、
    // 在小选区上一条都看不见。
    float ang  = -u_phase * TAU;          // 负号 = 顺时针（p 空间 y 向上）
    vec2  dir  = vec2(cos(ang), sin(ang));
    float span = length(u_frame.zw);
    float u    = dot(p - frameC, dir) / span;
    float dv   = abs(u);
    float band = exp(-dv * dv / (2.0 * WHIRL_W * WHIRL_W));

    // mix 的第三项为 0 时结果严格等于第一项（a*1.0 + b*0.0 = a），
    // 所以全屏态逐位不变。这是回归基线，不能改成 if 分支——分支会把
    // 收缩过程中的交叉淡入变成硬切。
    float local = mix(localCursor, WHIRL_BASE + WHIRL_AMT * band, u_shrink);

    // ---------- 光带与色散 ----------
    // 三档偏移的遮罩代替采样背景做色散：窗口是透明的，采样不到身后的桌面
    float rim  = 1.0 - smoothstep(0.0, rimW, abs(d));
    float rimO = 1.0 - smoothstep(0.0, rimW, abs(d - px * 0.9)); // 偏屏幕外侧
    float rimI = 1.0 - smoothstep(0.0, rimW, abs(d + px * 0.9)); // 偏屏幕内侧

    vec3 lightCol = vec3(0.92, 0.96, 1.00);        // 玻璃受光基色（冷白）
    lightCol.r = clamp(lightCol.r + (rimO - rim) * FRINGE_AMT, 0.0, 1.0);
    lightCol.b = clamp(lightCol.b + (rimI - rim) * FRINGE_AMT, 0.0, 1.0);

    float aLight = clamp(rim * local, 0.0, 0.92);
    vec3  cLight = lightCol;

    // 向内侧渗透的柔光，暗示这里有一层介质。
    //
    // 后面那个 gate 不是可有可无的：max(-d, 0) 在框外恒为 0，也就是"离边界 0 毫米"，
    // 柔光会在框外整片按满值亮起。全屏态框外正好是屏幕外，永远渲染不到，所以一直
    // 没暴露；收缩态框外就摊在桌面上，整块屏幕会糊上一层 14% 的白。
    // gate 在 d <= 0 上严格等于 1，而全屏态渲染到的每个像素都满足 d < 0
    // （边界在 uv=0/1，像素中心严格在里侧），所以全屏态逐位不变。
    float softMask = (1.0 - smoothstep(0.0, mm * SOFT_MM, max(-d, 0.0)))
                   * (1.0 - smoothstep(0.0, mm * 0.10, max(d, 0.0)));
    float aSoft    = softMask * local * SOFT_REL;
    vec3  cSoft    = vec3(0.72, 0.84, 1.00);

    // 紧贴光带内侧的极窄暗线：亮背景上靠它才能看出玻璃的轮廓
    float tDark    = max(-d, 0.0) / (mm * DARK_MM);
    float darkMask = (1.0 - smoothstep(0.0, 1.0, tDark)) * smoothstep(0.0, 0.45, tDark);
    float aDark    = darkMask * local * DARK_AMT;
    vec3  cDark    = vec3(0.0);

    // ---------- 玻璃板截面：外层光带与 3 毫米第二层线之间那层"介质" ----------
    // t: 0 在外层光带上，1 在第二层线上。
    // max(-d, 0) 就是"到屏幕边界的真实距离"，对矩形来说它的等值线恰好是直角内缩矩形
    // （不是 d 加常数那种会把四角做成弧线的近似），所以这个坐标本身就是直角的，
    // 不用再求一次 SDF；真正需要重新求 SDF 的是下面那条 3 毫米亮线。
    float t = clamp(max(-d, 0.0) / (mm * INNER_MM), 0.0, 1.0);

    // 单指数衰减：光从外侧界面射入介质，贴边最亮，往里单调变暗，没有第二个特征。
    // 指数在构造上永远不跨零，再叠一道显式地板 BODY_FLOOR 做双保险——
    // 上一轮的教训是带子中段塌到 alpha 8，深色底上等于隐形，
    // 整条带子会裂成两根互不相干的发丝线。
    float bodyShape = mix(BODY_FLOOR, 1.0, exp(-BODY_FALL * t));
    // 两端各收一次口：贴边收到 0，外层光带的峰值就一点不受影响；
    // 第二层线处收到 0，线才站得住，余晖也不会渗进屏幕内部
    float bodyWin  = smoothstep(0.0, BODY_TAPER, t)
                   * (1.0 - smoothstep(BODY_EXIT, 1.0, t));

    float aBody = clamp(BODY_AMT * bodyShape * bodyWin * local, 0.0, 1.0);

    // 色偏漂移：光从外侧那个玻璃-空气界面射入，越靠近入射面越偏冷青，往内回中性。
    // 刻意做成单侧单调，不用 cos(2πt)：那等于在带子里放一个周期正好等于带宽的
    // 色相振荡，四条边加起来就是八段对称的冷青缝——唯一能被人"数出来"的残留结构。
    float cool  = 1.0 - smoothstep(0.0, COOL_SPAN, t);
    vec3  cBody = vec3(0.93, 0.965, 1.00);
    cBody.r = clamp(cBody.r - BODY_TINT * cool, 0.0, 1.0);        // 端部抽红 → 偏冷青
    cBody.g = clamp(cBody.g - BODY_TINT * 0.30 * cool, 0.0, 1.0); // 绿只微调，免得偏成纯蓝

    // ---------- 合成（预乘 alpha，从底层到顶层）----------
    // 介质垫在最底下，内侧暗线压在上面：于是暗线是玻璃内部的一道分界，
    // 而不是浮在表面的一条黑线
    vec3  rgb = cBody * aBody;
    float a   = aBody;

    rgb = cDark * aDark + rgb * (1.0 - aDark);
    a   = aDark + a * (1.0 - aDark);

    rgb = cSoft * aSoft + rgb * (1.0 - aSoft);
    a   = aSoft + a * (1.0 - aSoft);

    rgb = cLight * aLight + rgb * (1.0 - aLight);
    a   = aLight + a * (1.0 - aLight);

    // ---------- 3 毫米处的第二层玻璃：像玻璃板背面那层二次反射 ----------
    //
    // 必须重新求 SDF，不能拿 d 加偏移量：SDF 加常数等价于给形状倒圆角，
    // 会把这条线在四角做成弧线。而且必须是"同一个圆角矩形内缩 iOff、半径也减 iOff"
    // （SDF 腐蚀的正确形式），不是"外沿圆角、内沿直角"——后者会让环在圆角处
    // 被掐断直至消失，因为圆角半径 r 沿对角线吃掉 r*(sqrt(2)-1) 的厚度，
    // r=12mm 时高达 5mm，比 3mm 环厚还大。这样写，环厚处处精确等于 3 毫米。
    //
    // max(..., 0.0) 不能省：半径小于 iOff 时内缩后的形状就是直角矩形，
    // max 负值会让 sdRoundRect 变成一个非法（自交）的形状。
    float iOff = mm * INNER_MM;
    float d2   = sdRoundRect(p - frameC, halfSize - vec2(iOff),
                             max(u_radius - iOff, 0.0));

    float gap   = abs(d2);
    float line  = 1.0 - smoothstep(0.0, rimW, gap);
    float halo  = 1.0 - smoothstep(0.0, mm * INNER_HALO_MM, gap);
    // 用偏移遮罩做色散，让这一层也带着玻璃的色边。但只给外层光带一半的强度：
    // 两层都满色散就是两条彩虹，那是"杂"的主要来源之一；外层才是玻璃的签名边，
    // 内层只是一次内部反射，颜色该收着
    float lineO = 1.0 - smoothstep(0.0, rimW, abs(d2 - px * 0.9));
    float lineI = 1.0 - smoothstep(0.0, rimW, abs(d2 + px * 0.9));

    vec3 innerCol = vec3(0.88, 0.93, 1.00);
    innerCol.r = clamp(innerCol.r + (lineO - line) * INNER_FRINGE, 0.0, 1.0);
    innerCol.b = clamp(innerCol.b + (lineI - line) * INNER_FRINGE, 0.0, 1.0);

    float aInner = clamp((line * INNER_AMT + halo * INNER_HALO_AMT) * local, 0.0, 0.85);
    rgb = innerCol * aInner + rgb * (1.0 - aInner);
    a   = aInner + a * (1.0 - aInner);

    // ---------- 拖拽中的选区预览框 ----------
    // 强度独立于 local：框选时用户必须看得见自己拉到哪了，不能跟着光标显形一起消失。
    // 只画亮边和外扩柔光，刻意不填内部——被指引的区域必须保持干净，
    // 哪怕在拖拽阶段也不给任何 alpha（这是硬不变量，验证脚本会逐像素查）。
    if (u_sel.z > 0.0) {
        float sd    = sdRoundRect(p - u_sel.xy, u_sel.zw, mm * 1.2);
        float sLine = 1.0 - smoothstep(0.0, mm * 0.45, abs(sd));
        float sGlow = 1.0 - smoothstep(0.0, mm * 2.5,  abs(sd));
        float sA    = clamp(sLine * 0.60 + sGlow * 0.10, 0.0, 1.0);
        vec3  sCol  = vec3(0.62, 0.86, 1.00);
        rgb = sCol * sA + rgb * (1.0 - sA);
        a   = sA + a * (1.0 - sA);
    }

    // ---------- 顶部关闭按钮（只在鼠标进入热区时显形）----------
    if (u_button > 0.001) {
        vec2  bc = vec2(0.0, 1.0 - px * (BTN_TOP_PX + BTN_H_PX * 0.5));
        vec2  bq = p - bc;
        float db = sdRoundRect(bq, vec2(BTN_W_PX, BTN_H_PX) * 0.5 * px, BTN_R_PX * px);

        // 药丸底
        float pillA = (1.0 - smoothstep(0.0, px * 0.8, db)) * u_button * 0.80;
        rgb = vec3(0.10, 0.12, 0.16) * pillA + rgb * (1.0 - pillA);
        a   = pillA + a * (1.0 - pillA);

        // 药丸边缘一道冷光，让按钮在深色背景上也有轮廓
        float edgeA = (1.0 - smoothstep(0.0, px * 1.4, abs(db))) * u_button * 0.45;
        rgb = vec3(0.80, 0.88, 1.00) * edgeA + rgb * (1.0 - edgeA);
        a   = edgeA + a * (1.0 - edgeA);

        // x 图标
        float arm = px * 5.0, th = px * 1.3;
        float l1  = sdSegment(bq, vec2(-arm, -arm), vec2(arm,  arm), th);
        float l2  = sdSegment(bq, vec2(-arm,  arm), vec2(arm, -arm), th);
        float xA  = (1.0 - smoothstep(0.0, px * 0.7, min(l1, l2))) * u_button * 0.95;
        rgb = vec3(1.0) * xA + rgb * (1.0 - xA);
        a   = xA + a * (1.0 - xA);
    }

    // 磨砂染色层要用的量。**在这里先摆一个 0**，真正的合成放到 main() 结尾 ——
    // 原因见下面 ball 那一段和结尾那一段的注释：染色必须是最上面一层。
    float tintA = 0.0;

    // ---------- 悬浮球 / 展开后的功能面板 ----------
    // 和顶部关闭按钮同一套画法：sdRoundRect 打底 + 分层预乘 alpha 从外往内合成。
    // 形状完全由 Python 决定（球 / 搜索框 / 面板三态共用同一条插值），这里不区分阶段。
    if (u_ball.z > 0.0 && u_ball_a > 0.001) {
        vec2  qq = p - u_ball.xy;
        float dq = sdRoundRect(qq, u_ball.zw, u_ball_r);

        // ⚠️ 这一层**不在这里合成**，只把它的覆盖率算出来，留到 main() 结尾再叠。
        //
        // 为什么不能在这儿叠 —— 这里踩过一个坑，量出来了：
        // 上面那几层用的是**预乘**写法 rgb = C*A + rgb*(1-A)（它就是预乘 over 的精确
        // 形式，不是近似），rgb 里存的是"已经乘过 alpha 的颜色" V，结尾
        // FragColor = vec4(rgb * a, a) 再乘一次 a。整套常量都是对着这个 ×A² 调出来的，
        // 所以相机行事是错的。
        // 而这一层的 A（tA）只有 0.10，照抄预乘写法会得到 tA² ≈ 0.01 —— 实测黑底上
        // 只有 2.00 灰阶，等于压根没画。这就是"面板看不见染色"的根因。
        //
        // 修法是让它走**直通** alpha 的 over：除以 aN，让 straight rgb 停在 1.0，
        // 输出 (1.0 × 0.10, 0.10)，黑底上 25 灰阶、透光 90%。
        // 但**一除就把 rgb 的语义换了**：从"预乘"变成"直通"。而它后面还有 8 层
        // （柔光 / 暗底 / 内侧细线 / 边缘冷光 / 呼吸环 / 手指 / ✕）仍按预乘去读这个
        // rgb —— 于是它们会把直通的 1.0 当成"已经乘过 alpha 的颜色"整个吞进去。
        // 实测（_tintprobe.py，纯黑底、板子留在原位、frost 1↔0 两张相减，只剩染色）：
        //    面板内部  59.52 - 38.52 = +21.00   ← 对的
        //    ✕ 笔画    215.00 - 179.92 = +35.08  ← ✕ 本来就亮，10% 白纱最多 +3~4
        //    边缘光环   95.80 - 57.78 = +38.02  ← 同上
        // 痕迹比本体还大 1.67 倍，只可能是语义混用。所以这一层的合成**必须挪到最后**，
        // 让后面没有任何层再读到被改过的 rgb。
        //
        // 判据跟**看得见的**边界走，也就是上面那个弧形 dq。
        //
        // 这里原先用的是方角矩形（r=0），理由是"底下那块模糊是按窗口矩形糊的，
        // 染色得严丝合缝填满同一个矩形"。那个理由现在**不成立**了：模糊窗口已经改成
        // 弧的内接矩形（见 BALL_BAND_K），窗口整个缩在弧里面，弧以外根本没有模糊。
        // 染色跟 dq 走才对得上看得见的边界；窗口和弧之间那一圈缺口由玻璃斜边盖住。
        // ★ 合仓（2026-10-07）：模糊窗口不存在（红线②）⇒ "填满窗口矩形"那条路在合仓
        //   从根上就没有了；染色跟 dq 走是唯一解。
        tintA = (1.0 - smoothstep(0.0, px, dq)) * u_ball_a * u_frost * FROST_TINT;

        // 球外柔光：让它贴在任何壁纸上都有轮廓可辨
        float gA = (1.0 - smoothstep(0.0, BALL_GLOW_PX * px, abs(dq))) * u_ball_a * (1.0 - u_ball_icon) * 0.10;
        rgb = vec3(0.72, 0.84, 1.00) * gA + rgb * (1.0 - gA);
        a   = gA + a * (1.0 - gA);

        // 球心暗底随图标加强，向边缘渐隐，展开成面板时退场。
        float cA = (1.0 - smoothstep(-BALL_CORE_PX * px, 0.0, dq)) * 0.26
                 * u_ball_a * (1.0 - u_ball_panel) * (1.0 - u_ball_icon);
        rgb = vec3(0.06, 0.08, 0.12) * cA + rgb * (1.0 - cA);
        a   = cA + a * (1.0 - cA);

        // 面板底板（第四轮）：给面板里的字垫一层灰，解决亮壁纸上字发糊。
        // 为什么要有它、灰度和浓度取多少，见上面 PANEL_BASE_* 那两行常量。
        //
        // 三条位置约束，动它之前先看：
        //   ① 形状跟 **dq** 走，和看得见的弧边界严丝合缝。用矩形（r=0）的话弧以外
        //      那四个小角会各露出一块灰 —— 和染色层当初踩的是同一个坑（见上面那段）。
        //   ② 门控用 **u_frost**，跟玻璃斜边、以及 Python 侧那个排版子控件的显隐门
        //      **同一个量**：字什么时候浮出来，字后面的灰就什么时候浮出来，
        //      不会出现"灰底先到、字后到"的中间帧。
        //      不用 u_ball_panel 是因为那个管的是 ✕，从 v=0.5 就开始升，那会儿字还没影。
        //   ③ 位置在玻璃斜边**之前** —— 斜边、内侧细线、边缘冷光、✕ 都要压在它上面，
        //      "这是个玻璃壳"的那圈边才留得住，风格不断。
        //
        // 走预乘写法，和这一块里其它层一致（**不能**照抄染色那处的直通写法）。
        float pA = (1.0 - smoothstep(0.0, px, dq)) * u_ball_a * u_frost * PANEL_BASE_A;
        rgb = PANEL_BASE_RGB * pA + rgb * (1.0 - pA);
        a   = pA + a * (1.0 - pA);

        // ---------- 玻璃斜边：盖住弧和模糊窗口之间那一圈缺口 ----------
        // 模糊窗口是弧的内接矩形（见 BALL_BAND_K 那段），所以从弧往内 δ 宽的一圈
        // **没有模糊** —— 底下的桌面在那儿是原样清晰的。这一层就是拿来盖它的。
        //
        // 三条设计约束，缺一条都会露馅：
        //   ① 往内加厚，到**内边界**（正好是模糊窗口的边界）≈ 不透明。
        //      这一下是必须的：内边界上压着"糊 / 不糊"那条硬线，盖不住的话
        //      面板里会浮出一个方角的内框，比原来的方角还难看。
        //   ② 外缘薄。厚到边上去就成了给面板套了一圈框。
        //   ③ 撒颗粒。不然它读起来是一块刷白的漆，跟旁边的磨砂玻璃不是一种材料。
        //
        // 门控是 u_frost 且阈值和 Python 侧 _sync_plate 的 `_frost > 0.001` **同一个**：
        // 板子没上屏就不该有这条边。走的是预乘写法，和这块代码里其它层一致
        // （**不能**用染色那处的直通写法 —— 见上面 tintA 和 main() 结尾两段注释）。
        // ★ 合仓（2026-10-07）：模糊窗口/_sync_plate 不存在（红线②）⇒ 上文"盖缺口/
        //   对齐窗口"那半不适用；斜边的视觉（往内加厚 + 颗粒）照旧，dPx 按同一算式算。
        if (u_frost > 0.001) {
            // 窗口内缩 δ，逻辑像素取整。式子和取整方式都必须和 Python 侧
            // `_sync_plate` 里那行逐字一致（那儿是 int()，这儿是 floor()）——
            // 差一点，斜边的满强度点就和窗口边界错开，那条「糊 / 不糊」的硬线会露出来。
            // u_ball_r 已经是 r×px，所以 u_ball_r/px 就是 r 本身（逻辑像素）。
            // max(..., px) 只是防 r 极小时除零，正常尺寸下取不到。
            float dPx = max(floor(u_ball_r / px * BALL_BAND_K + BALL_BAND_PAD_PX) * px, px);
            // t：dq 从 0（弧）走到 -dPx（窗口边界）时 0 → 1。斜边就是在这段里长厚的。
            // smoothstep 让它在弧那头更薄、靠近边界才厚起来 —— 不然读起来像套了个框。
            float t = clamp(-dq / dPx, 0.0, 1.0);
            // **两头都要夹住**，少一头就是一个填满整块面板的 bug：
            //   outer —— 弧以外归零。不夹的话 t 在弧外被 clamp 成 0，外缘那 0.10
            //     会一直铺到屏幕边上，整屏蒙一层薄纱。
            //   inner —— 淡出。不夹的话 t 在内侧**恒等于 1**，0.92 的颗粒会一路铺满
            //     整个面板内部（踩过一次：黑底上量到 180 灰阶，放大图里整块面板
            //     是一层静电噪声）。
            // 淡出的起点必须是**窗口边界本身**（-dPx）：那一点压着模糊的硬线，
            // 到那儿必须是满强度；提前开始淡就等于把硬线让出来。
            float outer = 1.0 - smoothstep(0.0, px, dq);
            float inner = smoothstep(-dPx - BALL_BAND_FADE_PX * px, -dPx, dq);
            float bA = mix(BALL_BAND_OUT_A, BALL_BAND_IN_A, smoothstep(0.0, 1.0, t))
                     * outer * inner * u_ball_a * u_frost;
            // 颗粒锚在 qq（面板局部坐标）而不是 p：锚在 p 上等于锚在屏幕上，
            // 面板一挪窝颗粒会相对面板游动。用平滑噪声，不用 hash21（见上面的说明）。
            float g = vnoise21(qq / (px * BALL_BAND_CELL_PX));
            bA *= (1.0 - BALL_BAND_GRAIN) + BALL_BAND_GRAIN * g;
            rgb = vec3(0.82, 0.90, 1.00) * bA + rgb * (1.0 - bA);
            a   = bA + a * (1.0 - bA);
        }

        // 内侧细线：把 dq 往内推 BALL_INNER_PX 再取一次峰，暗示这是个有厚度的玻璃壳
        float nA = (1.0 - smoothstep(0.0, px * 0.9, abs(dq + BALL_INNER_PX * px)))
                 * u_ball_a * (1.0 - u_ball_icon) * 0.20;
        rgb = vec3(0.80, 0.90, 1.00) * nA + rgb * (1.0 - nA);
        a   = nA + a * (1.0 - nA);

        // 边缘冷光
        float eA = (1.0 - smoothstep(0.0, mix(BALL_EDGE_PX, 0.9, u_ball_icon) * px, abs(dq)))
                 * u_ball_a * (1.0 - u_ball_icon) * 0.90;
        rgb = vec3(0.82, 0.90, 1.00) * eA + rgb * (1.0 - eA);
        a   = eA + a * (1.0 - eA);

        // 按住 / 录音：一圈向外呼吸的环。「在呼吸」这件事由 Python 用时间算好塞进
        // u_ball_p —— 着色器里没有任何时间量，所以同一输入永远画出同一张图，
        // 量测脚本才能对着某一张图说清楚它是什么。
        if (u_ball_p > 0.001) {
            float ring = 1.0 - smoothstep(0.0, px * 1.8, abs(dq - (4.0 + 5.0 * u_ball_p) * px));
            float rA = ring * u_ball_p * 0.75;
            rgb = vec3(0.62, 0.86, 1.00) * rA + rgb * (1.0 - rA);
            a   = rA + a * (1.0 - rA);
        }

        if (u_ball_icon > 0.001 && dq < px) {
            float radius = max(px, min(u_ball.z, u_ball.w));
            vec4 lens = launcherLens(qq, radius, dq, px) * (u_ball_icon * u_ball_a);
            float combined = lens.a + a * (1.0 - lens.a);
            rgb = (lens.rgb + rgb * a * (1.0 - lens.a)) / max(combined, 1e-6);
            a = combined;
        }

        // 面板右上角的关闭 ✕。中心点取 u_ball_x —— 和 Python 的命中判定是同一个点，
        // 不在这里另算一遍，否则迟早变成「看得见但点不中」
        if (u_ball_panel > 0.001) {
            vec2  xq = (p - u_ball_x) / px;
            float x1 = sdSegment(xq, vec2(-9.0, -9.0), vec2(9.0,  9.0), 1.6);
            float x2 = sdSegment(xq, vec2(-9.0,  9.0), vec2(9.0, -9.0), 1.6);
            float qA = (1.0 - smoothstep(0.0, 0.8, min(x1, x2))) * u_ball_panel * 0.85;
            rgb = vec3(0.90, 0.95, 1.00) * qA + rgb * (1.0 - qA);
            a   = qA + a * (1.0 - qA);
        }
    }

    // ---------- 小目标箭头（AI 答到小目标时的"看这里"记号）----------
    // 几何全在 Python 摆好（`overlay._set_arrow`）：这里只吃两个点。尺寸走上面的
    // ARROW_* 常数。
    // ★ 画序（两条都是硬的，动之前先看）：
    //   · 在球/面板**之后** —— 箭头是"屏上记号"，小目标贴着面板时不能被面板吃掉；
    //   · 在染色层**之前** —— 染色走直通 alpha，后面不能再有层按预乘读 rgb
    //     （见 tintA 那两段）。
    // ★ α 乘 u_shrink：随框一起淡入，展开时随框淡出；清屏（截图前）**结构性**
    //   消失 —— shrink = 0 ⇒ α = 0，与"箭头状态位是什么"无关，不靠谁记得清。
    float aArrow = u_arrow_a * u_shrink;
    vec2  aTail  = u_arrow.xy;
    vec2  aHead  = u_arrow.zw;
    vec2  aAxis  = aHead - aTail;
    float aLen   = length(aAxis);
    // 两点重合/近重合 = 没有箭头（renderer 在没箭头时传全 0）。这道门必须比
    // "两点不等"严一点：sdSegment 对零长线段会算出 0/0 ⇒ 整支不画。
    if (aArrow > 0.001 && aLen > px) {
        vec2  aDir  = aAxis / aLen;
        vec2  aPerp = vec2(-aDir.y, aDir.x);

        float aHw     = mm * ARROW_W_MM;            // 笔画半宽
        float aSpread = aHw * ARROW_HEAD_SPREAD_K;  // 头展宽（垂直于杆）
        float aBack   = aHw * ARROW_HEAD_BACK_K;    // 头回折（沿杆往尾方向）

        // 杆 + "V"头（两笔）。三段取 min = 并集，折角处不会露缝
        float dArrow = min(sdSegment(p, aTail, aHead, aHw),
                           min(sdSegment(p, aHead, aHead - aDir * aBack + aPerp * aSpread, aHw),
                               sdSegment(p, aHead, aHead - aDir * aBack - aPerp * aSpread, aHw)));

        // 配方与 u_sel 同一套（细亮线 + 外扩柔光）、同一个蓝：它是"记号"家族的一员，
        // 不该看起来像另一种元素
        float aIn = clamp((1.0 - smoothstep(0.0, px * 0.7, dArrow)) * 0.60
                        + (1.0 - smoothstep(0.0, aHw * 2.5, dArrow)) * 0.10, 0.0, 1.0) * aArrow;
        vec3  aCol = vec3(0.62, 0.86, 1.00);
        rgb = aCol * aIn + rgb * (1.0 - aIn);
        a   = aIn + a * (1.0 - aIn);
    }

    // ---------- 磨砂染色：整幅画的**最上面**一层 ----------
    // 必须放在这里，不能夹在 ball 那一段中间。这一层走直通 alpha 的 over（除以 aN），
    // 会把 rgb 的语义从"预乘"换成"直通"；只要它后面还有层按预乘去读，那层就会把
    // 直通的 1.0 当成"已乘过 alpha 的颜色"整个吞进去 —— 实测（_tintprobe.py）
    // ✕ 笔画上的痕迹从本该 +3~4 灰阶变成 +35.08，边缘光环 +38.02，都比染色本体
    // （+21.00）还大。放到结尾，后面没有任何层再读 rgb，这个语义切换就不会外溢。
    //
    // 合成的对象是**屏幕值** S = rgb * a（也就是结尾那次 ×a 之后真正落到屏上的量），
    // 不是 rgb 本身 —— 拿 rgb 去合成会再被那个 ×A² 的约定压一次，又回到 2 灰阶。
    // 展开来就是严格的 over：tintA 的白叠在"整摞东西已经算完的结果"之上。
    //
    // tintA = 0 时整块跳过（不是算一遍等于原值，是**真的不进这段代码**），
    // 所以全屏态和球态与改动前**逐位相同**，不留一点浮点残差。
    if (tintA > 0.0) {
        vec3  S  = rgb * a;
        float aN = tintA + a * (1.0 - tintA);
        S  = vec3(1.0) * tintA + S * (1.0 - tintA);
        rgb = S / max(aN, 1e-5);
        a   = aN;
    }

    // 预乘 alpha 输出。写成 vec4(rgb, a) 会让光带亮到离谱
    FragColor = vec4(rgb * a, a);
}
"""

# 环厚（毫米）。从着色器源码里读，不另外写一个常量：
# Python 这边要靠它算"选区往外扩多少"，写两遍迟早漂移，而漂移的表现是
# 「第二层玻璃线不再落在选区边界上」——偏移量还随分辨率变，极难查。
INNER_MM = float(re.search(r"const float INNER_MM\s*=\s*([0-9.]+)", FRAGMENT_SHADER).group(1))

# 球外柔光的半宽（逻辑像素）。同样从着色器源码里读，理由和 INNER_MM 一样：
# 验证脚本要拿它算"球的足迹"（v1 的 (c) 断言：带球时的非零差异像素必须落在足迹内），
# 手抄一遍就会在有人调参之后悄悄对不上，而表现是"验证忽然开始误报"。
# 它比球壳本身大，所以足迹 ≠ 球的矩形 —— 这个差值正是柔光。
BALL_GLOW_PX = float(re.search(r"const float BALL_GLOW_PX\s*=\s*([0-9.]+)", FRAGMENT_SHADER).group(1))

# 玻璃斜边的两个常量，同样从着色器源码里读回来（和 INNER_MM 一个道理）。
# `_sync_plate()` 要靠它们算**模糊窗口相对弧要缩多少** —— 那个缩进量必须和着色器
# 画斜边用的 δ 逐位一致，否则弧和窗口之间会露一条没盖住的糊边，而且随圆角半径变。
# ★ 合仓（2026-10-07）：`_sync_plate` 不落地（红线②）⇒ 这两个读回暂无消费者；
#   留着是给"δ 式两边必须逐位一致"这条纪律一个活的锚点（将来谁要用 δ，从这里取，
#   别再手抄一份），也供验证台参考。
BALL_BAND_K      = float(re.search(r"const float BALL_BAND_K\s*=\s*([0-9.]+)",
                                   FRAGMENT_SHADER).group(1))
BALL_BAND_PAD_PX = float(re.search(r"const float BALL_BAND_PAD_PX\s*=\s*([0-9.]+)",
                                   FRAGMENT_SHADER).group(1))

# 小目标箭头的尺寸，同样从着色器源码里读回来（和 INNER_MM 一个道理）：
# `_set_arrow` 要用这几个数判"整支箭头在屏内 / 不压住框"，而判据必须用**画出来的那份**
# 尺寸 —— 两处各写一遍，漂移的表现是"看着在屏内、其实尖端露在屏外"。
# ★ ARROW_LEN_MM 着色器自己不读（两点由 Python 摆好）。读回来只是因为摆位要用它，
#   而它和另外三个同住一个参数块 —— 不在这儿再抄一份数字。
ARROW_W_MM          = float(re.search(r"const float ARROW_W_MM\s*=\s*([0-9.]+)",
                                      FRAGMENT_SHADER).group(1))
ARROW_HEAD_SPREAD_K = float(re.search(r"const float ARROW_HEAD_SPREAD_K\s*=\s*([0-9.]+)",
                                      FRAGMENT_SHADER).group(1))
ARROW_HEAD_BACK_K   = float(re.search(r"const float ARROW_HEAD_BACK_K\s*=\s*([0-9.]+)",
                                      FRAGMENT_SHADER).group(1))
ARROW_LEN_MM        = float(re.search(r"const float ARROW_LEN_MM\s*=\s*([0-9.]+)",
                                      FRAGMENT_SHADER).group(1))

# 玻璃框阳角的圆角，按选区尺寸取比例。上限不是审美选择：圆角半径 r 沿对角线
# 会吃掉 r*(sqrt(2)-1) 的环厚，r=12mm 时高达 5mm，比 INNER_MM 还大——
# 上限同时压住了"玻璃在选区四角压进去多深"（见 plan 的「已知代价」）。
RADIUS_REL    = 0.15
RADIUS_MAX_MM = 12.0


def smoothstep(a: float, b: float, x: float) -> float:
    if b <= a:
        return 0.0 if x < a else 1.0
    t = min(1.0, max(0.0, (x - a) / (b - a)))
    return t * t * (3.0 - 2.0 * t)


def sd_round_rect(x, y, cx, cy, hw, hh, r):
    """圆角矩形 SDF，**逻辑像素**坐标系。和着色器里的 sdRoundRect 逐字同一套公式。

    命中判定必须和画出来的形状同源。分成两处各写一遍，表现是「看着在球上、点不中」，
    而且只在某些尺寸下偏几像素，查起来毫无头绪——所以宁可多这一个函数。
    r 取 min(hw, hh) 时退化成椭圆/圆，悬浮球的判定就是这一种。
    """
    dx = abs(x - cx) - hw + r
    dy = abs(y - cy) - hh + r
    return min(max(dx, dy), 0.0) + math.hypot(max(dx, 0.0), max(dy, 0.0)) - r


def frame_rect(sel, W, H, px_per_mm):
    """选区矩形(逻辑像素 (x, y, w, h)) → (**未夹取**的外沿矩形, 四边越界量)。"""
    x, y, w, h = sel
    epx = INNER_MM * px_per_mm                       # 外扩量(逻辑像素)
    fx, fy, fw, fh = x - epx, y - epx, w + 2 * epx, h + 2 * epx
    return ((fx, fy, fw, fh),
            (max(0.0, -fx),           # 左
             max(0.0, fx + fw - W),   # 右
             max(0.0, -fy),           # 上
             max(0.0, fy + fh - H)))  # 下


def clamp_rect_to_screen(r, W, H):
    """外沿矩形(逻辑像素)夹进屏内 —— **先限宽高，再移位置**。

    ★ 只做逐边夹取（`x0 = max(x,0); x1 = min(x+w,W); w = x1-x0`）**不够**：一个
    **整个在屏外**的框会算出**负宽**。负的 `u_frame.z` 到着色器里是硬故障 ——
    `halfSize = u_frame.zw - EDGE_INSET`（`:160`，EDGE_INSET = 0）之后，
    `sdRoundRect` 的 `d.x = |p.x-cx| - halfSize.x + r` 在**每个像素**上都 > 0
    ⇒ 整块玻璃判成"外面"、**静默消失**（不报错、不画歪，是不见了）；同时
    `u_radius` 的兜底 `0.45*min(frame[2], frame[3])` 也变负。
    ★ 顺带纠正这里原先想当然的一句：`span = length(u_frame.zw)`（`:215`）取的是
    **长度**、恒 ≥ 0，负宽**不会**让它变 0 —— 0/0 那条路走不通，真正的故障是上面那条。
    先限宽高保证 `W-w ≥ 0`、`H-h ≥ 0`，再把位置夹在 `[0, W-w]` / `[0, H-h]` 上，
    "左不越界"与"右不越界"同时成立。屏内矩形喂进来 ⇒ **逐位原样返回**（不误伤）。
    宽高另套一层 `max(0.0, ...)`：产品侧产不出负宽高（`_sel_rect_to_rect` 先 `sorted`），
    这一支是**兜底**，让"出来的矩形宽高恒非负"这条不变量与调用方无关 ——
    探针里有一条负宽用例专门量它。
    """
    x, y, w, h = r
    w, h = max(0.0, min(w, float(W))), max(0.0, min(h, float(H)))
    x = min(max(x, 0.0), W - w)
    y = min(max(y, 0.0), H - h)
    return (x, y, w, h)


def target_frame(sel, W, H, px_per_mm, clamp_to_screen=True):
    """选区矩形(逻辑像素 (x, y, w, h)) → (p 空间矩形 (cx,cy,hw,hh), 圆角半径)。"""
    r, _ = frame_rect(sel, W, H, px_per_mm)
    if clamp_to_screen:
        r = clamp_rect_to_screen(r, W, H)
    fx, fy, fw, fh = r
    aspect = W / H
    frame = (((fx + fw * 0.5) / W - 0.5) * 2.0 * aspect,
             (1.0 - (fy + fh * 0.5) / H - 0.5) * 2.0,
             (fw / W) * aspect,
             (fh / H))

    short_mm = min(sel[2], sel[3]) / px_per_mm    # 半径仍按**选区**短边（夹取不改它）
    r_p = min(RADIUS_REL * short_mm, RADIUS_MAX_MM) * (2.0 / H) * px_per_mm
    return frame, min(r_p, 0.45 * min(frame[2], frame[3]))   # 兜底，防退化


def anim_state(from_frame, to_frame, r_from, r_to, shrink_from, shrink_to, t_raw):
    """线性进度 t_raw → 这一帧的 (frame, radius, shrink)。

    必须和 GlassOverlay._step_anim 是同一套公式，验证脚本靠它复现动画中段。
    """
    t = t_raw * t_raw * (3.0 - 2.0 * t_raw)          # 3t²-2t³
    frame = tuple(from_frame[i] + (to_frame[i] - from_frame[i]) * t for i in range(4))
    # 半径显式缓动，不跟着动画中的矩形走比例——按比例的话，全屏那一下
    # 会立刻冒出一个等于屏幕短边 15% 的大圆角，而全屏态必须是直角
    ss = smoothstep(0.30, 1.0, t)
    return (frame,
            r_from + (r_to - r_from) * ss,
            shrink_from + (shrink_to - shrink_from) * t)
