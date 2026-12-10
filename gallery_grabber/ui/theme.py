"""
Modern Dark and Light QSS themes (Stitch-inspired design system) for GalleryGrabber.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
from PySide6 import QtCore, QtGui, QtWidgets

_QSS_SVG_DIR = Path(tempfile.gettempdir()) / "gallerygrabber_qss_icons"


def _write_qss_svg(name: str, body: str, color: str) -> str:
    """Writes a tiny cached monochrome SVG for QSS image: url(...) rules and returns its POSIX path."""
    _QSS_SVG_DIR.mkdir(parents=True, exist_ok=True)
    safe_color = color.lstrip("#").lower()
    target = _QSS_SVG_DIR / f"{name}_{safe_color}.svg"
    if not target.exists():
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" '
            f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="3" '
            f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
        )
        target.write_text(svg, encoding="utf-8")
    return target.as_posix()

DARK_PALETTE: dict[str, str] = {
    "bg_main": "#141416",
    "bg_surface": "#1C1C1E",
    "bg_card": "#242426",
    "bg_card_hover": "#2C2C2E",
    "bg_input": "#262629",
    "bg_button": "#2C2C2E",
    "bg_button_hover": "#3A3A3C",
    "bg_button_pressed": "#202022",
    "bg_disabled": "#1E1E20",
    "bg_list_hover": "#2A2A2D",
    "bg_list_selected": "rgba(10, 132, 255, 0.22)",
    "border_subtle": "rgba(255, 255, 255, 0.08)",
    "border_strong": "rgba(255, 255, 255, 0.14)",
    "border_card_hover": "rgba(255, 255, 255, 0.22)",
    "text_primary": "#F5F5F7",
    "text_heading": "#FFFFFF",
    "text_secondary": "#98989D",
    "text_muted": "#6E6E73",
    "accent": "#0A84FF",
    "accent_hover": "#409CFF",
    "accent_pressed": "#0066CC",
    "accent_border": "#0A84FF",
    "accent_soft_bg": "rgba(10, 132, 255, 0.16)",
    "accent_text": "#64B5FF",
    "badge_bg": "#2C2C2E",
    "badge_text": "#E5E5EA",
    "badge_online_bg": "rgba(48, 209, 88, 0.18)",
    "badge_online_text": "#30D158",
    "success_text": "#30D158",
    "danger_bg": "#D70015",
    "danger_hover": "#FF453A",
    "danger_border": "#FF453A",
    "danger_text": "#FFFFFF",
    "cmd_bg": "#18181A",
    "cmd_text": "#D1D1D6",
    "scroll_handle": "#3A3A3C",
    "scroll_handle_hover": "#525257",
    "thumb_bg": "#18181A",
    "status_success": "#30D158",
    "status_info": "#64D2FF",
    "status_warning": "#FFD60A",
    "status_error": "#FF453A",
    "badge_valid_bg": "rgba(48, 209, 88, 0.16)",
    "badge_valid_fg": "#30D158",
    "badge_valid_border": "rgba(48, 209, 88, 0.45)",
    "badge_expired_bg": "rgba(255, 69, 58, 0.16)",
    "badge_expired_fg": "#FF6961",
    "badge_expired_border": "rgba(255, 69, 58, 0.45)",
    "badge_warn_bg": "rgba(255, 214, 10, 0.16)",
    "badge_warn_fg": "#FFD60A",
    "badge_warn_border": "rgba(255, 214, 10, 0.45)",
    "viewer_bg": "#0D0D0F",
    "viewer_overlay_bg": "rgba(28, 28, 30, 0.86)",
}

LIGHT_PALETTE: dict[str, str] = {
    "bg_main": "#FFFFFF",
    "bg_surface": "#F5F5F7",
    "bg_card": "#FFFFFF",
    "bg_card_hover": "#F5F5F7",
    "bg_input": "#FFFFFF",
    "bg_button": "#F5F5F7",
    "bg_button_hover": "#E8E8ED",
    "bg_button_pressed": "#DCDCE0",
    "bg_disabled": "#F5F5F7",
    "bg_list_hover": "#EFEFF4",
    "bg_list_selected": "rgba(0, 122, 255, 0.14)",
    "border_subtle": "#E5E5EA",
    "border_strong": "#D1D1D6",
    "border_card_hover": "#AEAEB2",
    "text_primary": "#1D1D1F",
    "text_heading": "#000000",
    "text_secondary": "#6E6E73",
    "text_muted": "#86868B",
    "accent": "#007AFF",
    "accent_hover": "#0066D6",
    "accent_pressed": "#0051A8",
    "accent_border": "#007AFF",
    "accent_soft_bg": "rgba(0, 122, 255, 0.12)",
    "accent_text": "#0066CC",
    "badge_bg": "#E5E5EA",
    "badge_text": "#1D1D1F",
    "badge_online_bg": "#DCFCE7",
    "badge_online_text": "#166534",
    "success_text": "#248A3D",
    "danger_bg": "#FF3B30",
    "danger_hover": "#D70015",
    "danger_border": "#D70015",
    "danger_text": "#FFFFFF",
    "cmd_bg": "#F5F5F7",
    "cmd_text": "#1D1D1F",
    "scroll_handle": "#C7C7CC",
    "scroll_handle_hover": "#8E8E93",
    "thumb_bg": "#F2F2F7",
    "status_success": "#248A3D",
    "status_info": "#0066CC",
    "status_warning": "#B25000",
    "status_error": "#D70015",
    "badge_valid_bg": "#E8F8ED",
    "badge_valid_fg": "#248A3D",
    "badge_valid_border": "#34C759",
    "badge_expired_bg": "#FFEBEA",
    "badge_expired_fg": "#D70015",
    "badge_expired_border": "#FF3B30",
    "badge_warn_bg": "#FFF6D6",
    "badge_warn_fg": "#995800",
    "badge_warn_border": "#FF9500",
    "viewer_bg": "#F0F0F4",
    "viewer_overlay_bg": "rgba(245, 245, 247, 0.90)",
}


def _build_theme_qss(p: dict[str, str]) -> str:
    check_svg = _write_qss_svg("check", '<polyline points="20 6 9 17 4 12"/>', "#FFFFFF")
    chevron_svg = _write_qss_svg("chevron_down", '<polyline points="6 9 12 15 18 9"/>', p["text_secondary"])
    return f"""
/* Base Application Style */
QWidget {{
    background-color: transparent;
    color: {p['text_primary']};
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
    font-size: 13px;
    outline: none;
}}

QMainWindow, QWidget#centralCanvas, QWidget#explorerCanvas {{
    background-color: {p['bg_main']};
}}

QDialog#framelessDialog {{
    background-color: transparent;
    border: none;
}}

QMessageBox, QInputDialog {{
    background-color: {p['bg_main']};
    border: 1px solid {p['border_strong']};
}}

QFrame#dialogSurface {{
    background-color: {p['bg_main']};
    border: 1px solid {p['border_strong']};
    border-radius: 16px;
}}

QFrame#dialogHeaderBar {{
    background-color: {p['bg_surface']};
    border-bottom: 1px solid {p['border_subtle']};
    border-top-left-radius: 15px;
    border-top-right-radius: 15px;
}}

QFrame#dialogSurface QFrame#statusStrip {{
    border-bottom-left-radius: 15px;
    border-bottom-right-radius: 15px;
}}

QLabel#dialogTitleLabel {{
    font-size: 13px;
    font-weight: 600;
    color: {p['text_heading']};
}}

QToolTip {{
    background-color: {p['bg_card']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 8px;
    padding: 4px 8px;
}}

QScrollArea {{
    background-color: transparent;
    border: none;
}}

/* Headers and Semantic Labels */
QLabel {{
    color: {p['text_primary']};
    background-color: transparent;
}}

QLabel#titleLabel {{
    font-size: 17px;
    font-weight: 700;
    color: {p['text_heading']};
}}

QLabel#subtitleLabel {{
    font-size: 13px;
    color: {p['text_secondary']};
}}

QLabel#sectionTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {p['text_primary']};
    margin-top: 6px;
    margin-bottom: 2px;
}}

QLabel#cardTitle {{
    font-weight: 700;
    font-size: 14px;
    color: {p['text_heading']};
}}

QLabel#sectionCaption {{
    font-weight: 600;
    font-size: 12px;
    color: {p['text_secondary']};
}}

QLabel#mutedLabel {{
    color: {p['text_secondary']};
    font-size: 12px;
}}

QLabel#subMutedLabel {{
    color: {p['text_muted']};
    font-size: 11px;
}}

QLabel#mediaTitle {{
    font-weight: 500;
    font-size: 11px;
    color: {p['text_primary']};
}}

QLabel#folderCardTitle {{
    font-weight: 600;
    font-size: 13px;
    color: {p['text_heading']};
}}

QLabel#thumbPlaceholder {{
    background-color: {p['thumb_bg']};
    color: {p['text_muted']};
    border-radius: 10px;
    font-weight: 600;
}}

QLabel#shortcutBadge {{
    background-color: {p['bg_button']};
    color: {p['text_muted']};
    border: 1px solid {p['border_subtle']};
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
}}

QLabel#freeSpaceLabel {{
    color: {p['text_secondary']};
    font-size: 12px;
    font-weight: 500;
}}

QLabel#footerEngineLabel {{
    color: {p['success_text']};
    font-size: 11px;
    font-weight: 600;
}}

QLabel#breadcrumbSep {{
    color: {p['text_muted']};
    font-size: 15px;
    font-weight: 600;
    padding: 0px 2px;
}}

QLabel#breadcrumbActive {{
    color: {p['accent_text']};
    font-size: 13px;
    font-weight: 700;
    padding: 4px 6px;
}}

/* Stitch Header, Toolbar, Nav Rail, Status Strip */
QFrame#headerBar {{
    background-color: {p['bg_surface']};
    border-bottom: 1px solid {p['border_subtle']};
}}

QFrame#addressBarFrame {{
    background-color: {p['bg_input']};
    border: 1px solid {p['border_subtle']};
    border-radius: 10px;
    padding: 1px 4px;
}}

QFrame#addressBarFrame:hover {{
    border-color: {p['border_card_hover']};
}}

QFrame#subToolbar, QFrame#controlsBar {{
    background-color: {p['bg_surface']};
    border-bottom: 1px solid {p['border_subtle']};
}}

QFrame#controlsBar {{
    border: 1px solid {p['border_subtle']};
    border-radius: 12px;
}}

QFrame#selectionActionBar {{
    background-color: {p['bg_card']};
    border: 1px solid {p['border_strong']};
    border-radius: 20px;
}}

QLabel#selectionSummaryPill {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
}}

QFrame#navRail {{
    background-color: {p['bg_surface']};
    border-right: 1px solid {p['border_subtle']};
}}

QFrame#statusStrip {{
    background-color: {p['bg_surface']};
    border-top: 1px solid {p['border_subtle']};
}}

QFrame#searchBoxFrame {{
    background-color: {p['bg_input']};
    border: 1px solid {p['border_subtle']};
    border-radius: 10px;
}}

QFrame#searchBoxFrame:hover {{
    border-color: {p['border_card_hover']};
}}

QLineEdit#searchLineEdit {{
    background-color: transparent;
    border: none;
    color: {p['text_primary']};
    padding: 4px 6px;
}}

/* Navigation Rail Buttons */
QPushButton#navRailBtn {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 0px;
    font-size: 17px;
}}

QPushButton#navRailBtn:hover {{
    background-color: {p['bg_card_hover']};
    color: {p['text_heading']};
}}

QPushButton#navRailBtn:checked {{
    background-color: {p['accent']};
    color: #FFFFFF;
    border-color: {p['accent_border']};
}}

/* Filter Pill Buttons in Library Bar */
QPushButton#filterTabBtn {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 500;
}}

QPushButton#filterTabBtn:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_primary']};
}}

QPushButton#filterTabBtn:checked {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    font-weight: 600;
}}

/* Compact P / M / G Card Size Preset Buttons */
QPushButton#sizePresetBtn {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 0px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#sizePresetBtn:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_primary']};
}}

QPushButton#sizePresetBtn:checked {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
}}

/* PushButtons */
QPushButton {{
    background-color: {p['bg_button']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 6px 12px;
    min-height: 20px;
    font-weight: 500;
}}

QPushButton:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_card_hover']};
}}

QPushButton:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton:disabled {{
    background-color: {p['bg_disabled']};
    color: {p['text_muted']};
    border-color: {p['border_subtle']};
}}

/* Primary Action Button */
QPushButton#primaryButton, QPushButton#primaryBtn {{
    background-color: {p['accent']};
    color: #FFFFFF;
    border: 1px solid {p['accent_border']};
    font-weight: 600;
}}

QPushButton#primaryButton:hover, QPushButton#primaryBtn:hover {{
    background-color: {p['accent_hover']};
    border-color: {p['accent_pressed']};
}}

QPushButton#primaryButton:pressed, QPushButton#primaryBtn:pressed {{
    background-color: {p['accent_pressed']};
}}

QPushButton#primaryButton:disabled, QPushButton#primaryBtn:disabled {{
    background-color: {p['bg_disabled']};
    color: {p['text_muted']};
    border-color: {p['border_subtle']};
}}

/* Ghost & Icon Header Buttons */
QPushButton#ghostButton {{
    background-color: transparent;
    color: {p['text_primary']};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 4px 10px;
    font-weight: 600;
}}

QPushButton#ghostButton:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_subtle']};
}}

QPushButton#ghostButton:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton#iconButton {{
    background-color: transparent;
    color: {p['text_primary']};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 0px;
}}

QPushButton#iconButton:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_subtle']};
}}

QPushButton#iconButton:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton#iconButton:checked {{
    background-color: {p['accent_soft_bg']};
    border-color: {p['accent_border']};
}}

QPushButton#iconButton:disabled {{
    background-color: transparent;
    color: {p['text_muted']};
    border-color: transparent;
}}

/* Compact Source Card Action Pill Buttons */
QPushButton#sourceCardBtn, QPushButton#sourceCardDangerBtn {{
    background-color: {p['bg_button']};
    color: {p['text_primary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 7px;
    padding: 2px 4px;
    min-width: 0px;
    min-height: 0px;
    font-size: 11px;
    font-weight: 600;
}}

QPushButton#sourceCardBtn:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_strong']};
}}

QPushButton#sourceCardBtn:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton#sourceCardBtn:disabled, QPushButton#sourceCardDangerBtn:disabled {{
    background-color: transparent;
    color: {p['text_muted']};
    border-color: transparent;
}}

QPushButton#sourceCardDangerBtn:hover {{
    background-color: {p['badge_expired_bg']};
    color: {p['badge_expired_fg']};
    border-color: {p['badge_expired_border']};
}}

QPushButton#sourceCardDangerBtn:pressed {{
    background-color: {p['danger_bg']};
    color: #FFFFFF;
    border-color: {p['danger_border']};
}}

QPushButton#sourceCardIconBtn {{
    background-color: {p['bg_button']};
    color: {p['text_primary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 7px;
    padding: 0px;
    min-width: 0px;
    min-height: 0px;
}}

QPushButton#sourceCardIconBtn:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_strong']};
}}

QPushButton#sourceCardIconBtn:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton#sourceCardIconBtn:disabled {{
    background-color: transparent;
    color: {p['text_muted']};
    border-color: transparent;
}}

/* Folder Card Floating Gear Button */
QPushButton#folderCardSettingsBtn {{
    background-color: rgba(20, 20, 22, 0.78);
    color: #FFFFFF;
    border: 1px solid rgba(255, 255, 255, 0.22);
    border-radius: 10px;
    padding: 0px;
    min-width: 0px;
    min-height: 0px;
}}

QPushButton#folderCardSettingsBtn:hover {{
    background-color: {p['accent']};
    border-color: {p['accent_border']};
}}

QPushButton#folderCardSettingsBtn:pressed {{
    background-color: {p['accent_pressed']};
}}

/* Floating Selection Pill Island Buttons */
QPushButton#selectionPrimaryBtn {{
    background-color: {p['accent']};
    color: #FFFFFF;
    border: 1px solid {p['accent_border']};
    border-radius: 14px;
    padding: 0px 12px;
    min-height: 0px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#selectionPrimaryBtn:hover {{
    background-color: {p['accent_hover']};
}}

QPushButton#selectionPrimaryBtn:pressed {{
    background-color: {p['accent_pressed']};
}}

QPushButton#selectionGhostBtn {{
    background-color: transparent;
    color: {p['text_primary']};
    border: 1px solid transparent;
    border-radius: 14px;
    padding: 0px 10px;
    min-height: 0px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#selectionGhostBtn:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_subtle']};
}}

QPushButton#selectionGhostBtn:pressed {{
    background-color: {p['bg_button_pressed']};
}}

QPushButton#selectionCloseBtn {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 13px;
    padding: 0px;
    min-width: 0px;
    min-height: 0px;
}}

QPushButton#selectionCloseBtn:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_heading']};
}}

QPushButton#selectionCloseBtn:pressed {{
    background-color: {p['bg_button_pressed']};
}}

/* Integrated Window Controls & Inspector Dock */
QPushButton#winControlBtn {{
    background-color: {p['bg_button']};
    color: {p['text_secondary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 14px;
    padding: 0px;
}}

QPushButton#winControlBtn:hover {{
    background-color: {p['bg_button_hover']};
    border-color: {p['border_strong']};
    color: {p['text_heading']};
}}

QPushButton#winCloseBtn {{
    background-color: {p['bg_button']};
    color: {p['text_secondary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 14px;
    padding: 0px;
}}

QPushButton#winCloseBtn:hover {{
    background-color: {p['danger_hover']};
    border-color: {p['danger_border']};
    color: #FFFFFF;
}}

QFrame#headerDivider {{
    background-color: {p['border_subtle']};
    max-width: 1px;
    min-width: 1px;
}}

QFrame#inspectorPanel {{
    background-color: {p['bg_surface']};
    border: 1px solid {p['border_subtle']};
    border-radius: 16px;
}}

QFrame#miniPreviewCard, QFrame#optionsDockCard {{
    background-color: {p['bg_card']};
    border: 1px solid {p['border_subtle']};
    border-radius: 12px;
}}

QFrame#miniVideoControls {{
    background-color: {p['bg_surface']};
    border-top: 1px solid {p['border_subtle']};
    border-bottom-left-radius: 11px;
    border-bottom-right-radius: 11px;
}}

/* Progress Bars */
QProgressBar {{
    background-color: {p['bg_input']};
    border: 1px solid {p['border_strong']};
    border-radius: 6px;
    height: 14px;
    text-align: center;
    color: transparent;
}}

QProgressBar::chunk {{
    background-color: {p['accent']};
    border-radius: 5px;
}}

/* Danger Button */
QPushButton#dangerButton {{
    background-color: {p['danger_bg']};
    color: {p['danger_text']};
    border: 1px solid {p['danger_border']};
}}

QPushButton#dangerButton:hover {{
    background-color: {p['danger_hover']};
}}

/* Input Fields */
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {{
    background-color: {p['bg_input']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {p['accent']};
}}

QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border: 1px solid {p['accent']};
}}

QSpinBox {{
    padding-right: 22px;
}}

QSpinBox::up-button, QSpinBox::down-button {{
    background-color: {p['bg_button']};
    border: none;
    border-left: 1px solid {p['border_subtle']};
    width: 18px;
}}

QSpinBox::up-button {{
    border-top-right-radius: 7px;
    border-bottom: 1px solid {p['border_subtle']};
}}

QSpinBox::down-button {{
    border-bottom-right-radius: 7px;
}}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {p['bg_button_hover']};
}}

QComboBox::drop-down {{
    border: none;
    width: 22px;
}}

QComboBox::down-arrow {{
    image: url("{chevron_svg}");
    width: 12px;
    height: 12px;
}}

QComboBox:disabled {{
    background-color: {p['bg_disabled']};
    color: {p['text_muted']};
    border-color: {p['border_subtle']};
}}

QComboBox QAbstractItemView {{
    background-color: {p['bg_card']};
    color: {p['text_primary']};
    selection-background-color: {p['accent']};
    selection-color: #FFFFFF;
    border: 1px solid {p['border_strong']};
    border-radius: 8px;
    padding: 4px;
}}

QPlainTextEdit#cmdConsole {{
    background-color: {p['cmd_bg']};
    color: {p['cmd_text']};
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    border: 1px solid {p['border_subtle']};
    border-radius: 8px;
}}

/* Scrollbars */
QScrollBar:vertical {{
    border: none;
    background-color: transparent;
    width: 8px;
    margin: 0px;
}}

QScrollBar::handle:vertical {{
    background-color: {p['scroll_handle']};
    border-radius: 4px;
    min-height: 25px;
}}

QScrollBar::handle:vertical:hover {{
    background-color: {p['scroll_handle_hover']};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}

QScrollBar:horizontal {{
    border: none;
    background-color: transparent;
    height: 8px;
    margin: 0px;
}}

QScrollBar::handle:horizontal {{
    background-color: {p['scroll_handle']};
    border-radius: 4px;
    min-width: 25px;
}}

/* Sliders */
QSlider::groove:horizontal {{
    border: none;
    height: 4px;
    background: {p['border_strong']};
    border-radius: 2px;
}}

QSlider::handle:horizontal {{
    background: {p['accent']};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}

/* Lists and Trees */
QListWidget, QListView, QTreeWidget {{
    background-color: {p['bg_main']};
    border: 1px solid {p['border_subtle']};
    border-radius: 10px;
    padding: 4px;
}}

QListWidget::item {{
    border-radius: 8px;
    padding: 6px 8px;
}}

QListWidget::item:hover {{
    background-color: {p['bg_list_hover']};
}}

QListWidget::item:selected {{
    background-color: {p['bg_list_selected']};
    color: {p['text_heading']};
}}

/* Checkbox */
QCheckBox {{
    spacing: 8px;
    color: {p['text_primary']};
}}

QCheckBox:disabled {{
    color: {p['text_muted']};
}}

QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border: 1px solid {p['border_strong']};
    border-radius: 4px;
    background-color: {p['bg_input']};
}}

QCheckBox::indicator:hover {{
    border-color: {p['accent']};
}}

QCheckBox::indicator:checked {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    image: url("{check_svg}");
}}

QCheckBox::indicator:disabled {{
    background-color: {p['bg_disabled']};
    border-color: {p['border_subtle']};
}}

/* Semantic Status Labels & Badges */
QLabel#statusSuccess {{
    color: {p['status_success']};
    font-size: 12px;
    font-weight: 500;
}}

QLabel#statusInfo {{
    color: {p['status_info']};
    font-size: 12px;
    font-weight: 500;
}}

QLabel#statusWarning {{
    color: {p['status_warning']};
    font-size: 12px;
    font-weight: 500;
}}

QLabel#statusError {{
    color: {p['status_error']};
    font-size: 12px;
    font-weight: 500;
}}

QLabel#badgeValid {{
    background-color: {p['badge_valid_bg']};
    color: {p['badge_valid_fg']};
    border: 1px solid {p['badge_valid_border']};
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
}}

QLabel#badgeExpired {{
    background-color: {p['badge_expired_bg']};
    color: {p['badge_expired_fg']};
    border: 1px solid {p['badge_expired_border']};
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
}}

QLabel#badgeNoLogin, QLabel#badgeWarning {{
    background-color: {p['badge_warn_bg']};
    color: {p['badge_warn_fg']};
    border: 1px solid {p['badge_warn_border']};
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
}}

/* Frames and Cards */
QFrame#cardFrame, QFrame#siteAuthRow, QFrame#selectionItem {{
    background-color: {p['bg_card']};
    border: 1px solid {p['border_subtle']};
    border-radius: 14px;
}}

QFrame#dialogHeroFrame {{
    background-color: {p['bg_surface']};
    border-bottom: 1px solid {p['border_subtle']};
}}

QFrame#heroIconBadge {{
    background-color: {p['accent_soft_bg']};
    border: 1px solid {p['accent_border']};
    border-radius: 10px;
}}

QFrame#sectionDivider {{
    background-color: {p['border_subtle']};
    max-height: 1px;
    min-height: 1px;
}}

QLabel#providerChip {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}

QPushButton#suggestChipBtn {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 12px;
    padding: 2px 10px;
    min-height: 18px;
    font-size: 11px;
    font-weight: 600;
}}

QFrame#tagChipBlacklist {{
    background-color: {p['badge_expired_bg']};
    color: {p['badge_expired_fg']};
    border: 1px solid {p['badge_expired_border']};
    border-radius: 12px;
}}

QFrame#tagChipBlacklist QLabel {{
    color: {p['badge_expired_fg']};
    font-size: 11px;
    font-weight: 600;
}}

QFrame#tagChipWhitelist {{
    background-color: {p['badge_valid_bg']};
    color: {p['badge_valid_fg']};
    border: 1px solid {p['badge_valid_border']};
    border-radius: 12px;
}}

QFrame#tagChipWhitelist QLabel {{
    color: {p['badge_valid_fg']};
    font-size: 11px;
    font-weight: 600;
}}

QFrame#tagChipInherited {{
    background-color: {p['badge_bg']};
    color: {p['text_secondary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 12px;
}}

QFrame#tagChipInherited QLabel {{
    color: {p['text_secondary']};
    font-size: 11px;
    font-weight: 500;
}}

QToolButton#tagChipRemoveBtn {{
    background-color: transparent;
    border: none;
    border-radius: 8px;
    color: {p['text_secondary']};
    font-size: 13px;
    font-weight: 700;
    padding: 0px;
}}

QToolButton#tagChipRemoveBtn:hover {{
    background-color: {p['border_strong']};
    color: {p['text_primary']};
}}

QPushButton#tagChipPreset {{
    background-color: {p['bg_button']};
    color: {p['text_secondary']};
    border: 1px dashed {p['border_strong']};
    border-radius: 11px;
    padding: 2px 9px;
    min-height: 18px;
    font-size: 11px;
    font-weight: 500;
}}

QPushButton#tagChipPreset:hover {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
}}

QFrame#tagFilterBanner {{
    background-color: {p['accent_soft_bg']};
    border: 1px solid {p['accent_border']};
    border-radius: 10px;
}}

QPushButton#suggestChipBtn:hover {{
    background-color: {p['accent']};
    color: #FFFFFF;
    border-color: {p['accent_border']};
}}

QScrollArea#transparentScroll, QScrollArea#transparentScroll > QWidget > QWidget {{
    background-color: transparent;
    border: none;
}}

QFrame#siteAuthRow:hover, QFrame#selectionItem:hover {{
    border-color: {p['accent']};
    background-color: {p['bg_card_hover']};
}}

/* Splitter */
QSplitter::handle {{
    background-color: transparent;
}}

/* Inspector Segmented Tabs */
QTabWidget#inspectorTabs::pane {{
    border: none;
    border-top: 1px solid {p['border_subtle']};
    background-color: transparent;
    padding: 8px 0px 0px 0px;
}}

QTabWidget#inspectorTabs QTabBar {{
    background-color: {p['bg_input']};
    border-radius: 8px;
}}

QTabWidget#inspectorTabs QTabBar::tab {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 12px;
    margin: 2px;
    font-size: 12px;
    font-weight: 500;
}}

QTabWidget#inspectorTabs QTabBar::tab:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_primary']};
}}

QTabWidget#inspectorTabs QTabBar::tab:selected {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    font-weight: 600;
}}

/* Eagle / Apple Photos Left Sidebar & Workspace Views */
QFrame#leftSidebar {{
    background-color: {p['bg_surface']};
    border-right: 1px solid {p['border_subtle']};
}}

QLabel#sidebarSectionLabel {{
    color: {p['text_muted']};
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.6px;
    padding: 6px 8px 2px 8px;
}}

QPushButton#sidebarNavItem {{
    background-color: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 6px 10px;
    text-align: left;
    font-weight: 500;
    min-height: 18px;
}}

QPushButton#sidebarNavItem:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_primary']};
}}

QPushButton#sidebarNavItem:checked {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    font-weight: 600;
}}

QFrame#viewHeaderBar {{
    background-color: {p['bg_surface']};
    border: 1px solid {p['border_subtle']};
    border-radius: 12px;
}}

QFrame#emptyViewCard {{
    background-color: {p['bg_card']};
    border: 1px solid {p['border_subtle']};
    border-radius: 16px;
}}

/* Tabs (SettingsDialog - Segmented Pill Style) */
QTabWidget#settingsTabs::pane {{
    border: none;
    background-color: transparent;
    padding: 8px 0px 0px 0px;
}}

QTabWidget#settingsTabs::tab-bar {{
    alignment: left;
}}

QTabBar::tab {{
    background-color: {p['bg_card']};
    color: {p['text_secondary']};
    border: 1px solid {p['border_subtle']};
    border-radius: 10px;
    padding: 7px 16px;
    margin-right: 8px;
    font-weight: 500;
}}

QTabBar::tab:hover {{
    background-color: {p['bg_button_hover']};
    color: {p['text_primary']};
}}

QTabBar::tab:selected {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    font-weight: 600;
}}

/* Badges */
QLabel#badge {{
    background-color: {p['badge_bg']};
    color: {p['badge_text']};
    border: 1px solid {p['border_strong']};
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}}

QLabel#badgeOnline {{
    background-color: {p['badge_online_bg']};
    color: {p['badge_online_text']};
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}}

/* Menus */
QMenu {{
    background-color: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 12px;
    padding: 6px;
    font-size: 12px;
    font-weight: 500;
}}

QMenu::item {{
    padding: 7px 14px 7px 10px;
    border-radius: 8px;
    margin: 1px 0px;
    min-width: 150px;
}}

QMenu::item:selected {{
    background-color: {p['accent']};
    color: #FFFFFF;
}}

QMenu::item:disabled {{
    color: {p['text_muted']};
    background-color: transparent;
}}

QMenu::icon {{
    padding-left: 6px;
    padding-right: 6px;
}}

QMenu::separator {{
    height: 1px;
    background-color: {p['border_subtle']};
    margin: 5px 8px;
}}

/* Media Viewer & Player Modernization */
QFrame#viewerCanvas {{
    background-color: {p['viewer_bg']};
    border: none;
    border-bottom-left-radius: 15px;
    border-bottom-right-radius: 15px;
}}

QFrame#viewerFloatingBar {{
    background-color: {p['viewer_overlay_bg']};
    border: 1px solid {p['border_strong']};
    border-radius: 12px;
}}

QPushButton#viewerNavOverlay {{
    background-color: {p['viewer_overlay_bg']};
    border: 1px solid {p['border_strong']};
    border-radius: 19px;
    padding: 0px;
}}

QPushButton#viewerNavOverlay:hover {{
    background-color: {p['bg_button_hover']};
    border: 1px solid {p['accent']};
}}

QPushButton#viewerNavOverlay:disabled {{
    background-color: transparent;
    border: 1px solid transparent;
}}

QLabel#viewerOsd {{
    background-color: {p['viewer_overlay_bg']};
    color: {p['text_heading']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}}

QFrame#viewerInfoDrawer {{
    background-color: {p['bg_surface']};
    border-left: 1px solid {p['border_subtle']};
}}

QFrame#viewerFilmstrip {{
    background-color: {p['bg_surface']};
    border-top: 1px solid {p['border_subtle']};
    border-bottom-left-radius: 15px;
    border-bottom-right-radius: 15px;
}}

QPushButton#viewerFilmstripItem {{
    background-color: {p['thumb_bg']};
    border: 2px solid transparent;
    border-radius: 8px;
    padding: 2px;
}}

QPushButton#viewerFilmstripItem:hover {{
    border: 2px solid {p['border_card_hover']};
}}

QPushButton#viewerFilmstripItem[selected="true"] {{
    border: 2px solid {p['accent']};
    background-color: {p['accent_soft_bg']};
}}

QSlider#viewerTimelineSlider::groove:horizontal {{
    height: 4px;
    background: {p['border_strong']};
    border-radius: 2px;
}}

QSlider#viewerTimelineSlider::groove:horizontal:hover {{
    height: 6px;
    border-radius: 3px;
}}

QSlider#viewerTimelineSlider::sub-page:horizontal {{
    background: {p['accent']};
    border-radius: 2px;
}}

QSlider#viewerTimelineSlider::handle:horizontal {{
    background: {p['text_heading']};
    border: 2px solid {p['accent']};
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
}}

QFrame#viewerBarDivider {{
    background-color: {p['border_subtle']};
    max-width: 1px;
    min-width: 1px;
    margin: 6px 4px;
}}

QPushButton#viewerPrimaryPlayBtn {{
    background-color: {p['accent']};
    color: #FFFFFF;
    border: none;
    border-radius: 16px;
    padding: 0px;
}}

QPushButton#viewerPrimaryPlayBtn:hover {{
    background-color: {p['accent_hover']};
}}

QPushButton#viewerPrimaryPlayBtn:pressed {{
    background-color: {p['accent_pressed']};
}}

QPushButton#viewerPillBtn {{
    background-color: transparent;
    color: {p['text_primary']};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 0px 7px;
    font-size: 11px;
    font-weight: 600;
}}

QPushButton#viewerPillBtn:hover {{
    background-color: {p['bg_button_hover']};
    border: 1px solid {p['border_subtle']};
}}

QPushButton#viewerPillBtn:checked {{
    background-color: {p['accent_soft_bg']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
}}

QLabel#viewerSliderBadge {{
    background-color: {p['bg_card']};
    color: {p['text_heading']};
    border: 1px solid {p['border_strong']};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 600;
}}
"""


DARK_THEME_QSS = _build_theme_qss(DARK_PALETTE)
LIGHT_THEME_QSS = _build_theme_qss(LIGHT_PALETTE)


def normalize_theme(theme: str | None) -> str:
    return "light" if str(theme or "").lower() == "light" else "dark"


def get_theme_qss(theme: str | None = "dark") -> str:
    return LIGHT_THEME_QSS if normalize_theme(theme) == "light" else DARK_THEME_QSS


def apply_theme(theme: str | None = "dark") -> str:
    """Applies the dark or light QSS theme to the active QApplication instance."""
    resolved = normalize_theme(theme)
    app = QtWidgets.QApplication.instance()
    if app is not None:
        app.setProperty("gallerygrabber_theme", resolved)
        app.setStyleSheet(get_theme_qss(resolved))
    try:
        from gallery_grabber.ui.icons import clear_icon_cache
        clear_icon_cache()
    except Exception:
        pass
    return resolved


def is_dark_theme(theme: str | None = None) -> bool:
    if theme is not None:
        return normalize_theme(theme) == "dark"
    app = QtWidgets.QApplication.instance()
    if app is not None:
        prop = app.property("gallerygrabber_theme")
        if prop in ("dark", "light"):
            return prop == "dark"
    return True


def get_accent_color(theme: str | None = None) -> str:
    """Returns the single active Apple-blue accent hex color for painted/vector elements."""
    return DARK_PALETTE["accent"] if is_dark_theme(theme) else LIGHT_PALETTE["accent"]


class _StyledMenu(QtWidgets.QMenu):
    """Floating rounded menu painting its own background so parent stylesheets never leak in."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowFlags(
            self.windowFlags()
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("QMenu { background-color: transparent; border: none; padding: 6px; }")

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        dark = is_dark_theme()
        bg = QtGui.QColor(DARK_PALETTE["bg_surface"] if dark else LIGHT_PALETTE["bg_surface"])
        border = QtGui.QColor(255, 255, 255, 38) if dark else QtGui.QColor("#D1D1D6")
        rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QtGui.QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 12.0, 12.0)
        painter.end()
        super().paintEvent(event)


def create_styled_menu(parent=None, title: str = "") -> QtWidgets.QMenu:
    """Creates a floating rounded QMenu styled to match the frameless Apple/Eagle theme."""
    return _StyledMenu(title, parent) if title else _StyledMenu(parent)
