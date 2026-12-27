"""Windows product information used by both build scripts."""

from datetime import date

from PyInstaller.utils.win32 import icon, versioninfo as vi

from app_info import ICON, NAME


def product_info(stem, description=NAME):
    built = date.today()
    version = (built.year, built.month, built.day, 0)
    fields = [
        vi.StringStruct("FileVersion", ".".join(map(str, version))),
        vi.StringStruct("ProductVersion", built.isoformat()),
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
