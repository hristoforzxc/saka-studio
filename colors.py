"""Theme roles shared by native Qt controls and custom disassembly renderers."""

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette

# The five public constants are role names, resolved at paint time.
ACCENT, BLUE, GOLD, DIM, TEXT = "accent", "blue", "number", "dim", "text"
LIGHT = {
    "chrome": "#eff1f4",
    "pane": "#ffffff",
    "line": "#c4c9d0",
    "border": "#aeb5bf",
    "header": "#e8ebef",
    "text": "#1c2028",
    "dim": "#525e70",
    "disabled": "#777f8a",
    "quiet": "#fafbfc",
    "field": "#ffffff",
    "selected": "#cce1fb",
    "onSelect": "#0c213d",
    "hover": "#e4eefb",
    "hot": "#2870bf",
    "accent": "#006658",
    "blue": "#134c9d",
    "number": "#995000",
    "comment": "#26723c",
    "branch": "#a02432",
    "mnemonic": "#151b24",
    "register": "#173faa",
    "symbol": "#632391",
    "marker": "#e7ad3d",
    "guide": "#8b96a6",
    "arrow": "#176cca",
    "notice": "#fff1cc",
    "warn": "#813b09",
    "mutedBg": "#f1f3f6",
    "binary": "#7851a4",
    "utf": "#147162",
    "codeBg": "#ffffff",
    "selectedCode": "#d7e8ff",
    "active": "#1d569c",
    "null": "#81899a",
    "sectionCode": "#6296d7",
    "sectionData": "#77b597",
    "sectionMeta": "#b9a0d6",
    "sectionRead": "#93b8c7",
    "focus": "#1c65b2",
    "button": "#f7f8fa",
    "labelBg": "#f1f4f9",
    "lineText": "#444d5c",
}
DARK = {
    "chrome": "#292c31",
    "pane": "#1d2025",
    "line": "#42464f",
    "border": "#555c68",
    "header": "#32363e",
    "text": "#e4e7ed",
    "dim": "#adb6c6",
    "disabled": "#828b98",
    "quiet": "#20242a",
    "field": "#202329",
    "selected": "#384f70",
    "onSelect": "#f5f8ff",
    "hover": "#323e50",
    "hot": "#80b5fa",
    "accent": "#72dec3",
    "blue": "#8cbcff",
    "number": "#ffb978",
    "comment": "#93c886",
    "branch": "#ff8f98",
    "mnemonic": "#ebeff4",
    "register": "#91c9ff",
    "symbol": "#d1a7ff",
    "marker": "#f9c653",
    "guide": "#657084",
    "arrow": "#78b7ff",
    "notice": "#4e3926",
    "warn": "#ffd595",
    "mutedBg": "#25292f",
    "binary": "#cda7ff",
    "utf": "#77d4bd",
    "codeBg": "#1c1f24",
    "selectedCode": "#304563",
    "active": "#9dc6ff",
    "null": "#8b95a6",
    "sectionCode": "#466f9e",
    "sectionData": "#3d806a",
    "sectionMeta": "#785f94",
    "sectionRead": "#487986",
    "focus": "#78a9f1",
    "button": "#373b43",
    "labelBg": "#252a32",
    "lineText": "#bcc3d1",
}
THEMES = {"light": LIGHT, "dark": DARK}
colors = LIGHT.copy()


def tint(role):
    return colors.get(role, role)


def paint(role):
    return QColor(tint(role))


def set_theme(app, name="light"):
    colors.update(THEMES.get(name, LIGHT))
    app.setProperty("sakaTheme", name)
    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 9))
    palette = QPalette()
    roles = {
        "Window": "chrome",
        "WindowText": TEXT,
        "Text": TEXT,
        "Base": "pane",
        "AlternateBase": "quiet",
        "Button": "button",
        "ButtonText": TEXT,
        "Highlight": "selected",
        "HighlightedText": "onSelect",
        "PlaceholderText": "dim",
        "ToolTipBase": "pane",
        "ToolTipText": TEXT,
        "Link": BLUE,
        "Light": "button",
        "Mid": "line",
        "Dark": "border",
        "Shadow": "border",
        "BrightText": TEXT,
    }
    for key, value in roles.items():
        palette.setColor(getattr(QPalette.ColorRole, key), paint(value))
    for key in ("Text", "ButtonText", "WindowText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, key), paint("disabled"))
    app.setPalette(palette)
    style = Path(__file__).with_name("theme.qss").read_text(encoding="utf8")
    for role in sorted(colors, key=len, reverse=True):
        style = style.replace("@" + role, colors[role])
    app.setStyleSheet(style)
