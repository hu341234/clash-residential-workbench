# -*- coding: utf-8 -*-
r"""生成专属可爱小房子盾牌图标与桌面标准 .lnk 快捷方式 (setup_desktop.py)

零 New-Object -ComObject / 零 wscript / 零 Add-Type / 零 reg.exe：
纯 Python ctypes 调用 ole32 IShellLinkW + IPersistFile::Save 创建标准快捷方式。
"""
from __future__ import annotations

import ctypes
import sys
import uuid
from pathlib import Path


def get_desktop_dir() -> Path:
    """跨机器自动定位 Windows 真实桌面目录（兼容自定义盘符迁移后的 Desktop）。"""
    try:
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_DESKTOPDIRECTORY = 0x0010
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            p = Path(buf.value)
            if p.exists():
                return p
    except Exception:
        pass
    return Path.home() / "Desktop"


def resolve_pythonw_exe() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


BASE_DIR = Path(__file__).resolve().parent
ICON_PATH = BASE_DIR / "app_icon.ico"
RESCUE_ICON_PATH = BASE_DIR / "rescue_icon.ico"
DESKTOP_DIR = get_desktop_dir()
LNK_PATH = DESKTOP_DIR / "住宅IP配置工作台.lnk"
RESCUE_LNK_PATH = DESKTOP_DIR / "Clash一键恢复原貌.lnk"
PYTHONW_EXE = resolve_pythonw_exe()
LAUNCHER_PYW = str(BASE_DIR / "launcher.pyw")
RESTORE_PYW = str(BASE_DIR / "restore_now.pyw")


def build_rescue_icon() -> None:
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 温暖珊瑚红急救底座
    draw.rounded_rectangle([14, 14, 242, 242], radius=54, fill=(184, 50, 39, 255))
    draw.rounded_rectangle([24, 24, 232, 232], radius=46, outline=(255, 214, 208, 110), width=4)

    # 白色救生圈外环 + 红橙救生条纹 + 镂空内环
    draw.ellipse([54, 54, 202, 202], fill=(252, 250, 247, 255))
    draw.rectangle([114, 52, 142, 92], fill=(235, 94, 65, 255))
    draw.rectangle([114, 164, 142, 204], fill=(235, 94, 65, 255))
    draw.rectangle([52, 114, 92, 142], fill=(235, 94, 65, 255))
    draw.rectangle([164, 114, 204, 142], fill=(235, 94, 65, 255))
    draw.ellipse([90, 90, 166, 166], fill=(184, 50, 39, 255))

    img.save(str(RESCUE_ICON_PATH), format="ICO", sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])


def build_icon() -> None:
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 温暖翠绿圆角底座
    draw.rounded_rectangle([14, 14, 242, 242], radius=54, fill=(26, 98, 74, 255))
    draw.rounded_rectangle([24, 24, 232, 232], radius=46, outline=(182, 232, 211, 90), width=4)

    # 白色小房子屋顶 + 墙体
    draw.polygon([(128, 52), (52, 118), (204, 118)], fill=(250, 249, 244, 255))
    draw.rounded_rectangle([72, 110, 184, 198], radius=16, fill=(250, 249, 244, 255))

    # 门窗与双出口信号点（蓝=美区，红=日区）
    draw.rounded_rectangle([112, 144, 144, 198], radius=8, fill=(26, 98, 74, 255))
    draw.ellipse([82, 124, 104, 146], fill=(56, 132, 255, 255))
    draw.ellipse([152, 124, 174, 146], fill=(238, 92, 92, 255))

    img.save(str(ICON_PATH), format="ICO", sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])


def _check_hr(hr: int, op: str) -> None:
    if hr < 0:
        raise OSError(f"{op} failed HRESULT={hr & 0xFFFFFFFF:#010x}")


def write_native_shortcut(
    lnk_file: Path,
    target_exe: str,
    arguments: str,
    working_dir: str,
    icon_file: str,
    description: str,
) -> None:
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32

    clsid_shell_link = uuid.UUID("00021401-0000-0000-C000-000000000046").bytes_le
    iid_ishell_link_w = uuid.UUID("000214F9-0000-0000-C000-000000000046").bytes_le
    iid_ipersist_file = uuid.UUID("0000010b-0000-0000-C000-000000000046").bytes_le

    ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoInitialize.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    hr_init = ole32.CoInitialize(None)
    p_sl = ctypes.c_void_p()
    p_pf = ctypes.c_void_p()
    try:
        _check_hr(ole32.CoCreateInstance(clsid_shell_link, None, 1, iid_ishell_link_w, ctypes.byref(p_sl)), "CoCreateInstance")
        vt_sl = ctypes.cast(ctypes.cast(p_sl, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))

        fn_qi = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(vt_sl[0])
        fn_rel = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt_sl[2])
        fn_desc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt_sl[7])
        fn_wdir = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt_sl[9])
        fn_args = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt_sl[11])
        fn_show = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(vt_sl[15])
        fn_icon = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)(vt_sl[17])
        fn_path = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt_sl[20])

        _check_hr(fn_path(p_sl, target_exe), "SetPath")
        _check_hr(fn_args(p_sl, arguments), "SetArguments")
        _check_hr(fn_wdir(p_sl, working_dir), "SetWorkingDirectory")
        _check_hr(fn_desc(p_sl, description), "SetDescription")
        _check_hr(fn_show(p_sl, 1), "SetShowCmd")
        _check_hr(fn_icon(p_sl, icon_file, 0), "SetIconLocation")

        _check_hr(fn_qi(p_sl, iid_ipersist_file, ctypes.byref(p_pf)), "QueryInterface(IPersistFile)")
        vt_pf = ctypes.cast(ctypes.cast(p_pf, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        fn_pf_rel = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt_pf[2])
        fn_save = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)(vt_pf[6])
        try:
            _check_hr(fn_save(p_pf, str(lnk_file), 1), "IPersistFile::Save")
        finally:
            fn_pf_rel(p_pf)
        fn_rel(p_sl)
    finally:
        if hr_init >= 0:
            ole32.CoUninitialize()

    shell32.SHChangeNotify(0x08000000, 0x0000, None, None)


def main() -> int:
    build_icon()
    build_rescue_icon()
    write_native_shortcut(
        lnk_file=LNK_PATH,
        target_exe=PYTHONW_EXE,
        arguments=f'"{LAUNCHER_PYW}"',
        working_dir=str(BASE_DIR),
        icon_file=str(ICON_PATH),
        description="住宅IP配置工作台（双住宅出口一键切换 + 一键恢复纯机场原貌 + Clash Verge 热重载）",
    )
    write_native_shortcut(
        lnk_file=RESCUE_LNK_PATH,
        target_exe=PYTHONW_EXE,
        arguments=f'"{RESTORE_PYW}"',
        working_dir=str(BASE_DIR),
        icon_file=str(RESCUE_ICON_PATH),
        description="一键卸载全部住宅代理覆写，0.3秒将 Clash Verge 恢复为纯机场原始状态（保留已存IP）",
    )
    print(f"ICON_OK       : {ICON_PATH} ({ICON_PATH.stat().st_size} B)")
    print(f"RESCUE_ICON_OK: {RESCUE_ICON_PATH} ({RESCUE_ICON_PATH.stat().st_size} B)")
    print(f"LNK_OK        : {LNK_PATH} ({LNK_PATH.stat().st_size} B)")
    print(f"RESCUE_LNK_OK : {RESCUE_LNK_PATH} ({RESCUE_LNK_PATH.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
