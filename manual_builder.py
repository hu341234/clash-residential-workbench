# -*- coding: utf-8 -*-
"""住宅IP配置工作台后端手册与多端交付包生成引擎 (manual_builder.py)

职责：
1. 直接复用工作台 static/qrcode.min.js + Pillow 在内存/临时目录生成美/日双出口高清二维码；
2. 动态构建带「首页可点击跳转目录 + Word/WPS 左侧导航窗格标准大纲层级(Heading 1/2 + outlineLvl + 书签)」的实战手册 (.docx)；
3. 覆盖电脑 + iPhone 小火箭 + 安卓 Bettbox 日常分流与「安全开全局不掉住宅 IP」完整指南；
4. 支持一键将四件套（homeport-bettbox.js / residential_full_rules.conf / .docx / .md）原子同步至目标目录并直接打开。
"""
from __future__ import annotations

import ctypes
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Inches, Pt, RGBColor

import core

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_BUNDLE_DIR = BASE_DIR / "exports"


def _get_desktop_dir() -> Path:
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            p = Path(buf.value)
            if p.exists():
                return p
    except Exception:
        pass
    return Path.home() / "Desktop"


def _find_node_exe() -> str:
    found = shutil.which("node")
    if found:
        return found
    for cand in (
        os.path.expandvars(r"%ProgramFiles%\nodejs\node.exe"),
        os.path.expandvars(r"%LocalAppData%\Programs\nodejs\node.exe"),
    ):
        if Path(cand).exists():
            return cand
    raise RuntimeError("未找到 node.exe，无法生成出口二维码")


def render_qr_png_bytes(text: str, box_px: int = 12, border_modules: int = 4) -> bytes:
    """复用 static/qrcode.min.js 计算精确二维码矩阵并渲染为高清 PNG 字节流。"""
    node_exe = _find_node_exe()
    qr_js = BASE_DIR / "static" / "qrcode.min.js"
    raw_lib = qr_js.read_text(encoding="utf-8")
    runner = (
        "var window={},document={documentElement:{tagName:'DIV',style:{}},createElement:function(){return {style:{}};},"
        "getElementById:function(){return null;}},navigator={userAgent:'mozilla'};\n"
        + raw_lib
        + "\nvar el={innerHTML:'',title:'',childNodes:[{offsetWidth:256,offsetHeight:256,style:{}}]};\n"
        + f"var qr=new QRCode(el,{{text:{json.dumps(text)},correctLevel:QRCode.CorrectLevel.M}});\n"
        + "var m=qr._oQRCode,n=m.getModuleCount(),rows=[];\n"
        + "for(var r=0;r<n;r++){var row=[];for(var c=0;c<n;c++){row.push(m.isDark(r,c)?1:0);}rows.push(row);}\n"
        + "console.log(JSON.stringify(rows));\n"
    )
    tdir = Path(tempfile.mkdtemp(prefix="homeport_qr_"))
    try:
        js_file = tdir / "qr_gen.js"
        js_file.write_text(runner, encoding="utf-8")
        proc = subprocess.run(
            [node_exe, str(js_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            creationflags=core.CREATE_NO_WINDOW,
            check=True,
        )
        matrix: list[list[int]] = json.loads(proc.stdout.strip())
    finally:
        shutil.rmtree(tdir, ignore_errors=True)

    n = len(matrix)
    total = (n + border_modules * 2) * box_px
    img = Image.new("RGB", (total, total), "white")
    draw = ImageDraw.Draw(img)
    for r in range(n):
        for c in range(n):
            if matrix[r][c]:
                x0 = (c + border_modules) * box_px
                y0 = (r + border_modules) * box_px
                draw.rectangle([x0, y0, x0 + box_px - 1, y0 + box_px - 1], fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _set_run_font(run, font_cn: str = "微软雅黑", font_en: str = "Segoe UI", size_pt: float = 10.5, bold: bool = False, color: RGBColor | None = None, underline: bool = False) -> None:
    run.font.name = font_en
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font_cn)
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.underline = underline
    if color is not None:
        run.font.color.rgb = color


def _set_cell_bg(cell, hex_color: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell, top: int = 110, bottom: int = 110, left: int = 150, right: int = 150) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for m, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{m}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table, color: str = "D6D3CB", sz: str = "6") -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(borders)


def _attach_bookmark_and_outline(p, bm_id: int, bm_name: str, outline_lvl: int) -> None:
    """为标题段落写入真实 Word 大纲级别 (outlineLvl) 与内部跳转书签，使左侧导航窗格与首页目录同时生效。"""
    pPr = p._p.get_or_add_pPr()
    for old_ol in pPr.findall(qn("w:outlineLvl")):
        pPr.remove(old_ol)
    ol = OxmlElement("w:outlineLvl")
    ol.set(qn("w:val"), str(outline_lvl))
    pPr.append(ol)

    bm_start = OxmlElement("w:bookmarkStart")
    bm_start.set(qn("w:id"), str(bm_id))
    bm_start.set(qn("w:name"), bm_name)
    bm_end = OxmlElement("w:bookmarkEnd")
    bm_end.set(qn("w:id"), str(bm_id))
    p._p.insert(0, bm_start)
    p._p.append(bm_end)


def _add_internal_hyperlink(paragraph, anchor: str, text: str, size_pt: float = 10.2, bold: bool = False, color_hex: str = "1D4ED8") -> None:
    """在目录框内插入真实 Word 内部锚点超链接 (<w:hyperlink w:anchor=...>)，点击即跳对应章节。"""
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), anchor)
    hyperlink.set(qn("w:history"), "1")

    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), "Segoe UI")
    rFonts.set(qn("w:hAnsi"), "Segoe UI")
    rFonts.set(qn("w:eastAsia"), "微软雅黑")
    rPr.append(rFonts)

    if bold:
        rPr.append(OxmlElement("w:b"))

    c = OxmlElement("w:color")
    c.set(qn("w:val"), color_hex)
    rPr.append(c)

    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rPr.append(u)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(sz)
    szCs = OxmlElement("w:szCs")
    szCs.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(szCs)

    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def _add_heading_1(doc: docx.Document, text: str, bm_id: int, bm_name: str):
    p = doc.add_paragraph(style="Heading 1")
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    _set_run_font(r, size_pt=14.5, bold=True, color=RGBColor(0x1E, 0x3A, 0x8A))
    pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="12" w:space="4" w:color="2563EB"/></w:pBdr>')
    p._p.get_or_add_pPr().append(pBdr)
    _attach_bookmark_and_outline(p, bm_id=bm_id, bm_name=bm_name, outline_lvl=0)
    return p


def _add_heading_2(doc: docx.Document, text: str, bm_id: int, bm_name: str):
    p = doc.add_paragraph(style="Heading 2")
    p.paragraph_format.space_before = Pt(11)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    _set_run_font(r, size_pt=12.0, bold=True, color=RGBColor(0x0F, 0x4C, 0x5C))
    _attach_bookmark_and_outline(p, bm_id=bm_id, bm_name=bm_name, outline_lvl=1)
    return p


def _add_toc_card(doc: docx.Document, toc_entries: list[tuple[int, str, str]]) -> None:
    """在文档首页生成清晰美观的可点击跳转目录卡片（同时提示左侧导航窗格大纲已自动启用）。"""
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_bg(cell, "F8FAFC")
    _set_cell_margins(cell, top=140, bottom=140, left=200, right=180)
    _set_table_borders(tbl, color="93C5FD", sz="8")

    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_before = Pt(0)
    p0.paragraph_format.space_after = Pt(2)
    r0 = p0.add_run("📑 全文快速跳转目录（按住 Ctrl 点击下方章节即跳；Word / WPS 左侧「导航窗格」大纲已同步开启）")
    _set_run_font(r0, size_pt=10.8, bold=True, color=RGBColor(0x1E, 0x3A, 0x8A))

    for level, anchor, label in toc_entries:
        p = cell.add_paragraph()
        p.paragraph_format.space_before = Pt(2 if level == 1 else 1)
        p.paragraph_format.space_after = Pt(2 if level == 1 else 1)
        p.paragraph_format.left_indent = Cm(0.2 if level == 1 else 0.85)
        prefix = "■  " if level == 1 else "└─  "
        rp = p.add_run(prefix)
        _set_run_font(rp, size_pt=9.5, bold=(level == 1), color=RGBColor(0x64, 0x74, 0x8B))
        _add_internal_hyperlink(
            p,
            anchor=anchor,
            text=label,
            size_pt=10.2 if level == 1 else 9.6,
            bold=(level == 1),
            color_hex="1E3A8A" if level == 1 else "0F4C5C",
        )

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(6)


def _add_para(doc: docx.Document, parts: list[tuple[str, bool, RGBColor | None]] | str, space_after: float = 4.5, indent_left_cm: float = 0.0):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.35
    if indent_left_cm:
        p.paragraph_format.left_indent = Cm(indent_left_cm)
    if isinstance(parts, str):
        r = p.add_run(parts)
        _set_run_font(r, size_pt=10.5, color=RGBColor(0x1F, 0x29, 0x37))
    else:
        for txt, bld, col in parts:
            r = p.add_run(txt)
            _set_run_font(r, size_pt=10.5, bold=bld, color=col or RGBColor(0x1F, 0x29, 0x37))
    return p


def _add_callout(doc: docx.Document, title: str, body_lines: list[str], bg_hex: str = "FEF3C7", border_hex: str = "D97706", title_rgb: RGBColor = RGBColor(0x92, 0x40, 0x0E)) -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_bg(cell, bg_hex)
    _set_cell_margins(cell, top=140, bottom=140, left=200, right=180)
    tcPr = cell._tc.get_or_add_tcPr()
    borders = parse_xml(
        f'<w:tcBorders {nsdecls("w")}>'
        f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{border_hex}"/>'
        f'<w:top w:val="none"/><w:right w:val="none"/><w:bottom w:val="none"/>'
        f"</w:tcBorders>"
    )
    tcPr.append(borders)
    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_before = Pt(0)
    p0.paragraph_format.space_after = Pt(3)
    r0 = p0.add_run(title)
    _set_run_font(r0, size_pt=10.5, bold=True, color=title_rgb)
    for idx, line in enumerate(body_lines):
        p = cell.add_paragraph()
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(2 if idx < len(body_lines) - 1 else 0)
        p.paragraph_format.line_spacing = 1.3
        r = p.add_run(line)
        _set_run_font(r, size_pt=10, color=RGBColor(0x1F, 0x29, 0x37))
    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_code_block(doc: docx.Document, code_text: str) -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_bg(cell, "F3F4F6")
    _set_cell_margins(cell, top=110, bottom=110, left=160, right=160)
    _set_table_borders(tbl, color="D1D5DB", sz="4")
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.25
    r = p.add_run(code_text)
    _set_run_font(r, font_cn="微软雅黑", font_en="Consolas", size_pt=9.5, color=RGBColor(0x11, 0x18, 0x27))
    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_styled_table(doc: docx.Document, headers: list[str], rows: list[list[str]], col_widths_cm: list[float] | None = None):
    tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl, color="CBD5E1", sz="6")
    for c_idx, h in enumerate(headers):
        cell = tbl.cell(0, c_idx)
        _set_cell_bg(cell, "1E3A8A")
        _set_cell_margins(cell, top=110, bottom=110, left=130, right=130)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(h)
        _set_run_font(r, size_pt=10, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
        if col_widths_cm:
            cell.width = Cm(col_widths_cm[c_idx])
    for r_idx, row in enumerate(rows):
        bg = "FFFFFF" if r_idx % 2 == 0 else "F8FAFC"
        for c_idx, val in enumerate(row):
            cell = tbl.cell(r_idx + 1, c_idx)
            _set_cell_bg(cell, bg)
            _set_cell_margins(cell, top=95, bottom=95, left=130, right=130)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.28
            r = p.add_run(val)
            _set_run_font(r, size_pt=9.8, bold=(c_idx == 0), color=RGBColor(0x1F, 0x29, 0x37))
            if col_widths_cm:
                cell.width = Cm(col_widths_cm[c_idx])
    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(5)
    return tbl


def build_manual_docx_bytes(
    exports: dict[str, Any],
    bundle_dir: Path = DEFAULT_BUNDLE_DIR,
) -> bytes:
    """根据 generate_client_exports 产物动态构建含可点击目录 + 大纲导航 + 出口二维码的 Word 手册。"""
    sr_nodes = exports.get("shadowrocket_nodes") or []
    if not sr_nodes:
        raise ValueError("无有效住宅出口槽位，无法生成手册")

    doc = docx.Document()
    for sec in doc.sections:
        sec.top_margin = Cm(2.0)
        sec.bottom_margin = Cm(2.0)
        sec.left_margin = Cm(2.1)
        sec.right_margin = Cm(2.1)

    BLACK = RGBColor(0x1F, 0x29, 0x37)
    BLUE = RGBColor(0x1D, 0x4E, 0xD8)
    RED = RGBColor(0xB9, 0x1C, 0x1C)
    GREEN = RGBColor(0x04, 0x78, 0x57)
    MUTED = RGBColor(0x4B, 0x55, 0x63)

    primary_ip = sr_nodes[0]["server"]
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_p.paragraph_format.space_before = Pt(2)
    title_p.paragraph_format.space_after = Pt(4)
    tr = title_p.add_run("电脑 + iPhone 小火箭 + 安卓 Bettbox\n静态住宅 IP 完整实战与防风控手册（含出口二维码与目录）")
    _set_run_font(tr, size_pt=17.0, bold=True, color=RGBColor(0x1E, 0x3A, 0x8A))

    sub_p = doc.add_paragraph()
    sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub_p.paragraph_format.space_after = Pt(8)
    sr = sub_p.add_run("工作台后端自动生成版 v3.8（含可点击跳转目录 · 全局跨机场自动测速 · 换新机场零改码指南 · 三档安全全局 · 双出口二维码）")
    _set_run_font(sr, size_pt=9.6, color=MUTED)

    toc_entries = [
        (1, "sec_1", "一、30 秒看懂分流原理与 4 条防混淆铁律"),
        (1, "sec_2", "二、住宅出口高清二维码与参数档案（小火箭扫码即用）"),
        (1, "sec_3", "三、📱 iPhone / iPad 小火箭「路线 A 单文件法」6 步实操"),
        (2, "sec_3_1", "3.1 首次导入与代理通过绑定步骤"),
        (2, "sec_3_2", "3.2 日常切换美/日出口与手动加新网址"),
        (1, "sec_4", "四、🤖 安卓端 Bettbox 完整实操手册（v3.6+ 极速修复版）"),
        (2, "sec_4_1", "4.1 首次导入与后续「编辑覆盖」不断流方法"),
        (2, "sec_4_2", "4.2 临时追加单条域名规则的正确界面点法"),
        (1, "sec_5", "五、🌐 什么时候需要走「全局」？三端安全开全局不掉住宅指南（重点）"),
        (2, "sec_5_1", "5.1 为什么不能直接点 Clash 原生 Global？（防踢回机房 IP）"),
        (2, "sec_5_2", "5.2 电脑工作台「三档模式」0.2 秒一键切换用法"),
        (2, "sec_5_3", "5.3 手机端（小火箭 / Bettbox）临时开全局的正确点法"),
        (1, "sec_6", "六、✈️ 换新机场无缝衔接指南、跳板测速与紧急恢复秒查表"),
        (2, "sec_6_1", "6.1 以后换新机场 / 多机场全局对比怎么无缝衔接？（零改代码）"),
    ]
    _add_toc_card(doc, toc_entries)

    desk_dir = _get_desktop_dir()
    _add_styled_table(
        doc,
        ["端侧 / 用途", "本机完整文件路径（直接复制可用）", "作用说明"],
        [
            ["电脑配置工作台", str(desk_dir / "住宅IP配置工作台.lnk"), "双击打开网页工作台：跳板真测速、切美/日、切安全全局、直开本手册"],
            ["电脑断网急救", str(desk_dir / "Clash一键恢复原貌.lnk"), "住宅 IP 到期或故障时，双击 1 秒退回纯机场原貌"],
            ["iPhone 路线 A 配置", str(bundle_dir / "residential_full_rules.conf"), "当前订阅完整分流规则 + X/AI 住宅分组 + 防国内 DNS 泄露完整包"],
            ["安卓 Bettbox 脚本", str(bundle_dir / "homeport-bettbox.js"), "安卓 Bettbox 专用 JS 脚本（fake-ip + 纯IP引导DNS + 双出口）"],
            ["本 Word 详细手册", str(bundle_dir / "电脑+iPhone小火箭+安卓Bettbox住宅IP完整实战手册.docx"), "带可点击目录、左侧导航大纲与出口高清二维码备查"],
        ],
        col_widths_cm=[3.5, 7.3, 6.0],
    )

    _add_heading_1(doc, "一、30 秒看懂分流原理与 4 条防混淆铁律", bm_id=101, bm_name="sec_1")
    _add_code_block(
        doc,
        f"① 国内网站（微信 / B站 / 淘宝 / 医院内网等） ──► 直接走国内宽带/5G（15ms 国内加密 DoH，不耗住宅流量）\n"
        f"② 普通外网（YouTube 视频流 / GitHub / OpenRouter）──► 走「普通机场快节点」（省住宅流量且大包满速）\n"
        f"③ 高敏网站（Claude / ChatGPT / Google / X推特 & X Money & Grok / Stripe / 测IP站）\n"
        f"     ──► 自动走「跳板节点」──►「🏠住宅出口（默认主力 {primary_ip}）」──► 目标网站",
    )

    _add_styled_table(
        doc,
        ["常见疑问", "准确结论（记住这 4 条就永远不会搞混）"],
        [
            [
                "1. 平时首页要不要直接点选带 🏠 的住宅节点？",
                "日常分流模式下绝对不要！首页保持选普通机场快节点，带 🏠 的住宅节点由分流规则在后台自动调用。",
            ],
            [
                "2. 电脑和安卓的跳板是固定香港吗？",
                "不是固定香港！电脑 Clash 与安卓 Bettbox 的跳板动态跟随你在「🔰 选择节点 / 🚀 节点选择」里选的节点（切谁就用谁当跳板，可在工作台顶部跑真测速一键选最快节点）；只有 iPhone 小火箭是因为单独绑了「代理通过 = 香港 Z02」才独立固定。",
            ],
            [
                "3. 「跳板国家」必须和「住宅国家」一致吗？",
                "完全不需要一致！跳板只负责把加密流量送出国门；目标网站看到的国家/运营商 100% 只取决于最后一站（住宅节点）。香港跳板和洛杉矶跳板都能稳定跳去美国住宅。",
            ],
            [
                "4. 哪些机场节点不能当跳板？",
                "个别机房防火墙可能屏蔽特定非标 SOCKS5 端口；可在工作台顶部「⚡ 跳板测速与机场」实测筛选住宅出口显示「✅ 可通」且实测带宽高的跳板节点。",
            ],
        ],
        col_widths_cm=[5.2, 11.6],
    )

    _add_heading_1(doc, "二、住宅出口高清二维码与参数档案（小火箭扫码即用）", bm_id=102, bm_name="sec_2")
    _add_callout(
        doc,
        "💡 哪一端需要扫下面的二维码？",
        [
            "• iPhone / iPad 小火箭（Shadowrocket）：【必须扫】！用小火箭首页左上角「扫一扫」扫下面二维码即可秒加住宅出口节点。",
            "• 安卓 Bettbox / 电脑 Clash Verge Rev：【无需扫码】！homeport-bettbox.js 与电脑工作台已把节点参数、账号密码和跳板链路全自动写好。",
        ],
        bg_hex="EFF6FF",
        border_hex="2563EB",
        title_rgb=BLUE,
    )

    cols = min(len(sr_nodes), 2)
    qr_tbl = doc.add_table(rows=1, cols=cols)
    qr_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(qr_tbl, color="93C5FD", sz="8")
    for idx, nd in enumerate(sr_nodes[:2]):
        c = qr_tbl.cell(0, idx)
        c.width = Cm(8.4 if cols == 2 else 16.8)
        _set_cell_bg(c, "FAF9F5")
        _set_cell_margins(c, top=140, bottom=140, left=150, right=150)

        p_t = c.paragraphs[0]
        p_t.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_t.paragraph_format.space_after = Pt(4)
        rt = p_t.add_run(nd["title"])
        _set_run_font(rt, size_pt=11, bold=True, color=BLUE if idx == 0 else GREEN)

        png_bytes = render_qr_png_bytes(nd["uri"], box_px=12, border_modules=4)
        p_img = c.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.space_before = Pt(2)
        p_img.paragraph_format.space_after = Pt(6)
        p_img.add_run().add_picture(io.BytesIO(png_bytes), width=Inches(2.05))

        details = [
            ("小火箭备注名：", nd["remark"], True),
            ("服务器 : 端口：", f"{nd['server']} : {nd['port']}", True),
            ("协议：", nd["type"], False),
            ("用户名 / 密码：", f"{nd['username']}  /  {nd['password']}", False),
            ("扫码后必做：", "点节点右侧 ⓘ › 代理通过 › 选 香港 Z02 | IEPL › 保存", True),
        ]
        for label, val, highlight in details:
            p_d = c.add_paragraph()
            p_d.paragraph_format.space_before = Pt(1)
            p_d.paragraph_format.space_after = Pt(2)
            p_d.paragraph_format.line_spacing = 1.22
            rl = p_d.add_run(label)
            _set_run_font(rl, size_pt=9.2, bold=True, color=MUTED)
            rv = p_d.add_run(val)
            _set_run_font(rv, size_pt=9.2, bold=highlight, color=RED if "必做" in label else BLACK)

        p_u = c.add_paragraph()
        p_u.paragraph_format.space_before = Pt(3)
        p_u.paragraph_format.space_after = Pt(0)
        ru_lbl = p_u.add_run("备用纯链接：\n")
        _set_run_font(ru_lbl, size_pt=8.5, bold=True, color=MUTED)
        ru_val = p_u.add_run(nd["uri"])
        _set_run_font(ru_val, font_en="Consolas", size_pt=8.0, color=MUTED)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    _add_heading_1(doc, "三、📱 iPhone / iPad 小火箭「路线 A 单文件法」6 步实操", bm_id=103, bm_name="sec_3")
    _add_heading_2(doc, "3.1 首次导入与代理通过绑定步骤", bm_id=131, bm_name="sec_3_1")
    route_a_steps = [
        ("第 1 步：确认基础机场节点已存在", "确保小火箭首页能看到你现有的普通上游订阅节点（如低延迟香港/日本/新加坡节点）。"),
        ("第 2 步：扫上面第二章的出口二维码", "点小火箭首页左上角「扫一扫」扫入出口二维码（若选中圆点跳到 🏠 节点上，立刻点回普通机场节点）。"),
        ("第 3 步：设置「代理通过」跳板（必做）", "分别点每个 🏠 住宅节点最右侧「ⓘ › 代理通过 › 选你常用的低延迟跳板节点 › 保存」。"),
        ("第 4 步：导入并启用路线 A 配置文件", f"把 {bundle_dir / 'residential_full_rules.conf'} 发到 iPhone → 用其他应用打开选 Shadowrocket → 在底部「配置」页点击该文件选「使用配置」。"),
        ("第 5 步：核对并开关重连", "回首页确认「全局路由 = 配置」、选中普通机场节点、把顶部连接总开关【关一下再重开】。"),
    ]
    for st_title, st_desc in route_a_steps:
        _add_para(doc, [(f"▶ {st_title}", True, BLUE)], space_after=2)
        _add_para(doc, st_desc, space_after=5, indent_left_cm=0.45)

    _add_heading_2(doc, "3.2 日常切换美/日出口与手动加新网址", bm_id=132, bm_name="sec_3_2")
    _add_para(
        doc,
        "• 切美/日：点小火箭首页「本地节点」右上方路牌图标「🪧 › 🏠住宅出口-勿选」切换美/日后，务必【回首页把顶部蓝色总开关关一下再重开】（强制刷新 Safari 旧长连接）。\n"
        "• 手动加新网址：底部「配置」→ 点正在使用的 .conf 右侧「ⓘ › 规则 › ＋」（选 DOMAIN-SUFFIX / 策略选 🏠住宅出口-勿选 / 填纯域名），或「编辑纯文本」在 [Rule] 下加一行 DOMAIN-SUFFIX,xxx.com,🏠住宅出口-勿选。",
        space_after=5,
    )

    _add_heading_1(doc, "四、🤖 安卓端 Bettbox 完整实操手册（v3.6+ 极速修复版）", bm_id=104, bm_name="sec_4")
    _add_callout(
        doc,
        "⚠️ 安卓 Bettbox 防走错门提醒",
        [
            "• 切勿在底部「配置」主页点「＋ › 通过文件导入」选 .js（主页只认 YAML 订阅，选 .js 会报语法错）！真正的入口在「配置」页右上角第一个「>_」终端图标（覆写脚本）。",
            "• 已内置安卓虚拟网卡必需的 fake-ip 瞬时响应 + 223.6.6.6 纯 IP 引导 + X/Twitter/X Money 规则。",
        ],
        bg_hex="FEF2F2",
        border_hex="DC2626",
        title_rgb=RED,
    )
    _add_heading_2(doc, "4.1 首次导入与后续「编辑覆盖」不断流方法", bm_id=141, bm_name="sec_4_1")
    bettbox_steps = [
        ("第 ① 步：发脚本到手机", f"把 {bundle_dir / 'homeport-bettbox.js'} 发微信到安卓手机。"),
        ("第 ② 步：导入或编辑覆盖", "打开 Bettbox → 底部「配置」→ 右上角第一个「>_（覆写脚本）」：\n• 已有旧脚本（强烈推荐）：点脚本右侧「⋮ › 编辑」全选粘贴新版内容保存（保持原绑定不断流）；\n• 首次导入：点右下角「＋ › 通过文件导入」选中 homeport-bettbox.js 保存。"),
        ("第 ③ 步：确认绑定订阅并选快跳板", f"在「覆写脚本」页点右上角「⚙️」确认你的订阅绑定为 homeport-bettbox；切到底部「代理」页，在「🔰 选择节点」手动固定选快节点 → 访问 https://api4.ipify.org 显示 {primary_ip} 即成功！"),
    ]
    for b_title, b_desc in bettbox_steps:
        _add_para(doc, [(f"▶ {b_title}", True, GREEN)], space_after=2)
        _add_para(doc, b_desc, space_after=5, indent_left_cm=0.45)

    _add_heading_2(doc, "4.2 临时追加单条域名规则的正确界面点法", bm_id=142, bm_name="sec_4_2")
    _add_para(
        doc,
        "进「配置 › 你的订阅右侧 ⋮ › 覆写 › 开启启用覆写 › 添加」：注意安卓端默认停在【应用（填包名）】栏！必须先在弹窗顶部切到【域名 › DOMAIN-SUFFIX】→ 只填纯域名（如 ipfinal.com）→ 策略选【🏠住宅出口】保存。",
        space_after=5,
    )

    _add_heading_1(doc, "五、🌐 什么时候需要走「全局」？三端安全开全局不掉住宅指南（重点）", bm_id=105, bm_name="sec_5")
    _add_heading_2(doc, "5.1 为什么不能直接点 Clash 原生 Global？（防踢回机房 IP）", bm_id=151, bm_name="sec_5_1")
    _add_para(
        doc,
        "平时我们之所以想开「全局」，通常是因为某个冷门外网、软件安装器或命令行工具没在分流列表里，被误判成国内直连打不开；或者某个新网站也在严查 VPN。\n"
        "⚠️ 但如果你直接在 Clash Verge 界面切到原生「全局（Global）」模式，Clash 会直接跳过所有分流规则——把你正在登录的 Claude、ChatGPT、X Money 瞬间踢回机场机房 IP，极易触发账号风控拦截！",
        space_after=5,
    )

    _add_heading_2(doc, "5.2 电脑工作台「三档模式」0.2 秒一键切换用法", bm_id=152, bm_name="sec_5_2")
    _add_para(
        doc,
        "打开桌面「住宅IP配置工作台」，直接在最顶部深色控制栏第二行点击以下三档按钮即可 0.2 秒安全切换（全程不断本机局域网与模拟器连接）：",
        space_after=3,
    )
    _add_styled_table(
        doc,
        ["工作台顶部模式按钮", "适用场景", "实际流量走向（安全防误伤）"],
        [
            [
                "🧭 智能分流（日常默认）",
                "平时 95% 时间日常使用",
                "国内网站直连秒开 + 普通外网走机场大带宽 + Claude/ChatGPT/Google/X/Stripe 锁死走住宅 IP。",
            ],
            [
                "🌐 全局机场兜底（AI仍锁住宅）",
                "某软件/网页被误判直连打不开、下载卡住、想开全局规避阻断时",
                "除本机局域网外，彻底取消所有国内直连规则，一切未知软件/网页全部强制走机场快节点；同时 Claude/ChatGPT/X Money 依然 100% 锁死走住宅 IP 不掉线！",
            ],
            [
                "🏠 全局纯住宅穿透（整机走家宽）",
                "遇到还没加进规则的新海外银行/新平台注册页也在严查机房 VPN 时",
                f"除局域网与 Webshare 后台外，整台电脑 100% 全部软件与网页统统从美国/日本住宅家宽（{primary_ip}）出去！办完事点一下切回「🧭 智能分流」即可。",
            ],
        ],
        col_widths_cm=[4.5, 4.8, 7.5],
    )

    _add_heading_2(doc, "5.3 手机端（小火箭 / Bettbox）临时开全局的正确点法", bm_id=153, bm_name="sec_5_3")
    _add_para(
        doc,
        "• 📱 iPhone 小火箭临时开全局：\n"
        "  1）只想让打不开的冷门软件全走机场：把首页「全局路由」从「配置」临时改成「代理」（⚠️ 此时暂停刷 Claude/X Money，用完立刻改回「配置」）；\n"
        "  2）想让整部手机 100% 临时全走美国住宅穿透严风控：首页「全局路由」改「代理」+ 下方节点临时点选「🏠住宅出口-勿选」（因为它已绑好香港跳板不会断连！），注册/验证完立刻点回普通香港节点并把全局路由改回「配置」。\n"
        "• 🤖 安卓 Bettbox 临时开全局：\n"
        "  在仪表盘或代理页把出站模式切到「全局（GLOBAL）」，在 GLOBAL 列表里选「🔰 选择节点」（全走机场）或选「🏠住宅出口」（整机全走美国家宽），用完切回「规则（Rule）」即可。",
        space_after=5,
    )

    _add_heading_1(doc, "六、✈️ 换新机场无缝衔接指南、跳板测速与紧急恢复秒查表", bm_id=106, bm_name="sec_6")
    _add_heading_2(doc, "6.1 以后换新机场 / 多机场全局对比怎么无缝衔接？（零改代码）", bm_id=161, bm_name="sec_6_1")
    _add_para(
        doc,
        "工作台的「🌐 跨订阅全局对比」与分流覆写引擎已做成 100% 动态无硬编码架构（支持任意机场名称、任意主选择组名以及新一代 proxy-providers 机场）：\n"
        "• 💻 电脑端 Clash Verge：在「订阅」页直接导入新机场订阅链接，打开桌面「住宅IP配置工作台」→ 点左侧目录「⚡ 跳板测速与机场」→ 点「🔄 刷新机场列表 → 🌐 跨订阅全局对比」，系统会自动扫描所有已装机场并均衡抽取节点跑 4 线程真实海外带宽；点新机场最快节点右侧「🌐 跨订阅切为此跳板」即可 0.1 秒切过去并自动锁死住宅出口！\n"
        "• 📱 iPhone 小火箭：用「模块 + 扫码双住宅节点」时与机场完全解耦，导入新机场后只需把 🏠住宅出口-勿选 的「代理通过」改指到新机场香港/日本快节点即可；若用一体 .conf，在工作台点下载会自动按当前新激活机场重新合成。\n"
        "• 🤖 安卓 Bettbox：导入新机场订阅后，进入「配置 › 右上角 >_ 覆写脚本 › 右上角 ⚙️ 按配置指定脚本」，给新机场订阅勾选同一个 homeport-bettbox 即可直接复用！",
        space_after=5,
    )
    _add_styled_table(
        doc,
        ["现象 / 疑问", "实测数据与一键解决办法"],
        [
            [
                "工作台页面模块多，怎么免滚屏快速切换？",
                "工作台左侧新增常驻「📑 模块目录导航」，默认「🗂️ 分页单看」一点即切（零滚屏），也可随时点「📜 全部展开」同屏通览；测速结果支持按机场筛选与一键折叠。",
            ],
            [
                "怎么知道当前哪个机场订阅/跳板下载最快？",
                "直接点工作台首页「🌐 跨订阅全局对比」，自动扫描 Clash 全部已导入机场订阅，12 秒测出各机场真实海外 4 线程下载峰值（MB/s）与住宅连通性，点右侧按钮一键切换。",
            ],
            [
                "为什么连通性测试显示 2000ms+，但聊天却很快？",
                "连通性测试每次强制新建冷连接（6 趟跨洋握手固定约 2 秒）；长连接建立后日常对话全部复用现成通道，本机实测单次往返仅 230~310ms（约 0.25 秒）。",
            ],
            [
                "X Money 提示 Turn off VPN / 谷歌左下角显示香港？",
                "新版已将 x.com / money.x.com / twitter.com / grok.com 与 google.com.hk 全部纳入住宅出口。按 Ctrl+F5 强刷页面（谷歌访问一次 https://www.google.com/ncr）即可解除。",
            ],
            [
                "电脑端紧急断网怎么 1 秒恢复？",
                f"双击桌面 {desk_dir / 'Clash一键恢复原貌.lnk'}（或点工作台红色「🛟 一键恢复如初」按钮），0.3 秒清空住宅接管恢复纯机场上网，且工作台已存 IP 不丢失。",
            ],
        ],
        col_widths_cm=[5.2, 11.6],
    )

    out_buf = io.BytesIO()
    doc.save(out_buf)
    return out_buf.getvalue()


def build_manual_markdown(
    exports: dict[str, Any],
    bundle_dir: Path = DEFAULT_BUNDLE_DIR,
) -> str:
    """根据当前导出对象生成带章节锚点目录与三端安全全局指南的 Markdown 速查手册。"""
    sr_nodes = exports.get("shadowrocket_nodes") or []
    if not sr_nodes:
        raise ValueError("无有效住宅出口槽位，无法生成 Markdown 手册")
    primary_ip = sr_nodes[0]["server"]
    node_bullets = []
    for nd in sr_nodes:
        node_bullets.append(
            f"- **{nd['title']}（小火箭备注：`{nd['remark']}`）**\n"
            f"  - 地址端口：`{nd['server']}:{nd['port']}` ｜ 协议：`{nd['type']}` ｜ 用户名：`{nd['username']}` ｜ 密码：`{nd['password']}`\n"
            f"  - 小火箭纯链接：`{nd['uri']}`"
        )
    nodes_md = "\n".join(node_bullets)

    desk_dir = _get_desktop_dir()
    return f"""# 电脑 + iPhone 小火箭 + 安卓 Bettbox 住宅 IP 完整实战手册（v3.7 含目录与全局规避版）

> **带可点击目录与高清二维码的 Word 正本**：`{bundle_dir / '电脑+iPhone小火箭+安卓Bettbox住宅IP完整实战手册.docx'}`
> **iPhone 路线 A 一体化配置**：`{bundle_dir / 'residential_full_rules.conf'}`
> **安卓 Bettbox 专用覆写脚本**：`{bundle_dir / 'homeport-bettbox.js'}`
> **电脑桌面入口**：`{desk_dir / '住宅IP配置工作台.lnk'}` ｜ **断网急救**：`{desk_dir / 'Clash一键恢复原貌.lnk'}`

## 📑 目录
1. [一、三层分流原理与 4 条防混淆铁律](#一三层分流原理与-4-条防混淆铁律)
2. [二、住宅出口节点参数与导入链接](#二住宅出口节点参数与导入链接)
3. [三、iPhone 小火箭「路线 A 单文件法」6 步操作](#三-iphone-小火箭路线-a单文件法6-步操作)
4. [四、安卓端 Bettbox 专属导入与更新教程](#四-安卓端-bettbox-专属导入与更新教程)
5. [五、什么时候需要走「全局」？三端安全开全局不掉住宅指南](#五-什么时候需要走全局三端安全开全局不掉住宅指南)

---

## 一、三层分流原理与 4 条防混淆铁律

1. **日常分流下首页别选带 `🏠` 的住宅节点**：首页保持选普通机场快节点，住宅节点由规则在后台自动调用。
2. **电脑与安卓跳板可随时测速切换**：跳板动态跟随 `🔰 选择节点 / 🚀 节点选择`（可在电脑工作台首页一键跑跨订阅真带宽测速并切换）；iPhone 小火箭通过 `代理通过` 独立绑死香港跳板。
3. **跳板国家无需和住宅国家一致**：目标网站看到的国家 100% 只取决于最后一站（住宅节点 `{primary_ip}`）。
4. **已覆盖高敏域名**：Claude、ChatGPT/Sora、Google 全系（含 `.com.hk`）、**X (推特) / X Money / Grok**、Stripe / Plaid / Persona 及各大测 IP 站。

---

## 二、住宅出口节点参数与导入链接

{nodes_md}

---

## 三、📱 iPhone 小火箭「路线 A（单文件法）」6 步操作

1. 确认小火箭首页已有普通上游订阅节点。
2. 打开 Word 手册第二章，用小火箭左上角「扫一扫」扫入出口二维码（若圆点跳到 `🏠` 节点上，点回普通机场节点）。
3. 分别点每个 `🏠` 节点右侧 `ⓘ › 代理通过 › 选你常用的低延迟跳板节点 › 保存`。
4. 把 `{bundle_dir / 'residential_full_rules.conf'}` 发到手机 → 用其他应用打开选 Shadowrocket → 在「配置」页点该文件选 **「使用配置」**。
5. 回首页确认 `全局路由 = 配置`、选中普通机场节点、把顶部连接总开关**关一下再重开**。
6. 切美/日在首页 `本地节点` 右侧路牌 `🪧 › 🏠住宅出口-勿选` 切换后**回首页关开一次总开关**。

---

## 四、🤖 安卓端 Bettbox 专属导入与更新教程

1. 把 `{bundle_dir / 'homeport-bettbox.js'}` 发到安卓手机。
2. 打开 Bettbox → 底部 **「配置」** → 右上角第一个 **`>_`（覆写脚本）**：已有旧脚本直接点右侧 **`⋮ › 编辑`** 全选粘贴新版保存（不掉绑定）；首次导入点右下角 `＋ › 通过文件导入` 后去右上角 `⚙️` 绑定你的订阅。
3. 单条规则临时添加：`配置 › 你的订阅右侧 ⋮ › 覆写 › 添加` → 顶部先切 **「域名 › DOMAIN-SUFFIX」** → 只填纯域名 → 策略选 `🏠住宅出口`。

---

## 五、🌐 什么时候需要走「全局」？三端安全开全局不掉住宅指南

> **核心避坑**：不要直接在 Clash 面板点原生 `Global（全局）`（会把 Claude / ChatGPT / X Money 踢回机场机房 IP 导致风控）！请用下面三端安全方法：

- **💻 电脑端（工作台顶部深色栏第二行一键 0.2 秒切换）**：
  - **`🧭 智能分流（日常默认）`**：国内直连 + 普通外网走机场 + 高敏 AI/X 锁住宅；
  - **`🌐 全局机场兜底（AI仍锁住宅）`**：取消全部国内直连规则，所有未知软件/网页统统强制走机场规避阻断，同时 **Claude / ChatGPT / X Money 依然 100% 锁死走住宅 IP**；
  - **`🏠 全局纯住宅穿透（整机走家宽）`**：遇到未列入规则的新海外风控站时，整台电脑除局域网外 **100% 全流量走 `{primary_ip}` 住宅家宽**，用完点一下切回 `🧭 智能分流`。
- **📱 iPhone 小火箭**：临时把首页 `全局路由` 改为 `代理`（若要整机全走美国住宅穿透严风控，同时临时点选 `🏠住宅出口-勿选`，办完事立刻点回普通香港节点并改回 `全局路由 = 配置`）。
- **🤖 安卓 Bettbox**：出站模式临时切 `全局（GLOBAL）`，在 `GLOBAL` 里选 `🔰 选择节点`（全局机场）或 `🏠住宅出口`（整机纯住宅），用完切回 `规则（Rule）`。
"""


def sync_bundle_to_dir(
    slots: list[dict[str, Any]] | None = None,
    presets: dict[str, bool] | None = None,
    exempt_antigravity: bool | None = None,
    active_slot: int | None = None,
    custom_domains: list[str] | str | None = None,
    target_dir: str | Path = DEFAULT_BUNDLE_DIR,
) -> dict[str, Any]:
    """一键将最新四件套（Bettbox JS + 小火箭 .conf + Word 详版手册 + MD 速查手册）同步写入目标目录。"""
    st = core.read_current_config()["state"]
    use_slots = slots if slots else st["slots"]
    use_presets = presets if presets is not None else st.get("presets")
    use_exempt = exempt_antigravity if exempt_antigravity is not None else bool(st.get("exempt_antigravity", False))
    use_active = active_slot if active_slot is not None else int(st.get("active_slot") or 1)
    use_custom = custom_domains if custom_domains is not None else st.get("custom_domains")

    exports = core.generate_client_exports(
        slots=use_slots,
        presets=use_presets,
        exempt_antigravity=use_exempt,
        active_slot=use_active,
        custom_domains=use_custom,
    )

    out_dir = Path(target_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    js_path = out_dir / "homeport-bettbox.js"
    conf_path = out_dir / "residential_full_rules.conf"
    docx_path = out_dir / "电脑+iPhone小火箭+安卓Bettbox住宅IP完整实战手册.docx"
    md_path = out_dir / "住宅IP更换与防风控实战手册.md"

    js_path.write_text(exports["flclash_js"], encoding="utf-8")
    conf_path.write_text(exports["shadowrocket_full_conf"], encoding="utf-8")
    docx_bytes = build_manual_docx_bytes(exports, bundle_dir=out_dir)
    docx_path.write_bytes(docx_bytes)
    md_text = build_manual_markdown(exports, bundle_dir=out_dir)
    md_path.write_text(md_text, encoding="utf-8")

    files_summary = [
        {"name": p.name, "path": str(p), "bytes": p.stat().st_size}
        for p in (js_path, conf_path, docx_path, md_path)
    ]
    return {
        "synced": True,
        "target_dir": str(out_dir),
        "files": files_summary,
    }


def open_manual_docx(
    slots: list[dict[str, Any]] | None = None,
    presets: dict[str, bool] | None = None,
    exempt_antigravity: bool | None = None,
    active_slot: int | None = None,
    custom_domains: list[str] | str | None = None,
    target_dir: str | Path = DEFAULT_BUNDLE_DIR,
    dry_run: bool = False,
) -> dict[str, Any]:
    """同步最新四件套并直接调用系统默认关联程序（Word / WPS）打开实战手册（若文档正被打开锁定则直接唤起现有文档）。"""
    out_dir = Path(target_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    docx_path = out_dir / "电脑+iPhone小火箭+安卓Bettbox住宅IP完整实战手册.docx"
    locked_reuse = False
    try:
        sync_bundle_to_dir(
            slots=slots,
            presets=presets,
            exempt_antigravity=exempt_antigravity,
            active_slot=active_slot,
            custom_domains=custom_domains,
            target_dir=out_dir,
        )
    except PermissionError:
        if not docx_path.exists():
            raise
        locked_reuse = True
    if not dry_run:
        os.startfile(str(docx_path))
    return {
        "opened": True,
        "path": str(docx_path),
        "locked_reuse": locked_reuse,
    }
