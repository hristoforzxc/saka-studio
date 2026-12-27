"""Windows product information used by both build scripts."""

from PyInstaller.utils.win32 import icon
from PyInstaller.utils.win32 import versioninfo as vi

from app_info import ICON, NAME, VERSION


def product_info(stem, description=NAME):
    version = VERSION
    fields = [
        vi.StringStruct("FileVersion", ".".join(map(str, version))),
        vi.StringStruct("ProductVersion", ".".join(map(str, version))),
        vi.StringStruct("ProductName", NAME),
        vi.StringStruct("FileDescription", description),
        vi.StringStruct("InternalName", stem),
        vi.StringStruct("OriginalFilename", stem + ".exe"),
    ]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            vi.StringFileInfo([vi.StringTable("040904B0", fields)]),
            vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
        ],
    )


def apply_cli_resources(path):
    icon.CopyIcons_FromIco(str(path), [str(ICON)])
    vi.write_version_info_to_executable(str(path), product_info(path.stem, NAME + " CLI"))
