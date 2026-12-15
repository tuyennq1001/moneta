let books = [];
let currentView = "new"; // "new" | "detail" | "reader"
let currentBookId = null;
let currentBookDetail = null;
const sourceVersionSelections = new Map();
let settingsData = null;
let settingsModalOpener = null;
let settingsModalDraft = null;
let activeSettingsTab = "general";
let amazonStatus = null;
let amazonStatusRevision = 0;
let amazonLoginPending = false;
let amazonStopPending = false;
let amazonLibraryPending = false;
let amazonLoginError = "";
let amazonLoginRequired = false;
let amazonLoginAttemptId = "";
let translateImmediately = false;
let selectedTargetLang = "vi";
let selectedSpeedProfile = "safe";
let translationPanelState = null;
let translationModelCatalog = {};
let selectedShelfAsins = new Set();
let shelfSearchQuery = "";
let shelfStatusFilter = "all";
let shelfShowExtras = false;
let batchQueueState = null;
let lastBatchSignature = "";
let updateState = null;
let updateActionBusy = false;
let updateBannerDismissedVersion = "";

const SPEED_HINTS = {
  safe: "🛡️ 2.2–4.8s/trang + tự nghỉ 8–15s mỗi 25–40 trang; tự giới hạn tối đa 3 cuốn tải mới/ngày (cuốn dư chờ sang ngày mới).",
  balanced: "⚖️ 1.4–2.8s/trang + tự nghỉ 5–9s mỗi 35–50 trang; cân bằng tốc độ và độ an toàn tài khoản.",
  fast: "⚡ 0.7–1.2s/trang, không quãng nghỉ — chỉ nên dùng khi test nhanh vài chục trang đầu."
};

const LANG_META = {
  vi: { icon: "🇻🇳", label: "Tiếng Việt" },
  en: { icon: "🇬🇧", label: "Tiếng Anh" },
  ja: { icon: "🇯🇵", label: "Tiếng Nhật" }
};
const DISPLAY_LANG_CODES = ["ja", "vi", "en"];
const JAPANESE_SCRIPT_RE = /[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]/;
const VIETNAMESE_DIACRITICS_RE = /[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]/i;
const SOURCE_VERSION_DATE_FORMATTER = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"
});
const EDITION_DATE_FORMATTER = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit"
});

// Reader state
let previewData = null;
let readerMode = "auto";
let readerTranslationId = "";
const readerTitleTranslationsPending = new Set();
let readerChapterIdx = 0;
let readerPageIdx = 0;
let readerTotalPages = 1;
let readerStridePx = 0;
let readerLayout = "horizontal"; // "horizontal" | "vertical"
let readerSpreadCols = 1; // 1 | 2
let readerImgIdx = 0;
let readerFontSize = 16;

const $ = (id) => document.getElementById(id);
const APP_THEME_STORAGE_KEY = "moneta-theme";

const APP_ICONS = {
  home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>',
  key: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>',
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  stop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
  play: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
  refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
  rotateCcw: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>',
  link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>',
  checkAll: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
  clearSelection: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="9" x2="15" y2="15"/><line x1="15" y1="9" x2="9" y2="15"/></svg>',
  clearList: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14h10l1-14"/></svg>',
  sparkles: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>',
  laptop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2"/><line x1="2" y1="20" x2="22" y2="20"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>',
  save: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
  alertCheck: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="m9 15 2 2 4-4"/></svg>',
  image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>',
  fastForward: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="13 19 22 12 13 5 13 19"/><polygon points="2 19 11 12 2 5 2 19"/></svg>',
  camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg>',
  upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
  markdown: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M8 17v-5l2 2.5L12 12v5"/><path d="M15 15l1.5 2 1.5-2"/><path d="M16.5 12v5"/></svg>',
  arrowLeft: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/></svg>',
  openBook: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>',
  list: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>',
  sliders: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>',
  columns: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="12" y1="4" x2="12" y2="20"/></svg>',
  scroll: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v18"/><polyline points="8 7 12 3 16 7"/><polyline points="8 17 12 21 16 17"/></svg>',
  fontMinus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="8" y1="11" x2="14" y2="11"/></svg>',
  fontPlus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>',
  wand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 4-1 1 4 4 1-1a2.828 2.828 0 1 0-4-4Z"/><path d="m13 6-9 9a2.121 2.121 0 0 0 3 3l9-9"/><path d="M5 6h2"/><path d="M6 5v2"/><path d="M19 13h2"/><path d="M20 12v2"/></svg>',
  chevronLeft: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>',
  chevronRight: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>',
  chevronUp: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
  copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  star: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  starFilled: '<svg viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  externalLink: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
  more: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg>',
};

function hydrateIconButtons(root = document) {
  root.querySelectorAll?.("[data-icon]").forEach((el) => {
    const iconName = el.dataset.icon;
    if (iconName && APP_ICONS[iconName]) {
      el.innerHTML = APP_ICONS[iconName];
      el.setAttribute("data-icon-btn", "");
    }
    const tooltip = el.dataset.tooltip || el.getAttribute("aria-label") || el.getAttribute("title") || "";
    if (tooltip) {
      el.dataset.tooltip = tooltip;
      el.setAttribute("aria-label", tooltip);
      el.removeAttribute("title");
    }
  });
}

function setActionButton(btn, label, iconName = null, opts = {}) {
  if (!btn) return;
  if (label) {
    if (btn.dataset) btn.dataset.tooltip = label;
    btn.setAttribute?.("aria-label", label);
    btn.removeAttribute?.("title");
  }
  if (iconName && APP_ICONS[iconName] && "innerHTML" in btn) {
    btn.innerHTML = APP_ICONS[iconName];
    btn.setAttribute?.("data-icon-btn", "");
  }
  if (opts.spinning !== undefined) {
    btn.classList?.toggle("app-icon-spin", Boolean(opts.spinning));
  }
  if (opts.active !== undefined) {
    btn.classList?.toggle("is-active", Boolean(opts.active));
  }
}

let activeTooltipTarget = null;
let globalTooltipListenersBound = false;

function getAppTooltipEl() {
  let el = $("appTooltip");
  if (!el && document.body) {
    el = document.createElement("div");
    el.id = "appTooltip";
    el.className = "app-tooltip";
    el.setAttribute("role", "tooltip");
    el.hidden = true;
    document.body.appendChild(el);
  }
  return el;
}

function hideGlobalTooltip() {
  activeTooltipTarget = null;
  const tip = $("appTooltip");
  if (tip) tip.hidden = true;
}

function showGlobalTooltip(target) {
  const text = target?.dataset?.tooltip?.trim();
  if (!text) {
    hideGlobalTooltip();
    return;
  }
  const tip = getAppTooltipEl();
  if (!tip) return;
  activeTooltipTarget = target;
  tip.textContent = text;
  tip.hidden = false;
  const rect = target.getBoundingClientRect();
  const tipRect = tip.getBoundingClientRect();
  const gap = 7;
  let top = rect.top - tipRect.height - gap;
  if (top < 8) {
    top = rect.bottom + gap;
  }
  const centeredLeft = rect.left + (rect.width - tipRect.width) / 2;
  const left = Math.max(8, Math.min(window.innerWidth - tipRect.width - 8, centeredLeft));
  tip.style.top = `${Math.round(top)}px`;
  tip.style.left = `${Math.round(left)}px`;
}

function bindGlobalTooltipListeners() {
  if (globalTooltipListenersBound) return;
  globalTooltipListenersBound = true;
  document.addEventListener("mouseover", (event) => {
    const target = event.target?.closest?.("[data-tooltip]");
    if (!target) return;
    if (target === activeTooltipTarget) return;
    showGlobalTooltip(target);
  });
  document.addEventListener("mouseout", (event) => {
    if (!activeTooltipTarget) return;
    const related = event.relatedTarget?.closest?.("[data-tooltip]");
    if (related === activeTooltipTarget) return;
    if (!activeTooltipTarget.contains(event.relatedTarget)) {
      hideGlobalTooltip();
    }
  });
  document.addEventListener("focusin", (event) => {
    const target = event.target?.closest?.("[data-tooltip]");
    if (target) showGlobalTooltip(target);
  });
  document.addEventListener("focusout", (event) => {
    if (!activeTooltipTarget) return;
    if (event.target?.closest?.("[data-tooltip]") === activeTooltipTarget) {
      hideGlobalTooltip();
    }
  });
  document.addEventListener("click", hideGlobalTooltip, { capture: true });
  window.addEventListener("scroll", hideGlobalTooltip, { capture: true, passive: true });
  window.addEventListener("resize", hideGlobalTooltip);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideGlobalTooltip();
  });
}

function applyAppTheme(theme, persist = false) {
  const activeTheme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = activeTheme;
  const nextThemeLabel = activeTheme === "dark"
    ? "Chuyển sang giao diện sáng"
    : "Chuyển sang giao diện tối";
  const themeButton = $("themeToggleBtn");
  if (themeButton) {
    if (themeButton.dataset) themeButton.dataset.tooltip = nextThemeLabel;
    themeButton.removeAttribute?.("title");
    themeButton.setAttribute("aria-label", nextThemeLabel);
    $("themeIconSun").hidden = activeTheme !== "dark";
    $("themeIconMoon").hidden = activeTheme !== "light";
  }
  if (persist) {
    try {
      localStorage.setItem(APP_THEME_STORAGE_KEY, activeTheme);
    } catch (_) {}
  }
}

function initializeAppTheme() {
  let savedTheme = "dark";
  try {
    savedTheme = localStorage.getItem(APP_THEME_STORAGE_KEY) || "dark";
  } catch (_) {}
  applyAppTheme(savedTheme);
}

initializeAppTheme();

$("editionsMatrix").addEventListener("focusout", (event) => {
  if (!event.target.matches(".edition-source-select")) return;
  window.setTimeout(() => {
    if (document.activeElement?.matches("#editionsMatrix .edition-source-select")) return;
    if (hasOpenEditionMenu()) {
      editionsMatrixRenderDeferred = true;
      return;
    }
    if (currentView !== "detail" || !currentBookDetail) return;
    renderEditionsMatrix(
      currentBookDetail,
      currentBookDetail.latest_job?.status === "running"
    );
  }, 0);
});

async function api(path, options = {}) {
  const resp = await fetch(path, options);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

async function loadEnvironmentLabel() {
  try {
    const health = await api("/api/health");
    if (health.env === "dev") {
      $("environmentBadge").hidden = false;
      document.title = "Moneta [DEV]";
    }
  } catch (_) {}
}

function formatUpdateBytes(bytes) {
  const num = Number(bytes || 0);
  if (num <= 0) return "";
  if (num < 1024 * 1024) return `${Math.max(1, Math.round(num / 1024))} KB`;
  return `${(num / (1024 * 1024)).toFixed(1)} MB`;
}

function renderUpdateUI() {
  const state = updateState;
  const currentVersion = state?.current_version || settingsData?.app_version || "";
  const env = state?.env || settingsData?.app_env || "prod";
  const supported = state ? Boolean(state.supported) : env !== "dev";

  if ($("setUpdateCurrentVersion")) {
    $("setUpdateCurrentVersion").textContent = currentVersion ? `Moneta v${currentVersion}` : "Moneta";
  }
  if ($("setUpdateEnvBadge")) {
    const isDev = !supported;
    $("setUpdateEnvBadge").textContent = isDev ? "DEV" : "PROD";
    $("setUpdateEnvBadge").className = `status-pill ${isDev ? "status-warn" : "status-ok"}`;
  }
  if ($("setAutoCheckUpdates")) {
    $("setAutoCheckUpdates").disabled = !supported;
    if (!supported) $("setAutoCheckUpdates").checked = false;
  }
  if ($("setAutoDownloadUpdates")) {
    $("setAutoDownloadUpdates").disabled = !supported || !Boolean($("setAutoCheckUpdates")?.checked);
    if (!supported) $("setAutoDownloadUpdates").checked = false;
  }
  if ($("setCheckUpdatesBtn")) {
    $("setCheckUpdatesBtn").disabled = !supported || updateActionBusy || state?.status === "checking";
  }

  const isDownloading = state?.download_state === "downloading";
  const canDownload = Boolean(
    supported &&
      state?.update_available &&
      state?.asset_url &&
      !state?.can_install &&
      !isDownloading &&
      state?.download_state !== "ready"
  );
  const canInstall = Boolean(supported && state?.can_install);
  const showReleaseLink = Boolean(
    supported &&
      state?.release_url &&
      state?.update_available &&
      (!state?.asset_url || state?.is_git_checkout)
  );

  let statusText = state?.message || "";
  if (!supported) {
    statusText = "Bản Dev tự động tắt cập nhật để không ghi đè mã nguồn và dữ liệu thử nghiệm.";
  } else if (isDownloading) {
    const dl = formatUpdateBytes(state.downloaded_bytes);
    const total = formatUpdateBytes(state.total_bytes);
    const pct =
      state.total_bytes > 0
        ? ` (${Math.min(100, Math.round((state.downloaded_bytes / state.total_bytes) * 100))}%)`
        : "";
    statusText = `Đang tải ngầm v${state.latest_version}${dl ? `: ${dl}${total ? ` / ${total}` : ""}${pct}` : "…"}`;
  } else if (state?.update_available && state?.is_git_checkout && state?.download_state === "ready") {
    statusText = `Đã tải v${state.latest_version} vào thư mục dữ liệu (đang chạy từ Git repo nên không tự ghi đè).`;
  }

  if ($("setUpdateStatusText")) {
    $("setUpdateStatusText").textContent = statusText;
  }
  if ($("setUpdateCheckedMeta")) {
    if (!supported) {
      $("setUpdateCheckedMeta").textContent = "";
    } else if (state?.checked_at) {
      const formatted = SOURCE_VERSION_DATE_FORMATTER.format(new Date(state.checked_at));
      $("setUpdateCheckedMeta").textContent = `Kiểm tra lần cuối: ${formatted}`;
    } else {
      $("setUpdateCheckedMeta").textContent = "Chưa kiểm tra từ GitHub Releases.";
    }
  }
  if ($("setDownloadUpdateBtn")) {
    $("setDownloadUpdateBtn").hidden = !canDownload;
    $("setDownloadUpdateBtn").disabled = updateActionBusy;
  }
  if ($("setInstallUpdateBtn")) {
    $("setInstallUpdateBtn").hidden = !canInstall;
    $("setInstallUpdateBtn").disabled = updateActionBusy;
  }
  if ($("setOpenReleaseLink")) {
    $("setOpenReleaseLink").hidden = !showReleaseLink;
    if (state?.release_url) $("setOpenReleaseLink").href = state.release_url;
  }
  if ($("setUpdateNotesWrap") && $("setUpdateNotesBody")) {
    const notes = String(state?.release_notes || "").trim();
    $("setUpdateNotesWrap").hidden = !(supported && state?.update_available && notes);
    $("setUpdateNotesBody").textContent = notes;
  }

  const banner = $("appUpdateBanner");
  if (!banner) return;
  const latestVer = String(state?.latest_version || "");
  const shouldShowBanner = Boolean(
    supported &&
      state?.update_available &&
      latestVer &&
      updateBannerDismissedVersion !== latestVer &&
      (canInstall || isDownloading || canDownload || showReleaseLink)
  );
  banner.hidden = !shouldShowBanner;
  if (!shouldShowBanner) return;

  $("appUpdateBannerTitle").textContent = canInstall
    ? `Đã tải sẵn Moneta v${latestVer}`
    : isDownloading
    ? `Đang tải ngầm Moneta v${latestVer}…`
    : `Có bản cập nhật mới: Moneta v${latestVer}`;
  $("appUpdateBannerDesc").textContent = statusText;
  $("bannerDownloadUpdateBtn").hidden = !canDownload;
  $("bannerDownloadUpdateBtn").disabled = updateActionBusy;
  $("bannerInstallUpdateBtn").hidden = !canInstall;
  $("bannerInstallUpdateBtn").disabled = updateActionBusy;
  $("bannerOpenReleaseLink").hidden = !showReleaseLink;
  if (state?.release_url) $("bannerOpenReleaseLink").href = state.release_url;
}

async function loadUpdateStatus() {
  try {
    updateState = await api("/api/updates/status");
    renderUpdateUI();
  } catch (_) {}
}

async function checkForUpdatesNow() {
  if (updateActionBusy) return;
  updateActionBusy = true;
  renderUpdateUI();
  try {
    const autoDownload = Boolean($("setAutoDownloadUpdates")?.checked ?? settingsData?.auto_download_updates);
    updateState = await api("/api/updates/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto_download: autoDownload })
    });
    updateBannerDismissedVersion = "";
  } catch (err) {
    if (updateState) {
      updateState = { ...updateState, status: "error", message: err?.message || "Không kiểm tra được cập nhật." };
    }
  } finally {
    updateActionBusy = false;
    renderUpdateUI();
  }
}

async function downloadUpdateNow() {
  if (updateActionBusy) return;
  updateActionBusy = true;
  renderUpdateUI();
  try {
    updateState = await api("/api/updates/download", { method: "POST" });
  } catch (err) {
    alert(err?.message || "Không tải được bản cập nhật.");
  } finally {
    updateActionBusy = false;
    renderUpdateUI();
  }
}

async function installUpdateNow() {
  if (updateActionBusy || !updateState?.can_install) return;
  const targetVer = updateState.latest_version || "";
  if (
    !confirm(
      `Moneta sẽ tạm đóng để cập nhật lên v${targetVer} và tự mở lại (dữ liệu sách được giữ nguyên). Tiếp tục?`
    )
  ) {
    return;
  }
  updateActionBusy = true;
  renderUpdateUI();
  try {
    const hasMacBridge = Boolean(window.webkit?.messageHandlers?.monetaApp);
    const res = await api("/api/updates/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quit_backend: !hasMacBridge })
    });
    if (updateState) {
      updateState = { ...updateState, status: "installing", message: res?.message || "Đang cài đặt và khởi động lại…" };
      renderUpdateUI();
    }
    if (hasMacBridge) {
      window.webkit.messageHandlers.monetaApp.postMessage("quitForUpdate");
    }
  } catch (err) {
    alert(err?.message || "Không thể cài đặt bản cập nhật.");
  } finally {
    updateActionBusy = false;
    renderUpdateUI();
  }
}

window.monetaCheckForUpdatesFromMenu = async function () {
  await openSettingsModal(null, "general");
  $("settingsUpdatesTitle")?.scrollIntoView({ behavior: "smooth", block: "center" });
  if (updateState?.supported) {
    await checkForUpdatesNow();
  }
};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function isProviderReady(provider) {
  if (!settingsData) return false;
  if (provider === "gemini_sub") return Boolean(settingsData.has_gemini_sub);
  if (provider === "chatgpt_sub") return Boolean(settingsData.has_chatgpt_sub);
  if (provider === "openai") return Boolean(settingsData.has_openai_key);
  if (provider === "gemini") return Boolean(settingsData.has_gemini_key);
  return false;
}

function hasAnyAiReady() {
  if (!settingsData) return false;
  return Boolean(
    settingsData.has_gemini_sub ||
      settingsData.has_chatgpt_sub ||
      settingsData.has_openai_key ||
      settingsData.has_gemini_key
  );
}

function switchView(view) {
  currentView = view;
  $("viewNew").style.display = view === "new" ? "flex" : "none";
  $("viewDetail").style.display = view === "detail" ? "flex" : "none";
  $("viewReader").style.display = view === "reader" ? "flex" : "none";
  if (view === "new") {
    currentBookId = null;
    currentBookDetail = null;
    translationPanelState = null;
    renderSidebar();
    updateMissingAiBanner();
    if (typeof renderFloatingJobBar === "function") {
      renderFloatingJobBar();
    }
  }
}

function detectKnownBookForInput() {
  if (selectedShelfAsins.size === 1) {
    const [onlyAsin] = Array.from(selectedShelfAsins);
    return getLocalBookByAsin(onlyAsin);
  }
  if (selectedShelfAsins.size > 1) return null;
  const raw = ($("autoKindleInput")?.value || "").trim().toUpperCase();
  if (!raw) return null;
  const m = raw.match(/(?:ASIN=|\/DP\/|\/GP\/PRODUCT\/|\/GP\/AW\/D\/|^)([A-Z0-9]{10})(?:[/?#\s]|$)/);
  const asin = m ? m[1] : null;
  if (!asin) return null;
  return books.find((b) => (b.asin || "").toUpperCase() === asin) || null;
}

function syncNewBookWorkflowUI() {
  const langPanel = $("newTranslateLangPanel");
  if (langPanel) {
    langPanel.style.display = translateImmediately ? "block" : "none";
  }
  if ($("autoTranslationOptions")) {
    $("autoTranslationOptions").hidden = !$("autoTranslationAdvanced").checked;
  }
  const previewCheck = $("autoTranslationPreview");
  const previewHint = $("autoTranslationPreviewHint");
  if (previewCheck) {
    const multiSelected = selectedShelfAsins.size > 1;
    previewCheck.disabled = multiSelected;
    if (multiSelected) previewCheck.checked = false;
    if (previewHint) previewHint.hidden = !multiSelected;
  }
  document.querySelectorAll(".tr-opt-btn").forEach((btn) => {
    const isYes = btn.dataset.translate === "yes";
    btn.classList.toggle("active", isYes === translateImmediately);
  });

  const known = detectKnownBookForInput();
  const knownSrc = known?.source_lang || "";
  if (knownSrc && selectedTargetLang === knownSrc) {
    const fallback = Object.keys(LANG_META).find((c) => c !== knownSrc) || "vi";
    selectedTargetLang = fallback;
  }

  document.querySelectorAll(".lang-pill").forEach((pill) => {
    const code = pill.dataset.lang;
    const sameAsSrc = Boolean(knownSrc && code === knownSrc);
    pill.disabled = sameAsSrc;
    pill.classList.toggle("active", code === selectedTargetLang && !sameAsSrc);
  });

  const hintEl = $("newLangHint");
  if (hintEl) {
    if (knownSrc && LANG_META[knownSrc]) {
      hintEl.textContent = `Sách này có ngôn ngữ gốc là ${LANG_META[knownSrc].label}, nên chỉ cần dịch sang các ngôn ngữ còn lại.`;
    } else {
      hintEl.textContent =
        "Phụ thuộc ngôn ngữ gốc của sách (nếu trùng ngôn ngữ gốc, hệ thống sẽ giữ nguyên bản gốc).";
    }
  }
  updateMissingAiBanner();
}

function updateMissingAiBanner() {
  const chosenProvider =
    currentView === "detail"
      ? $("detailProviderSelect").value
      : $("autoProviderSelect").value;
  const ready = isProviderReady(chosenProvider);
  const banner = $("missingAiBanner");
  const autoRunBtn = $("autoRunBtn");
  const selectedCount = selectedShelfAsins.size;

  if (!ready && currentView !== "reader") {
    banner.style.display = "flex";
    const amazonOk = amazonStatus?.has_profile;
    $("missingAiTitle").textContent = amazonOk
      ? "⚠️ Đã kết nối Amazon nhưng chưa kết nối AI đã chọn"
      : "⚠️ Chưa kết nối công cụ AI xử lý";
    $("missingAiDesc").textContent =
      "Bạn vẫn có thể tải trang sách về máy trước, rồi đăng nhập Gemini / ChatGPT (hoặc nhập API Key) để tạo .EPUB sau.";
    if (autoRunBtn) {
      const label = selectedCount > 0
        ? `Tải ${selectedCount} sách đã chọn`
        : "Tải trang sách về trước";
      setActionButton(autoRunBtn, label, "download");
    }
  } else {
    banner.style.display = "none";
    if (autoRunBtn) {
      const targetLabel = LANG_META[selectedTargetLang]?.label || selectedTargetLang;
      const label = selectedCount > 0
        ? (translateImmediately
          ? `Xuất & Dịch ${selectedCount} sách đã chọn (${targetLabel})`
          : `Xuất ${selectedCount} sách đã chọn (.EPUB)`)
        : (translateImmediately
          ? `Lấy Bản gốc + Dịch ${targetLabel}`
          : "Lấy Bản gốc (.EPUB)");
      setActionButton(autoRunBtn, label, "sparkles");
    }
  }
}

function syncSpeedProfileUI() {
  document.querySelectorAll(".speed-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.speed === selectedSpeedProfile);
  });
  const hint = $("speedProfileHint");
  if (hint) {
    hint.textContent = SPEED_HINTS[selectedSpeedProfile] || SPEED_HINTS.safe;
  }
  const badge = $("todayQuotaBadge");
  if (badge) {
    const today = amazonStatus?.today_captured_books;
    const count = Number(today?.count || 0);
    if (count > 0) {
      badge.style.display = "inline-block";
      badge.classList.toggle("warn", count >= 3);
      badge.textContent =
        count >= 3
          ? `⚠️ Hôm nay đã tải ${count} cuốn (khuyến nghị ≤ 3 cuốn/ngày)`
          : `Hôm nay đã tải: ${count} cuốn`;
    } else {
      badge.style.display = "none";
    }
  }
}

function extractAsinFromInput(rawInput) {
  const raw = String(rawInput || "").trim().toUpperCase();
  if (!raw) return "";
  const m = raw.match(/(?:ASIN=|\/DP\/|\/GP\/PRODUCT\/|\/GP\/AW\/D\/|^)([A-Z0-9]{10})(?:[/?#\s]|$)/);
  return m ? m[1] : "";
}

function confirmDailySafetyIfNeeded(rawInput) {
  const today = amazonStatus?.today_captured_books;
  const count = Number(today?.count || 0);
  if (count < 3) return true;
  const asin = extractAsinFromInput(rawInput);
  const seen = Array.isArray(today?.asins) ? today.asins : [];
  if (asin && seen.includes(asin)) return true;
  return confirm(
    `💡 Nhắc nhẹ bảo vệ tài khoản Amazon:\n` +
      `Hôm nay bạn đã tải ${count} cuốn sách khác nhau (mức an toàn khuyến nghị là 1–3 cuốn/ngày).\n\n` +
      `Nếu tiếp tục, bạn nên giữ chế độ "🛡️ An toàn". Bạn có muốn tiếp tục tải cuốn này không?`
  );
}

const FALLBACK_BUILTIN_STYLES = [
  {
    id: "natural",
    name: "Tự nhiên",
    description: "Cân bằng, rõ nghĩa, phù hợp hầu hết sách phi hư cấu và tổng hợp.",
    style_prompt: "Dùng câu văn tự nhiên, rõ nghĩa và trung thành với sắc thái của nguyên tác.",
    examples: "",
    is_builtin: true
  },
  {
    id: "novel",
    name: "Tiểu thuyết",
    description: "Giữ giọng kể, nhịp văn, hội thoại và xưng hô nhất quán.",
    style_prompt: "Giữ giọng kể, nhịp văn, hội thoại và cá tính nhân vật. Chọn cách xưng hô theo quan hệ nhân vật và giữ nhất quán xuyên suốt.",
    examples: "",
    is_builtin: true
  },
  {
    id: "technical",
    name: "Khoa học / kỹ thuật",
    description: "Chính xác thuật ngữ, số liệu, công thức, đơn vị và cấu trúc bảng.",
    style_prompt: "Ưu tiên độ chính xác. Giữ nguyên ý nghĩa thuật ngữ, số liệu, đơn vị, công thức, chú thích và cấu trúc bảng.",
    examples: "",
    is_builtin: true
  },
  {
    id: "guide",
    name: "Giáo trình / hướng dẫn",
    description: "Câu văn mạch lạc, dễ làm theo, giữ đúng thứ tự thao tác và lưu ý.",
    style_prompt: "Ưu tiên câu rõ, dễ làm theo. Giữ nguyên thứ tự thao tác, ví dụ, cảnh báo và quan hệ giữa các bước.",
    examples: "",
    is_builtin: true
  }
];

function getAllStyles() {
  return Array.isArray(settingsData?.translation_styles) && settingsData.translation_styles.length
    ? settingsData.translation_styles
    : FALLBACK_BUILTIN_STYLES;
}

function getDefaultTranslationStyle() {
  return settingsData?.default_translation_style || "auto";
}

function getStyleDisplayName(styleId, fallbackName = "") {
  if (!styleId) return fallbackName || "";
  if (styleId === "auto") return "Tự động theo nội dung sách";
  const matched = getAllStyles().find((style) => style.id === styleId);
  return matched?.name || fallbackName || LANG_META[styleId]?.label || styleId;
}

function populateStyleSelect(selectEl, selectedValue, includeAuto = true) {
  if (!selectEl) return;
  const styles = getAllStyles();
  const builtins = styles.filter((style) => style.is_builtin);
  const customs = styles.filter((style) => !style.is_builtin);
  const nodes = [];
  if (includeAuto) {
    nodes.push(new Option("Tự động theo nội dung sách", "auto"));
  }
  const addGroup = (label, items) => {
    if (!items.length) return;
    const group = document.createElement("optgroup");
    group.label = label;
    for (const style of items) {
      group.append(new Option(style.name, style.id));
    }
    nodes.push(group);
  };
  addGroup("Mặc định", builtins);
  addGroup("Tùy chỉnh", customs);
  selectEl.replaceChildren(...nodes);
  const desired = selectedValue || (includeAuto ? "auto" : "natural");
  const validValues = new Set([
    ...(includeAuto ? ["auto"] : []),
    ...styles.map((style) => style.id)
  ]);
  selectEl.value = validValues.has(desired) ? desired : (includeAuto ? "auto" : "natural");
}

function renderStyleSelectOptionsHtml(selectedValue, includeAuto = true) {
  const styles = getAllStyles();
  const builtins = styles.filter((style) => style.is_builtin);
  const customs = styles.filter((style) => !style.is_builtin);
  const validValues = new Set([
    ...(includeAuto ? ["auto"] : []),
    ...styles.map((style) => style.id)
  ]);
  const chosen = validValues.has(selectedValue) ? selectedValue : (includeAuto ? "auto" : "natural");
  const parts = [];
  if (includeAuto) {
    parts.push(`<option value="auto" ${chosen === "auto" ? "selected" : ""}>Tự động theo nội dung sách</option>`);
  }
  const renderGroup = (label, items) => {
    if (!items.length) return "";
    return `<optgroup label="${escapeHtml(label)}">` + items.map((style) =>
      `<option value="${escapeHtml(style.id)}" ${chosen === style.id ? "selected" : ""}>${escapeHtml(style.name)}</option>`
    ).join("") + "</optgroup>";
  };
  parts.push(renderGroup("Mặc định", builtins));
  parts.push(renderGroup("Tùy chỉnh", customs));
  return parts.join("");
}

async function loadSettings() {
  settingsData = await api("/api/settings");
  const defProv = settingsData.provider || "gemini_sub";
  if ($("autoProviderSelect")) $("autoProviderSelect").value = defProv;
  if ($("detailProviderSelect")) {
    $("detailProviderSelect").value = settingsData.translation_provider || defProv;
  }
  if ($("autoTranslationStyle")) {
    const prevValue = $("autoTranslationStyle").dataset.userSelected || getDefaultTranslationStyle();
    populateStyleSelect($("autoTranslationStyle"), prevValue, true);
  }
  selectedSpeedProfile = settingsData.capture_speed || "safe";
  syncSpeedProfileUI();

  const anyAi = hasAnyAiReady();
  $("aiDot").className = `dot ${anyAi ? "ok" : "warn"}`;
  if (settingsData.has_gemini_sub) {
    $("aiLabel").textContent = "Gemini Sub: Sẵn sàng";
  } else if (settingsData.has_chatgpt_sub) {
    $("aiLabel").textContent = "ChatGPT Sub: Sẵn sàng";
  } else if (settingsData.has_openai_key || settingsData.has_gemini_key) {
    $("aiLabel").textContent = "API Key: Sẵn sàng";
  } else {
    $("aiLabel").textContent = "AI: Chưa kết nối";
  }

  updateMissingAiBanner();
}

function isAmazonLoginBusy() {
  return amazonLoginPending || amazonStatus?.auth_job?.status === "running";
}

function isAmazonSessionError(message) {
  return /Phiên đăng nhập Amazon (?:chưa có|đã hết hạn)/i.test(String(message || ""));
}

function isLatestLibraryAuthError(status = amazonStatus) {
  const libJob = status?.library_job;
  if (libJob?.status !== "failed") return false;
  if (!isAmazonSessionError(libJob.error || libJob.message)) return false;
  const authJob = status?.auth_job;
  if (authJob?.status === "completed") {
    const authTs = Date.parse(authJob.updated_at || authJob.created_at || "") || 0;
    const libTs = Date.parse(libJob.updated_at || libJob.created_at || "") || 0;
    if (authTs > libTs) return false;
  }
  return true;
}

function isAmazonLoginRequired(status = amazonStatus) {
  const hasProfile = Boolean(status?.has_profile);
  const failed = status?.auth_job?.status === "failed";
  return (
    !hasProfile ||
    failed ||
    isLatestLibraryAuthError(status) ||
    amazonLoginRequired ||
    Boolean(amazonLoginError)
  );
}

function syncAmazonCaptureButtons() {
  const busy = isAmazonLoginBusy();
  const browserBusy = Boolean(amazonStatus?.browser_session?.active);
  $("autoRunBtn").disabled = busy;
  $("resumeCaptureBtn").disabled = browserBusy || (busy && Boolean(currentBookDetail?.asin));
  const buildButton = document.querySelector(".ed-capture-original-btn");
  if (buildButton) {
    buildButton.disabled = busy || currentBookDetail?.latest_job?.status === "running";
  }
}

function renderAmazonLoginState() {
  const job = amazonStatus?.auth_job;
  const running = job?.status === "running";
  const failed = job?.status === "failed";
  const busy = isAmazonLoginBusy();
  const stopping = running && (amazonStopPending || job.stop_requested);
  const hasProfile = Boolean(amazonStatus?.has_profile);
  const loginRequired = isAmazonLoginRequired();
  const alreadyLoggedIn = hasProfile && !loginRequired;
  const profileLabel = !hasProfile
    ? "Chưa đăng nhập"
    : loginRequired
    ? "Cần đăng nhập lại"
    : "Có hồ sơ Chrome đã lưu";
  const busyLabel = stopping ? "Đang dừng đăng nhập" : "Đang chờ đăng nhập";
  const statusMessage = busy
    ? stopping
      ? "Đang dừng đăng nhập Amazon và đóng Chrome…"
      : "Đang chờ đăng nhập Amazon. Hãy hoàn tất trên cửa sổ Chrome."
    : job?.message || "";
  const message = [statusMessage, amazonLoginError].filter(Boolean).join(" ");

  $("amazonDot").className = `dot ${hasProfile && !loginRequired ? "ok" : "warn"}`;
  $("amazonLabel").textContent = `Amazon: ${busy ? busyLabel : profileLabel}`;
  $("amazonLoginBanner").hidden = !(busy || failed || amazonLoginError);
  for (const [id, value] of [
    ["amazonLoginMessage", message],
    ["setAmazonStatus", message || `Amazon: ${profileLabel}`]
  ]) {
    if ($(id).textContent !== value) $(id).textContent = value;
  }
  for (const id of ["stopAmazonLoginBtn", "setStopAmazonLoginBtn"]) {
    $(id).hidden = !running;
    $(id).disabled = stopping;
  }
  $("retryAmazonLoginBtn").hidden = busy || !failed || !job.request?.domain;
  $("amazonLoginBtn").hidden = busy || !loginRequired;
  for (const id of ["amazonLoginBtn", "shelfEmptyLoginBtn"]) {
    if ($(id)) $(id).disabled = busy || amazonLibraryPending;
  }
  for (const id of ["setLoginAmazonJpBtn", "setLoginAmazonComBtn"]) {
    const button = $(id);
    if (!button) continue;
    button.disabled = busy || amazonLibraryPending || alreadyLoggedIn;
    const defaultLabel = id === "setLoginAmazonComBtn" ? "Đăng nhập Amazon.com" : "Đăng nhập Amazon JP";
    const label = alreadyLoggedIn ? "Đã đăng nhập Amazon" : defaultLabel;
    if (button.dataset) {
      button.dataset.tooltip = label;
      button.setAttribute?.("aria-label", label);
      button.removeAttribute?.("title");
    } else {
      button.title = alreadyLoggedIn ? "Đã đăng nhập Amazon" : "";
    }
  }
  $("amazonLibraryBtn").disabled = busy || amazonLibraryPending;
  if ($("shelfEmptySyncBtn")) $("shelfEmptySyncBtn").disabled = busy || amazonLibraryPending;
  syncAmazonCaptureButtons();
}

async function loadAmazonStatus() {
  const revision = ++amazonStatusRevision;
  try {
    const status = await api("/api/amazon/status");
    if (revision !== amazonStatusRevision) return;
    const libraryChanged = JSON.stringify(amazonStatus?.library) !== JSON.stringify(status.library);
    const batchChanged = JSON.stringify(batchQueueState) !== JSON.stringify(status.batch_queue || null);
    const prevLoginRequired = isAmazonLoginRequired(amazonStatus);
    amazonStatus = status;
    batchQueueState = status.batch_queue || null;
    if (status.auth_job?.status === "failed" || isLatestLibraryAuthError(status)) {
      amazonLoginRequired = true;
    }
    if (
      status.auth_job?.status === "completed" &&
      status.auth_job.job_id === amazonLoginAttemptId
    ) {
      amazonLoginRequired = false;
      amazonLoginAttemptId = "";
    }
    const loginStateChanged = prevLoginRequired !== isAmazonLoginRequired(status);
    const nextSig = (batchQueueState?.items || [])
      .map((it) => `${it.item_id}:${it.status}:${it.output_epub || ""}`)
      .join("|");
    if (nextSig !== lastBatchSignature) {
      const hadPrev = lastBatchSignature !== "";
      lastBatchSignature = nextSig;
      if (hadPrev) {
        loadBooks(true).catch(() => {});
      }
    }
    renderAmazonLoginState();
    if (libraryChanged || batchChanged || loginStateChanged) {
      renderBatchQueue();
      renderAmazonShelf();
    }
    const latestAmazonJob = [status.auth_job, status.library_job]
      .filter(Boolean)
      .sort((a, b) => Date.parse(b.updated_at || b.created_at) - Date.parse(a.updated_at || a.created_at))[0];
    if (latestAmazonJob) {
      $("autoLoginHint").textContent =
        latestAmazonJob.error || latestAmazonJob.message || "";
    }
    renderBrowserSessionBanner();
    syncSpeedProfileUI();
    updateMissingAiBanner();
    renderFloatingJobBar();
  } catch (_) {}
}

function renderBrowserSessionBanner() {
  const banner = $("browserSessionBanner");
  if (!banner) return;
  const session = amazonStatus?.browser_session;
  const active = Boolean(session?.active);
  banner.style.display = active ? "flex" : "none";
  if (!active) return;

  const owner = session.owner || {};
  const label = owner.label || "Một tác vụ Kindle";
  const reference = owner.asin
    ? `ASIN ${owner.asin}`
    : owner.book_id && !owner.book_id.startsWith("__")
    ? owner.book_id
    : "";
  const started = session.started_at
    ? new Date(session.started_at).toLocaleTimeString()
    : "";
  const details = [reference, started ? `bắt đầu lúc ${started}` : ""]
    .filter(Boolean)
    .join(" · ");
  const isStopping = Boolean(session.stop_requested);
  $("browserSessionTitle").textContent = isStopping
    ? `Đang dừng: ${label}`
    : `${label} đang dùng trình duyệt Kindle`;
  $("browserSessionDetails").textContent = isStopping
    ? `${details ? `${details}. ` : ""}Đang chờ đóng phiên trình duyệt an toàn.`
    : `${details ? `${details}. ` : ""}Các tác vụ Kindle khác đang chờ phiên này hoàn tất.`;
  const stopBtn = $("stopBrowserSessionBtn");
  stopBtn.disabled = isStopping;
  setActionButton(
    stopBtn,
    isStopping ? "Đang dừng…" : "Dừng phiên Kindle",
    "stop",
    { spinning: isStopping }
  );
}

function sleepMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForJobUpdates(job, onUpdate = () => {}) {
  let current = job;
  while (current?.status === "running") {
    onUpdate(current);
    await sleepMs(800);
    current = await api(`/api/jobs/${encodeURIComponent(current.job_id)}`);
  }
  onUpdate(current);
  return current;
}

function getLocalBookByAsin(asin) {
  const norm = String(asin || "").trim().toUpperCase();
  if (!norm) return null;
  return books.find((b) => String(b.asin || "").trim().toUpperCase() === norm) || null;
}

function getShelfBookByAsin(asin) {
  const norm = String(asin || "").trim().toUpperCase();
  if (!norm) return null;
  const libBooks = amazonStatus?.library?.books || [];
  return libBooks.find((b) => String(b.asin || "").trim().toUpperCase() === norm) || null;
}

function normalizeLangCode(lang) {
  const raw = String(lang || "").trim().toLowerCase();
  if (!raw) return "";
  return raw.split(/[-_]/)[0];
}

function inferBookSourceLang(book) {
  if (!book) return "";
  const explicit = normalizeLangCode(book.source_lang || book.language || book.lang);
  if (explicit && LANG_META[explicit]) return explicit;
  const title = String(book.title || "");
  const author = String(book.author || "");
  const combined = `${title} ${author}`;
  if (
    JAPANESE_SCRIPT_RE.test(combined) ||
    /\(\s*(?:japanese\s+edition|日本語)\s*\)/i.test(title)
  ) {
    return "ja";
  }
  if (VIETNAMESE_DIACRITICS_RE.test(combined)) {
    return "vi";
  }
  if (/\(\s*english\s+edition\s*\)/i.test(title) || /[A-Za-z]/.test(title)) {
    return "en";
  }
  return "";
}

function getRunningLanguageTarget(localBook, queueItem = null) {
  const job = localBook?.latest_job;
  if (job?.status === "running") {
    const jobType = String(job.job_type || "");
    const phase = String(job.phase || "");
    const targetLang = normalizeLangCode(job.request?.target_lang);
    const isTranslationPhase =
      phase === "translating" ||
      ["translation", "translation_preview", "translation_title", "translation_audit"].includes(
        jobType
      ) ||
      (phase === "building" && /bản dịch/i.test(job.message || ""));
    if (isTranslationPhase && targetLang) {
      return { runningLang: targetLang, runningOriginal: false };
    }
    return { runningLang: "", runningOriginal: true };
  }
  if (queueItem && ["capturing", "captured", "processing"].includes(queueItem.status)) {
    const queueTarget = normalizeLangCode(
      queueItem.target_lang || batchQueueState?.target_lang
    );
    if (
      queueItem.status === "processing" &&
      queueTarget &&
      localBook?.editions?.original?.ready
    ) {
      return { runningLang: queueTarget, runningOriginal: false };
    }
    return { runningLang: "", runningOriginal: true };
  }
  return { runningLang: "", runningOriginal: false };
}

function renderBookLanguageChipsHtml(localBook, { libBook = null, queueItem = null } = {}) {
  const editions = localBook?.editions || {};
  const verifiedSourceLang = normalizeLangCode(localBook?.source_lang);
  const shelfFallback = libBook || (localBook?.asin ? getShelfBookByAsin(localBook.asin) : null);
  const inferredSourceLang = !verifiedSourceLang
    ? inferBookSourceLang(shelfFallback || localBook)
    : "";
  const sourceLang = verifiedSourceLang || inferredSourceLang;
  const { runningLang, runningOriginal } = getRunningLanguageTarget(localBook, queueItem);

  const hasOriginalReady = Boolean(
    localBook &&
      (editions.original?.ready ||
        localBook.is_merged ||
        localBook.capture_state === "complete")
  );
  const isUnsafeLocalCapture = Boolean(
    localBook &&
      !hasOriginalReady &&
      (localBook.page_count > 0 ||
        ["partial", "incomplete", "unverified"].includes(localBook.capture_state))
  );

  const extraCodes = Object.keys(editions)
    .filter((code) => code !== "original" && !DISPLAY_LANG_CODES.includes(code))
    .filter((code) => editions[code]?.ready || editions[code]?.partial);
  const codes = [...DISPLAY_LANG_CODES, ...extraCodes];
  if (sourceLang && !codes.includes(sourceLang)) {
    codes.unshift(sourceLang);
  }
  if (runningLang && !codes.includes(runningLang)) {
    codes.push(runningLang);
  }

  const chipsHtml = codes
    .map((code) => {
      const shortCode = code.toUpperCase();
      const langLabel = LANG_META[code]?.label || shortCode;
      const edition = editions[code];
      const isTranslated = Boolean(edition?.ready);
      const partialInfo = edition?.partial;
      const isSource = Boolean(sourceLang && sourceLang === code);

      let stateClass = "is-empty";
      let tooltip = `${langLabel}: Chưa có`;

      if (runningLang === code || (runningOriginal && isSource)) {
        stateClass = "is-running";
        tooltip =
          runningLang === code
            ? `${langLabel}: Đang dịch...`
            : `${langLabel}: Đang xử lý bản gốc...`;
      } else if (isTranslated) {
        stateClass = "is-translated";
        tooltip = `${langLabel}: Bản dịch đã xong`;
      } else if (isSource && verifiedSourceLang && hasOriginalReady) {
        stateClass = "is-original";
        tooltip = `${langLabel}: Bản gốc đã xong`;
      } else if (partialInfo) {
        stateClass = "is-partial";
        const totalTxt = partialInfo.total > 0 ? `/${partialInfo.total}` : "";
        tooltip = `${langLabel}: Đang dịch dở (${partialInfo.done}${totalTxt} cụm)`;
      } else if (isSource && isUnsafeLocalCapture) {
        stateClass = "is-partial";
        tooltip = `${langLabel}: Bản gốc chưa hoàn tất`;
      } else if (isSource && localBook && hasOriginalReady) {
        stateClass = "is-original";
        tooltip = `${langLabel}: Bản gốc đã xong`;
      } else if (isSource) {
        stateClass = "is-inferred";
        tooltip = `${langLabel}: Ngôn ngữ gốc dự kiến (chưa tải)`;
      }

      return `<span class="lang-chip ${stateClass}" title="${escapeHtml(tooltip)}">${escapeHtml(shortCode)}</span>`;
    })
    .join("");

  return `<span class="lang-chips" aria-label="Trạng thái ngôn ngữ">${chipsHtml}</span>`;
}

function getActiveBatchItemByAsin(asin) {
  const norm = String(asin || "").trim().toUpperCase();
  const items = batchQueueState?.items || [];
  return (
    items.find(
      (it) =>
        String(it.asin || "").trim().toUpperCase() === norm &&
        !["completed", "failed", "cancelled"].includes(it.status)
    ) || null
  );
}

function getShelfBookStatus(libBook) {
  const localBook = getLocalBookByAsin(libBook.asin);
  const queueItem = getActiveBatchItemByAsin(libBook.asin);
  const badges = [];
  let isDownloaded = false;

  if (queueItem) {
    const qLabels = {
      queued: ["Trong hàng đợi", "running"],
      cooldown: ["Đang nghỉ nhịp", "running"],
      capturing: ["Đang lấy trang", "running"],
      captured: ["Chờ OCR & dịch", "running"],
      processing: ["Đang OCR & dịch", "running"],
      paused_quota: ["Chờ ngày mới", "stopped"],
      paused_auth: ["Cần đăng nhập", "failed"],
      paused_user: ["Đã tạm dừng", "stopped"],
      paused_restart: ["Chờ chạy tiếp", "stopped"]
    };
    const [text, cls] = qLabels[queueItem.status] || ["Trong hàng đợi", "running"];
    badges.push({ text, cls });
  }

  if (localBook) {
    const editions = localBook.editions || {};
    const translatedLangs = Object.keys(editions).filter(
      (lang) => lang !== "original" && editions[lang]?.ready
    );
    const hasOriginal = Boolean(editions.original?.ready);
    if (translatedLangs.length || hasOriginal || localBook.capture_state === "complete") {
      isDownloaded = true;
      if (localBook.page_count > 0) {
        badges.push({ text: `${localBook.page_count} tr.`, cls: "completed" });
      }
    } else if (localBook.page_count > 0) {
      badges.push({ text: `Đang tải dở (${localBook.page_count} tr.)`, cls: "stopped" });
    } else if (!queueItem) {
      badges.push({ text: "Chưa tải", cls: "muted" });
    }
  } else if (!queueItem) {
    badges.push({ text: "Chưa tải", cls: "muted" });
  }

  return { localBook, queueItem, isDownloaded, badges };
}

function isShelfBookSample(libBook) {
  if (!libBook) return false;
  if (libBook.is_sample) return true;
  const meta = `${libBook.resource_type || ""} ${libBook.origin_type || ""}`;
  return /sample/i.test(meta);
}

function isShelfBookPersonalDoc(libBook) {
  if (!libBook) return false;
  if (libBook.is_personal_doc) return true;
  const meta = `${libBook.resource_type || ""} ${libBook.origin_type || ""}`;
  return /personal|pdoc/i.test(meta);
}

function getFilteredShelfBooks() {
  const libBooks = amazonStatus?.library?.books || [];
  const q = shelfSearchQuery.trim().toLowerCase();
  return libBooks.filter((b) => {
    if (!shelfShowExtras && (isShelfBookSample(b) || isShelfBookPersonalDoc(b))) return false;
    const status = getShelfBookStatus(b);
    if (shelfStatusFilter === "downloaded" && !status.isDownloaded) return false;
    if (shelfStatusFilter === "not_downloaded" && status.isDownloaded) return false;
    if (q) {
      const hay = `${b.title || ""} ${b.author || ""} ${b.asin || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function syncShelfSelectionControls(visibleCount = null) {
  if ($("shelfSelectionBadge")) {
    $("shelfSelectionBadge").textContent = `Đã chọn ${selectedShelfAsins.size} cuốn`;
  }
  if ($("shelfClearSelectionBtn")) {
    $("shelfClearSelectionBtn").disabled = selectedShelfAsins.size === 0;
  }
  if (visibleCount !== null && $("shelfSelectVisibleBtn")) {
    $("shelfSelectVisibleBtn").disabled = visibleCount === 0;
  }
}

function syncShelfSelectionUI() {
  syncShelfSelectionControls();
  const listEl = $("amazonShelfList");
  if (!listEl) return;
  listEl.querySelectorAll(".shelf-book-card").forEach((card) => {
    const asin = String(card.dataset.asin || "").toUpperCase();
    const isSelected = selectedShelfAsins.has(asin);
    card.classList.toggle("selected", isSelected);
    const cb = card.querySelector(".shelf-book-check");
    if (cb && cb.checked !== isSelected) {
      cb.checked = isSelected;
    }
  });
}

function renderAmazonShelf() {
  const listEl = $("amazonShelfList");
  const toolbarEl = $("shelfToolbar");
  const emptyEl = $("shelfEmptyState");
  const metaEl = $("shelfSyncedMeta");
  if (!listEl || !toolbarEl || !emptyEl) return;

  const libBooks = amazonStatus?.library?.books || [];
  const hasProfile = Boolean(amazonStatus?.has_profile);
  const syncedAt = amazonStatus?.library?.synced_at;
  if (metaEl) {
    if (libBooks.length > 0) {
      const timeLabel = syncedAt
        ? ` · đồng bộ ${SOURCE_VERSION_DATE_FORMATTER.format(new Date(syncedAt))}`
        : "";
      metaEl.textContent = `${libBooks.length} cuốn${timeLabel}`;
    } else {
      metaEl.textContent = "";
    }
  }

  if (!libBooks.length) {
    const loginRequired = isAmazonLoginRequired();
    toolbarEl.hidden = true;
    listEl.hidden = true;
    emptyEl.hidden = false;
    $("shelfEmptyLoginBtn").hidden = !loginRequired;
    $("shelfEmptySyncBtn").hidden = !hasProfile || loginRequired;
    $("shelfEmptyText").textContent = !hasProfile
      ? "Đăng nhập tài khoản Amazon Nhật để Moneta tự động tải danh sách sách về cho bạn tick chọn."
      : loginRequired
      ? "Phiên đăng nhập Amazon đã hết hạn. Hãy bấm nút chìa khóa để đăng nhập lại và tải tủ sách."
      : "Chưa có dữ liệu tủ sách. Bấm 'Quét tủ sách ngay' để lấy danh sách sách Kindle của bạn.";
    return;
  }

  emptyEl.hidden = true;
  toolbarEl.hidden = false;
  listEl.hidden = false;

  const extrasCount = libBooks.filter(
    (b) => isShelfBookSample(b) || isShelfBookPersonalDoc(b)
  ).length;
  if ($("shelfHiddenExtrasCount")) {
    $("shelfHiddenExtrasCount").textContent =
      extrasCount > 0 && !shelfShowExtras ? `(đang ẩn ${extrasCount})` : "";
  }

  document.querySelectorAll(".shelf-filter-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.filter === shelfStatusFilter);
  });

  const filtered = getFilteredShelfBooks();
  syncShelfSelectionControls(filtered.length);

  if (!filtered.length) {
    listEl.innerHTML = `<div class="shelf-no-match muted-text">Không có cuốn sách nào khớp với bộ lọc hiện tại.</div>`;
    return;
  }

  const prevScrollTop = listEl.scrollTop;
  listEl.innerHTML = filtered
    .map((b) => {
      const asin = String(b.asin || "").toUpperCase();
      const checked = selectedShelfAsins.has(asin);
      const { localBook, queueItem, badges } = getShelfBookStatus(b);
      const safeTitle = escapeHtml(b.title || asin);
      const safeAuthor = escapeHtml(b.author || "Chưa rõ tác giả");
      const coverUrl = b.cover_url && /^https:\/\//i.test(b.cover_url) ? escapeHtml(b.cover_url) : "";
      const initial = escapeHtml((b.title || asin).trim().slice(0, 1).toUpperCase() || "K");
      const isSample = isShelfBookSample(b);
      const isPersonalDoc = isShelfBookPersonalDoc(b);
      const extraTag = isSample
        ? `<span class="shelf-tag sample">Đọc thử</span>`
        : isPersonalDoc
        ? `<span class="shelf-tag">Tài liệu</span>`
        : "";
      const langChipsHtml = renderBookLanguageChipsHtml(localBook, {
        libBook: b,
        queueItem
      });
      const badgesHtml = badges
        .map((bg) => `<span class="status-pill ${bg.cls}">${escapeHtml(bg.text)}</span>`)
        .join("");

      return `
        <div class="shelf-book-card ${checked ? "selected" : ""}" data-asin="${escapeHtml(asin)}">
          <input type="checkbox" class="shelf-book-check" data-asin="${escapeHtml(asin)}" ${checked ? "checked" : ""} aria-label="Chọn ${safeTitle}" />
          <div class="shelf-book-cover">
            ${
              coverUrl
                ? `<img src="${coverUrl}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
                : `<span class="shelf-cover-fallback">${initial}</span>`
            }
          </div>
          <div class="shelf-book-body">
            <div class="shelf-book-title">${safeTitle}</div>
            <div class="shelf-book-meta muted-text">${safeAuthor} · ${escapeHtml(asin)}</div>
            <div class="shelf-book-badges">
              ${langChipsHtml}
              ${badgesHtml}
              ${extraTag}
            </div>
          </div>
          ${
            localBook
              ? `<button type="button" class="btn btn-secondary btn-sm shelf-open-local-btn" data-icon-btn data-book-id="${escapeHtml(localBook.book_id)}" aria-label="Mở chi tiết sách này" data-tooltip="Mở chi tiết sách này">${APP_ICONS.openBook}</button>`
              : ""
          }
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".shelf-book-cover img").forEach((img) => {
    img.addEventListener(
      "error",
      () => {
        const parent = img.parentElement;
        if (parent) {
          parent.innerHTML = `<span class="shelf-cover-fallback">📚</span>`;
        }
      },
      { once: true }
    );
  });
  listEl.scrollTop = prevScrollTop;
}

function renderBatchQueue() {
  const card = $("batchQueueCard");
  if (!card) return;
  const items = batchQueueState?.items || [];
  if (!items.length) {
    card.hidden = true;
    return;
  }
  card.hidden = false;

  const status = batchQueueState.status || "idle";
  const counts = batchQueueState.counts || {};
  const completedCount = Number(counts.completed || 0);
  const failedCount = Number(counts.failed || 0);
  const todayCount = Number(batchQueueState.today_captured_books?.count || 0);
  const safeLimit = Number(batchQueueState.safe_daily_limit || 3);

  const idlePill =
    completedCount === 0 && failedCount > 0
      ? ["Thất bại", "failed"]
      : completedCount > 0 && failedCount > 0
      ? ["Xong một phần", "stopped"]
      : completedCount > 0
      ? ["Hoàn tất", "completed"]
      : ["Đang chờ", "muted"];

  const pillMap = {
    running: ["Đang chạy", "running"],
    paused_quota: ["Chờ hạn mức ngày mới", "stopped"],
    paused_auth: ["Cần đăng nhập Amazon", "failed"],
    paused_restart: ["Chờ tiếp tục", "stopped"],
    paused_user: ["Đã tạm dừng", "stopped"],
    idle: idlePill
  };
  const [pillText, pillCls] = pillMap[status] || ["Đang chờ", "muted"];
  $("batchQueueStatusPill").textContent = pillText;
  $("batchQueueStatusPill").className = `status-pill ${pillCls}`;

  $("batchQueueSummary").textContent =
    `${completedCount}/${counts.total || items.length} hoàn tất` +
    (failedCount ? ` · ${failedCount} lỗi` : "") +
    ` · Đã tải hôm nay: ${todayCount}/${safeLimit} cuốn`;

  const noticeEl = $("batchQueueNotice");
  let noticeMsg = "";
  if (batchQueueState.quota_ready_to_resume) {
    noticeMsg = `Hôm nay bạn đã có lại suất tải an toàn (${todayCount}/${safeLimit}). Bấm "▶ Tiếp tục hàng đợi" để chạy tiếp ${counts.paused || 0} cuốn đang chờ!`;
  } else if (batchQueueState.pause_reason && status !== "idle") {
    noticeMsg = batchQueueState.pause_reason;
  }
  noticeEl.hidden = !noticeMsg;
  noticeEl.textContent = noticeMsg;

  $("batchQueueResumeBtn").hidden =
    !batchQueueState.has_resumable_items || status === "paused_auth" || status === "running";
  $("batchQueueLoginBtn").hidden = status !== "paused_auth";
  $("batchQueueStopBtn").hidden = status !== "running";
  const clearBtn = $("batchQueueClearBtn");
  clearBtn.hidden = completedCount + failedCount === 0;
  const clearLabel =
    completedCount === 0 && failedCount > 0
      ? "Xóa mục lỗi"
      : completedCount > 0 && failedCount > 0
      ? "Xóa mục đã xong / lỗi"
      : "Xóa mục đã xong";
  clearBtn.setAttribute?.("aria-label", clearLabel);
  if (clearBtn.dataset) clearBtn.dataset.tooltip = clearLabel;
  clearBtn.removeAttribute?.("title");

  const itemStatusMap = {
    queued: ["Đang chờ", "muted"],
    cooldown: ["Nghỉ nhịp", "running"],
    capturing: ["Đang lấy trang", "running"],
    captured: ["Chờ xử lý", "running"],
    processing: ["Đang OCR & dịch", "running"],
    completed: ["Hoàn tất", "completed"],
    failed: ["Lỗi", "failed"],
    paused_quota: ["Chờ ngày mới", "stopped"],
    paused_auth: ["Cần đăng nhập", "failed"],
    paused_user: ["Tạm dừng", "stopped"],
    paused_restart: ["Chờ tiếp tục", "stopped"],
    cancelled: ["Đã hủy", "muted"]
  };

  const openBookIcon = typeof APP_ICONS !== "undefined" ? APP_ICONS.openBook : "↗";
  const removeItemIcon = typeof APP_ICONS !== "undefined" ? APP_ICONS.close : "✕";

  $("batchQueueList").innerHTML = items
    .map((it) => {
      const [stText, stCls] = itemStatusMap[it.status] || [it.status, "muted"];
      const canRemove = !["capturing", "processing", "cooldown"].includes(it.status);
      const localBook = getLocalBookByAsin(it.asin);
      return `
        <div class="batch-queue-item" data-item-id="${escapeHtml(it.item_id)}">
          <div class="batch-item-main">
            <div class="batch-item-title-row">
              <strong>${escapeHtml(it.title || it.asin)}</strong>
              <span class="status-pill ${stCls}">${escapeHtml(stText)}</span>
            </div>
            <div class="batch-item-msg muted-text">${escapeHtml(it.error || it.message || "")}</div>
          </div>
          <div class="batch-item-actions">
            ${
              localBook
                ? `<button type="button" class="btn btn-secondary btn-sm batch-item-open-btn" data-icon-btn data-book-id="${escapeHtml(localBook.book_id)}" aria-label="Mở sách" data-tooltip="Mở sách">${openBookIcon}</button>`
                : ""
            }
            ${
              canRemove
                ? `<button type="button" class="btn btn-secondary btn-sm batch-item-remove-btn" data-icon-btn data-item-id="${escapeHtml(it.item_id)}" aria-label="Bỏ khỏi hàng đợi" data-tooltip="Bỏ khỏi hàng đợi">${removeItemIcon}</button>`
                : ""
            }
          </div>
        </div>
      `;
    })
    .join("");
}

async function loadBooks(keepView = true) {
  const res = await api("/api/books");
  books = res.books || [];
  renderSidebar();
  renderAmazonShelf();
  renderBatchQueue();
  renderFloatingJobBar();
  if (currentBookId) {
    const stillExists = books.some((b) => b.book_id === currentBookId);
    if (stillExists) {
      await refreshCurrentBook();
    } else {
      switchView("new");
    }
  } else if (!keepView && books.length > 0) {
    await selectBook(books[0].book_id);
  }
}

function renderSidebar() {
  const listEl = $("bookList");
  const isNew = currentView === "new";
  $("navNewBookBtn").className = isNew
    ? "btn btn-primary btn-block"
    : "btn btn-secondary btn-block";

  if (!books.length) {
    listEl.innerHTML = `<div style="color:#64748b;font-size:12px;padding:6px;">Chưa có sách nào.</div>`;
    return;
  }

  listEl.innerHTML = books
    .map((b) => {
      const running = b.latest_job?.status === "running";
      const warnTitle =
        b.capture_state === "incomplete"
          ? "Thiếu chương"
          : b.capture_state === "unverified"
          ? "Chưa xác minh phần đầu"
          : b.capture_state === "partial"
          ? "Chưa lấy hết trang"
          : "";
      const warnIcon =
        !running && warnTitle
          ? `<span class="book-item-warn" title="${escapeHtml(warnTitle)}">⚠️</span>`
          : "";
      const langChipsHtml = renderBookLanguageChipsHtml(b);
      return `
      <div class="book-item ${b.book_id === currentBookId ? "active" : ""}" data-id="${escapeHtml(b.book_id)}">
        <div class="book-item-title">${escapeHtml(b.title)}</div>
        <div class="book-item-meta">
          <span class="book-item-pages">${b.page_count} trang${warnIcon}</span>
          ${langChipsHtml}
        </div>
      </div>`;
    })
    .join("");

  listEl.querySelectorAll(".book-item").forEach((el) => {
    el.addEventListener("click", () => selectBook(el.dataset.id));
  });
}

async function selectBook(bookId) {
  if (currentBookId !== bookId) translationPanelState = null;
  currentBookId = bookId;
  currentBookDetail = null;
  switchView("detail");
  renderSidebar();
  $("detailLoadError").hidden = true;
  $("detailTitleText").textContent = "Đang tải sách…";
  $("detailSubtext").textContent = "Đang tải thông tin sách và các phiên bản EPUB.";
  $("openReaderBtn").disabled = true;
  $("jobPanel").style.display = "none";
  $("partialBanner").style.display = "none";
  $("editionsMatrix").innerHTML = `
    <div class="edition-row">
      <span class="edition-state">Đang tải trạng thái Bản gốc và các bản dịch…</span>
    </div>`;
  await refreshCurrentBook().catch(() => {});
}

function syncBookSummaryIntoSidebar(detail) {
  if (!detail?.book_id) return;
  const idx = books.findIndex((item) => item.book_id === detail.book_id);
  if (idx < 0) return;
  const prev = books[idx];
  const prevJobStatus = prev.latest_job?.status || null;
  const nextJobStatus = detail.latest_job?.status || null;
  const prevExports = prev.exports?.length || 0;
  const nextExports = detail.exports?.length || 0;
  const changed =
    prev.title !== detail.title ||
    prev.page_count !== detail.page_count ||
    prev.capture_state !== detail.capture_state ||
    prev.source_lang !== detail.source_lang ||
    prevJobStatus !== nextJobStatus ||
    prevExports !== nextExports ||
    JSON.stringify(prev.editions || {}) !== JSON.stringify(detail.editions || {});
  books[idx] = {
    ...prev,
    title: detail.title,
    page_count: detail.page_count,
    capture_state: detail.capture_state,
    source_lang: detail.source_lang,
    editions: detail.editions,
    exports: detail.exports,
    latest_job: detail.latest_job
  };
  if (changed) {
    renderSidebar();
  }
  if (typeof renderFloatingJobBar === "function") {
    renderFloatingJobBar();
  }
}

async function refreshCurrentBook() {
  if (!currentBookId) return;
  const requestedBookId = currentBookId;
  try {
    const detail = await api(`/api/books/${encodeURIComponent(requestedBookId)}`);
    if (requestedBookId !== currentBookId) return;
    currentBookDetail = detail;
    syncBookSummaryIntoSidebar(detail);
    if (currentView === "detail") {
      renderDetailView();
    }
  } catch (err) {
    if (requestedBookId === currentBookId && currentView === "detail") {
      $("detailLoadError").hidden = false;
      $("detailLoadErrorText").textContent = currentBookDetail
        ? `Chưa tải được trạng thái mới nhất (${err.message}). Thông tin đang hiển thị có thể đã cũ.`
        : `Không tải được chi tiết sách (${err.message}). Hãy thử lại khi máy chủ cục bộ kết nối trở lại.`;
      if (!currentBookDetail) {
        $("detailTitleText").textContent = "Không tải được chi tiết sách";
        $("detailSubtext").textContent = "Bản gốc và các bản dịch chưa được kiểm tra.";
        $("editionsMatrix").innerHTML = `
          <div class="edition-row">
            <span class="edition-state">Chưa lấy được trạng thái EPUB. Hãy tải lại sau khi máy chủ kết nối.</span>
          </div>`;
      }
    }
    throw err;
  }
}

function renderDetailView() {
  const b = currentBookDetail;
  if (!b) return;
  $("detailLoadError").hidden = true;

  $("detailTitleText").textContent = b.title || b.book_id;
  const dirText =
    b.reading_direction === "left"
      ? "Chữ dọc (lật trái)"
      : "Chữ ngang (lật phải)";
  const stateLabel =
    b.capture_state === "complete"
      ? "Đã xác minh đủ sách"
      : b.capture_state === "incomplete"
      ? "Phát hiện thiếu chương"
      : b.capture_state === "unverified"
      ? "Chưa xác minh phần đầu"
      : b.capture_state === "partial"
      ? "Chưa lấy hết sách"
      : "Chưa có trang";
  $("detailSubtext").textContent = `${b.author || "Unknown"} • ${b.page_count} trang • ${stateLabel} • ${dirText}`;

  if ($("detailMetaEdit").style.display === "none") {
    $("editBookTitle").value = b.title || "";
    $("editBookAuthor").value = b.author || "";
    $("editBookDirection").value = b.reading_direction || "left";
  }

  $("openReaderBtn").disabled = b.page_count === 0;

  // Send to Kindle domain link
  const dom = (b.domain || "").includes("amazon.com") && !(b.domain || "").includes("co.jp")
    ? "https://www.amazon.com/sendtokindle"
    : "https://www.amazon.co.jp/sendtokindle";
  $("sendToKindleLink").href = dom;

  // Job Progress Panel
  const job = b.latest_job;
  const isRunning = job?.status === "running";
  if (job?.status === "failed" && isAmazonSessionError(job.error || job.message)) {
    amazonLoginRequired = true;
    renderAmazonLoginState();
  }
  renderJobBanner(job);

  // Capture recovery banner covers partial books and failed or empty captures.
  const isAutopilot = b.source_type === "autopilot";
  const isUnsafeCapture = ["partial", "incomplete", "unverified"].includes(b.capture_state);
  const showPartial = isUnsafeCapture && !isRunning;
  const showEmptyCapture = isAutopilot && b.capture_state === "empty" && !isRunning;
  const showCaptureHelp = showPartial || showEmptyCapture;
  $("partialBanner").style.display = showCaptureHelp ? "flex" : "none";
  $("forceCreateEpubBtn").style.display = b.capture_state === "incomplete" && !isRunning ? "inline-flex" : "none";
  if (showCaptureHelp) {
    const session = amazonStatus?.browser_session;
    const sessionOwner = session?.active ? session.owner?.label : "";
    let resumeCapIcon = "play";
    let resumeCapAction = "Lấy nốt các trang còn lại";
    if (b.capture_state === "incomplete") {
      const missing = (b.capture_missing_sections || []).join(", ");
      $("partialTitle").textContent = missing
        ? `⚠️ Đã tới cuối nhưng thiếu chương: ${missing}`
        : "⚠️ Mục lục cho thấy sách đang thiếu chương";
      $("partialDescription").textContent =
        "Có thể chọn EPUB này làm nguồn dịch nội dung hiện có. Hãy lấy lại từ Trang bìa nếu muốn bổ sung các chương còn thiếu.";
      resumeCapIcon = "refresh";
      resumeCapAction = "Lấy lại từ Trang bìa";
    } else if (b.capture_state === "unverified") {
      $("partialTitle").textContent = "⚠️ Chưa xác minh được sách đã bắt đầu từ Trang bìa";
      $("partialDescription").textContent =
        "Chưa thể coi EPUB là đầy đủ. Hãy mở mục lục Kindle, kiểm tra mục đầu tiên rồi lấy lại từ Trang bìa.";
      resumeCapIcon = "refresh";
      resumeCapAction = "Lấy lại từ Trang bìa";
    } else if (showEmptyCapture) {
      const previousFailed = ["failed", "stopped"].includes(b.latest_job?.status);
      $("partialTitle").textContent = previousFailed
        ? "⚠️ Chưa lấy được trang Kindle"
        : "📥 Sách chưa có trang Kindle";
      $("partialDescription").textContent = sessionOwner
        ? `${sessionOwner} đang giữ trình duyệt Kindle. Hãy đợi xong hoặc dừng phiên đó rồi thử lại.`
        : previousFailed
        ? "Lần lấy trước chưa thành công. Xem nhật ký phía trên, rồi thử lấy trang lại để tạo EPUB."
        : "Chưa có trang nguồn nên chưa thể tạo EPUB. Hãy lấy trang Kindle trước.";
      resumeCapIcon = previousFailed ? "refresh" : "download";
      resumeCapAction = previousFailed ? "Thử lại lấy trang Kindle" : "Lấy trang Kindle";
    } else {
      $("partialTitle").textContent = `⏸ Sách chưa lấy hết trang (hiện có ${b.page_count} trang)`;
      $("partialDescription").textContent = sessionOwner
        ? `${sessionOwner} đang giữ trình duyệt Kindle. Hãy đợi xong hoặc dừng phiên đó rồi lấy nốt.`
        : "Tiếp tục lấy các trang còn lại để hoàn tất Bản gốc trước khi dịch.";
      resumeCapIcon = "play";
      resumeCapAction = "Lấy nốt các trang còn lại";
    }
    const resumeCapBtn = $("resumeCaptureBtn");
    resumeCapBtn.disabled = isRunning || Boolean(session?.active);
    const resumeCapLabel = sessionOwner
      ? `${resumeCapAction} (Trình duyệt đang bận: ${sessionOwner})`
      : resumeCapAction;
    setActionButton(resumeCapBtn, resumeCapLabel, resumeCapIcon);
    $("partialViewImagesBtn").style.display = b.page_count > 0 ? "inline-flex" : "none";
  } else {
    $("partialViewImagesBtn").style.display = "none";
  }
  syncAmazonCaptureButtons();

  $("detailProviderSelect").disabled = Boolean(
    translationPanelState?.busy || translationPanelState?.loadingModels
  );
  const translationPanelVisible = translationPanelState?.bookId === b.book_id &&
    Boolean($("editionsMatrix").querySelector(".translation-panel"));
  const sourceSelectIsActive = document.activeElement?.matches(
    "#editionsMatrix .edition-source-select"
  );
  const editionMenuIsOpen = hasOpenEditionMenu();
  if (!translationPanelVisible && !sourceSelectIsActive && !editionMenuIsOpen) {
    editionsMatrixRenderDeferred = false;
    renderEditionsMatrix(b, isRunning);
  } else if (editionMenuIsOpen) {
    editionsMatrixRenderDeferred = true;
  }
  updateMissingAiBanner();
}

let activeFloatingJobBookId = null;

function collectActiveFloatingJobs() {
  const byBookId = new Map();
  for (const b of books) {
    if (b?.latest_job?.status === "running") {
      byBookId.set(b.book_id, {
        book_id: b.book_id,
        title: b.title || b.book_id,
        job: b.latest_job
      });
    }
  }
  if (currentBookId && currentBookDetail?.book_id === currentBookId) {
    const detailJob = currentBookDetail.latest_job;
    if (detailJob?.status === "running") {
      const existing = byBookId.get(currentBookDetail.book_id)?.job;
      const detailTs = Date.parse(detailJob.updated_at || detailJob.created_at || 0) || 0;
      const existingTs = Date.parse(existing?.updated_at || existing?.created_at || 0) || 0;
      if (!existing || detailTs >= existingTs) {
        byBookId.set(currentBookDetail.book_id, {
          book_id: currentBookDetail.book_id,
          title: currentBookDetail.title || currentBookDetail.book_id,
          job: detailJob
        });
      }
    } else {
      byBookId.delete(currentBookDetail.book_id);
    }
  }
  return Array.from(byBookId.values()).sort(
    (a, b) =>
      Date.parse(b.job.updated_at || b.job.created_at || 0) -
      Date.parse(a.job.updated_at || a.job.created_at || 0)
  );
}

function renderFloatingJobBar() {
  const bar = $("floatingJobBar");
  if (!bar) return;

  const runningBooks = collectActiveFloatingJobs();
  let primary = null;
  if (runningBooks.length) {
    const currentRunning = runningBooks.find((item) => item.book_id === currentBookId);
    primary = currentRunning || runningBooks[0];
  } else if (amazonStatus?.library_job?.status === "running") {
    primary = {
      book_id: "__amazon_library__",
      title: "Đồng bộ tủ sách Amazon",
      job: amazonStatus.library_job
    };
  }

  if (!primary) {
    activeFloatingJobBookId = null;
    bar.hidden = true;
    document.body.classList.remove("has-floating-job");
    return;
  }

  const { book_id: bookId, title, job } = primary;
  const isLibrarySync = bookId === "__amazon_library__";
  activeFloatingJobBookId = bookId;
  bar.hidden = false;
  document.body.classList.add("has-floating-job");

  $("floatingJobTitle").textContent = title;
  $("floatingJobJumpBtn").title = isLibrarySync
    ? "Mở Tủ sách Amazon"
    : `Mở chi tiết: ${title}`;
  $("floatingJobMessage").textContent = job.message || "Đang xử lý…";

  const extraCount = Math.max(0, runningBooks.length - 1);
  const moreBadge = $("floatingJobMoreBadge");
  moreBadge.hidden = extraCount === 0;
  moreBadge.textContent = extraCount > 0 ? `+${extraCount} khác` : "";

  const counterEl = $("floatingJobCounter");
  const fillEl = $("floatingJobProgressBar");
  if (job.total > 0) {
    const pct = Math.min(100, Math.round((job.done / job.total) * 100));
    counterEl.hidden = false;
    counterEl.textContent = `${job.done}/${job.total} (${pct}%)`;
    fillEl.classList.remove("is-indeterminate");
    fillEl.style.width = `${pct}%`;
  } else {
    counterEl.hidden = true;
    counterEl.textContent = "";
    fillEl.classList.add("is-indeterminate");
    fillEl.style.width = "38%";
  }

  const stopBtn = $("floatingJobStopBtn");
  stopBtn.hidden = isLibrarySync;
  if (!isLibrarySync) {
    stopBtn.disabled = /đang gửi tín hiệu dừng/i.test(job.message || "");
    const stopLabel = stopBtn.disabled ? "Đang dừng" : "Dừng tiến trình đang chạy";
    if (stopBtn.dataset) stopBtn.dataset.tooltip = stopLabel;
    stopBtn.setAttribute?.("aria-label", stopLabel);
    stopBtn.removeAttribute?.("title");
    stopBtn.classList?.toggle("app-icon-spin", stopBtn.disabled);
  }
}

function renderJobBanner(job) {
  renderFloatingJobBar();
  const panel = $("jobPanel");
  if (!job) {
    panel.style.display = "none";
    $("reviewTranslationPreviewBtn").style.display = "none";
    return;
  }
  panel.style.display = "block";
  const pill = $("jobStatusBadge");
  pill.className = `status-pill ${job.status}`;
  const statusMap = {
    running: "Đang chạy",
    completed: "Hoàn tất",
    failed: "Có lỗi",
    stopped: "Đã dừng"
  };
  pill.textContent = statusMap[job.status] || job.status;
  $("jobMessage").textContent = job.message || "";
  $("jobTokenBadge").textContent = `${(job.total_tokens || 0).toLocaleString()} tokens`;
  $("stopJobBtn").style.display = job.status === "running" ? "inline-flex" : "none";
  const canResume =
    ["stopped", "failed"].includes(job.status) &&
    job.job_type === "process_export" &&
    job.request &&
    Object.keys(job.request).length > 0;
  $("resumeJobBtn").style.display = canResume ? "inline-flex" : "none";
  $("livePreviewWhileRunningBtn").style.display =
    job.status === "running" && currentBookDetail?.page_count > 0 ? "inline-flex" : "none";
  $("reviewTranslationPreviewBtn").style.display =
    job.result?.translation_preview ? "inline-flex" : "none";

  let pct = 0;
  if (job.total > 0) {
    pct = Math.min(100, Math.round((job.done / job.total) * 100));
  } else if (job.status === "completed") {
    pct = 100;
  }
  $("jobProgressBar").style.width = `${pct}%`;
  $("jobLogs").textContent = (job.logs || []).join("\n");
}

const openEditionHistoryKeys = new Set();
const collapsedEditionHistoryKeys = new Set();
let activeEditionMenu = null;
let editionMenuGlobalListenersBound = false;
let editionsMatrixRenderDeferred = false;
let deferredEditionsFlushTimer = null;

function hasOpenEditionMenu() {
  return Boolean(
    activeEditionMenu && $("editionsMatrix")?.contains(activeEditionMenu.trigger)
  );
}

function flushDeferredEditionsMatrix() {
  if (!editionsMatrixRenderDeferred) return;
  editionsMatrixRenderDeferred = false;
  if (deferredEditionsFlushTimer) {
    window.clearTimeout(deferredEditionsFlushTimer);
  }
  deferredEditionsFlushTimer = window.setTimeout(() => {
    deferredEditionsFlushTimer = null;
    if (hasOpenEditionMenu()) return;
    if (currentView !== "detail" || !currentBookDetail) return;
    renderDetailView();
  }, 0);
}

function closeActiveEditionMenu(flushDeferred = true) {
  if (!activeEditionMenu) return;
  activeEditionMenu.popover.hidden = true;
  activeEditionMenu.trigger.setAttribute("aria-expanded", "false");
  activeEditionMenu = null;
  if (flushDeferred) {
    flushDeferredEditionsMatrix();
  }
}

function bindEditionMenuGlobalListeners() {
  if (editionMenuGlobalListenersBound) return;
  editionMenuGlobalListenersBound = true;
  document.addEventListener("click", (event) => {
    if (!activeEditionMenu) return;
    const { trigger, popover } = activeEditionMenu;
    if (trigger.contains(event.target) || popover.contains(event.target)) return;
    closeActiveEditionMenu();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeActiveEditionMenu();
    }
  });
  window.addEventListener("resize", closeActiveEditionMenu);
  window.addEventListener("scroll", (event) => {
    if (activeEditionMenu?.popover.contains(event.target)) return;
    closeActiveEditionMenu();
  }, { capture: true });
}

function openEditionMenu(trigger, popover) {
  closeActiveEditionMenu(false);
  popover.hidden = false;
  const trigRect = trigger.getBoundingClientRect();
  const popRect = popover.getBoundingClientRect();
  const left = Math.min(
    window.innerWidth - popRect.width - 8,
    Math.max(8, trigRect.right - popRect.width)
  );
  const top =
    trigRect.bottom + 6 + popRect.height <= window.innerHeight - 8
      ? trigRect.bottom + 6
      : Math.max(8, trigRect.top - popRect.height - 6);
  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
  trigger.setAttribute("aria-expanded", "true");
  activeEditionMenu = { trigger, popover };
}

function renderEditionMoreMenu(label, itemsHtml) {
  if (!itemsHtml || !itemsHtml.trim()) return "";
  const moreIcon = typeof APP_ICONS !== "undefined" ? APP_ICONS.more : "⋯";
  const tip = `Thao tác khác (${escapeHtml(label)})`;
  return `
    <div class="edition-more-menu">
      <button type="button" class="btn btn-secondary btn-sm edition-more-trigger" data-icon-btn aria-haspopup="menu" aria-expanded="false" aria-label="${tip}" data-tooltip="${tip}">${moreIcon}</button>
      <div class="edition-more-popover" role="menu" hidden>${itemsHtml}</div>
    </div>`;
}

const EDITION_ICONS = typeof APP_ICONS !== "undefined" ? {
  download: APP_ICONS.download,
  markdown: APP_ICONS.markdown,
  preview: APP_ICONS.eye,
  rebuild: APP_ICONS.refresh,
  advanced: APP_ICONS.sliders,
  play: APP_ICONS.play,
  sparkles: APP_ICONS.sparkles,
  close: APP_ICONS.close,
  chevronUp: APP_ICONS.chevronUp,
} : {
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
  markdown: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M8 17v-5l2 2.5L12 12v5"/><path d="M15 15l1.5 2 1.5-2"/><path d="M16.5 12v5"/></svg>',
  preview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>',
  rebuild: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
  advanced: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>',
  play: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
  sparkles: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  chevronUp: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
};

function formatEditionTimestamp(value) {
  if (value === null || value === undefined || value === "") return "—";
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return EDITION_DATE_FORMATTER.format(date);
}

function buildMarkdownExportUrl(bookId, mode, translationId = "", sourceVersionId = "") {
  let url = `/api/books/${encodeURIComponent(bookId)}/export-markdown?mode=${encodeURIComponent(mode || "original")}`;
  if (translationId) {
    url += `&translation_id=${encodeURIComponent(translationId)}`;
  }
  if (sourceVersionId) {
    url += `&source_version_id=${encodeURIComponent(sourceVersionId)}`;
  }
  return url;
}

function renderEditionsMatrix(b, isRunning) {
  editionsMatrixRenderDeferred = false;
  if (deferredEditionsFlushTimer) {
    window.clearTimeout(deferredEditionsFlushTimer);
    deferredEditionsFlushTimer = null;
  }
  closeActiveEditionMenu(false);
  const translationPanelBusy = Boolean(
    translationPanelState?.busy || translationPanelState?.loadingModels
  );
  $("detailProviderSelect").disabled = translationPanelBusy;
  const ed = b.editions || {};
  const hasPages = b.page_count > 0;
  const sourceVersions = b.source_versions || [];
  const originalSourceVersions = sourceVersions.filter(
    (version) => version.source_format === "epub"
  );
  const usableSourceVersions = originalSourceVersions.filter((version) => version.is_complete);
  const prov = $("detailProviderSelect").value;
  const aiReady = isProviderReady(prov);
  const srcLang = b.source_lang || "";
  const srcLangName = LANG_META[srcLang]?.label || "";
  const isAutopilot = b.source_type === "autopilot";
  const isPartialCapture = b.capture_state === "partial";
  const isUnsafeCapture = isAutopilot &&
    ["partial", "incomplete", "unverified"].includes(b.capture_state);
  const translationSourceReady = usableSourceVersions.length > 0;
  const ocrPending = isAutopilot && b.capture_complete &&
    Number(b.ocr_done_count || 0) < b.page_count;

  const rows = [];

  // Row 1: Original edition
  const origInfo = ed.original || { ready: false, filename: "", size_kb: 0 };
  const legacyOriginals = (b.exports || []).filter((entry) =>
    /_original(?:-[a-z]{2,3})?\.epub$/i.test(entry.filename || "")
  );
  const origTitle = srcLangName
    ? `📖 Bản gốc <span class="edition-lang-sub">(${escapeHtml(srcLangName)})</span>`
    : "📖 Bản gốc";
  let origStateHtml = "";
  let origActionsHtml = "";
  let origMenuItems = "";

  const origHistoryKey = `${b.book_id}:original`;
  const origLegacyKey = `${b.book_id}:original-legacy`;
  const origSubtableOpen = origInfo.ready && !collapsedEditionHistoryKeys.has(origHistoryKey);
  const origLegacyOpen = openEditionHistoryKeys.has(origLegacyKey);

  if (origInfo.ready && isUnsafeCapture) {
    const detail = b.capture_state === "incomplete"
      ? "mục lục phát hiện thiếu chương"
      : b.capture_state === "unverified"
      ? "chưa xác minh phần đầu"
      : `${b.page_count} trang — chưa tới cuối sách`;
    origStateHtml = `<div class="edition-status-main"><span class="edition-badge partial">⚠️ Chưa đầy đủ</span><span class="edition-state-detail">${detail}</span></div>`;
    if (isAutopilot && b.asin) {
      const capLabel = b.capture_state === "partial" ? "Lấy nốt trang" : "Lấy lại từ Trang bìa";
      const capIcon = b.capture_state === "partial" ? EDITION_ICONS.play : EDITION_ICONS.rebuild;
      origActionsHtml = `<button type="button" class="btn btn-primary btn-sm edition-icon-btn ed-build-btn ed-capture-original-btn" data-icon-btn data-mode="original" data-lang="vi" data-capture-original="1" data-resume-capture="1" aria-label="${capLabel}" data-tooltip="${capLabel}" ${isRunning || isAmazonLoginBusy() ? "disabled" : ""}>${capIcon}</button>`;
    } else {
      origActionsHtml = `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="original" data-lang="vi" data-force="1" aria-label="Tạo lại Bản gốc" data-tooltip="Tạo lại Bản gốc" ${isRunning || !aiReady ? "disabled" : ""}>${EDITION_ICONS.rebuild}</button>`;
    }
  } else if (origInfo.ready) {
    origStateHtml = `<div class="edition-status-main"><span class="edition-badge ready">✅ Đã xong</span><span class="edition-size">${origInfo.size_kb} KB</span></div>`;
    origActionsHtml = `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="original" data-lang="vi" data-force="1" aria-label="Tạo lại Bản gốc" data-tooltip="Tạo lại Bản gốc" ${isRunning || !aiReady ? "disabled" : ""}>${EDITION_ICONS.rebuild}</button>`;
  } else {
    origStateHtml = !hasPages
      ? `<div class="edition-status-main"><span class="edition-state">Chưa có trang Kindle — hãy lấy trang trước để tạo EPUB</span></div>`
      : legacyOriginals.length
      ? `<div class="edition-status-main"><span class="edition-badge partial">⚠️ Có bản cũ</span><span class="edition-state-detail">chưa đối chiếu OCR</span></div>`
      : isUnsafeCapture
      ? `<div class="edition-status-main"><span class="edition-state">Mới có ${b.page_count} trang (chưa đủ sách)</span></div>`
      : `<div class="edition-status-main"><span class="edition-state">Chưa tạo</span></div>`;
    const createOrigLabel = isUnsafeCapture
      ? `Tạo bản tạm (${b.page_count} trang)`
      : "Tạo Bản gốc";
    if (isAutopilot && isUnsafeCapture && b.asin) {
      const recapture = b.capture_state !== "partial";
      const captureLabel = recapture
        ? "Lấy lại từ Trang bìa"
        : "Lấy nốt trang còn lại";
      const captureIcon = recapture ? EDITION_ICONS.rebuild : EDITION_ICONS.play;
      const captureStatus = b.capture_state === "incomplete"
        ? "Cần lấy lại các chương bị thiếu"
        : b.capture_state === "unverified"
        ? "Cần xác minh lại từ Trang bìa"
        : `Mới có ${b.page_count} trang`;
      origStateHtml = legacyOriginals.length
        ? `<div class="edition-status-main"><span class="edition-badge partial">⚠️ Có bản cũ</span><span class="edition-state-detail">${captureStatus.toLowerCase()}</span></div>`
        : `<div class="edition-status-main"><span class="edition-badge partial">${captureStatus}</span></div>`;
      origActionsHtml = `
        <button type="button" class="btn btn-primary btn-sm edition-icon-btn ed-build-btn ed-capture-original-btn" data-icon-btn data-mode="original" data-lang="vi" data-capture-original="1" data-resume-capture="1" aria-label="${captureLabel}" data-tooltip="${captureLabel}" ${isRunning || isAmazonLoginBusy() ? "disabled" : ""}>${captureIcon}</button>
      `;
    } else if (isAutopilot && !hasPages && b.asin) {
      const captureLabel = aiReady ? createOrigLabel : "Lấy trang sách về trước";
      const captureIcon = aiReady ? EDITION_ICONS.sparkles : EDITION_ICONS.download;
      origActionsHtml = `
        <button type="button" class="btn btn-primary btn-sm edition-icon-btn ed-build-btn ed-capture-original-btn" data-icon-btn data-mode="original" data-lang="vi" data-capture-original="1" aria-label="${captureLabel}" data-tooltip="${captureLabel}" ${isRunning || isAmazonLoginBusy() ? "disabled" : ""}>${captureIcon}</button>
      `;
    } else {
      origActionsHtml = `
        <button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="original" data-lang="vi" data-force="0" aria-label="${createOrigLabel}" data-tooltip="${createOrigLabel}" ${!hasPages || isRunning || !aiReady ? "disabled" : ""}>${EDITION_ICONS.sparkles}</button>
      `;
    }
  }

  if (ocrPending) {
    const resumeOcrButton = `<button type="button" class="btn btn-primary btn-sm edition-icon-btn ed-resume-ocr-btn" data-icon-btn ${isRunning || !aiReady ? "disabled" : ""} aria-label="Tiếp tục OCR" data-tooltip="Tiếp tục OCR">${EDITION_ICONS.play}</button>`;
    origStateHtml = `<div class="edition-status-main"><span class="edition-badge partial">OCR ${Number(b.ocr_done_count || 0)}/${b.page_count} trang</span></div>`;
    if (origInfo.ready) {
      origActionsHtml = `${resumeOcrButton}<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="original" data-lang="vi" data-force="1" aria-label="Tạo lại Bản gốc" data-tooltip="Đóng gói lại file EPUB Bản gốc từ dữ liệu OCR đã có" ${isRunning || !aiReady ? "disabled" : ""}>${EDITION_ICONS.rebuild}</button>`;
    } else if (isUnsafeCapture) {
      origActionsHtml = `${resumeOcrButton}<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-preview-btn" data-icon-btn data-rmode="original" aria-label="Đọc thử" data-tooltip="Đọc thử">${EDITION_ICONS.preview}</button>`;
    } else {
      origActionsHtml = resumeOcrButton;
    }
  }

  const currentSource = usableSourceVersions.find((version) => version.is_current) ||
    usableSourceVersions[0];
  const origComplete = Boolean(
    origInfo.ready ||
    (b.is_merged && b.capture_state === "complete" && Number(b.ocr_done_count || 0) >= Number(b.page_count || 0))
  );
  const origCanExport = Boolean(origComplete || currentSource);
  const origMdUrl = buildMarkdownExportUrl(
    b.book_id,
    "original",
    "",
    !origComplete && currentSource ? currentSource.source_version_id : ""
  );
  const legacyItems = legacyOriginals.map((entry) => {
    const matchedSource = usableSourceVersions.find(
      (version) => version.artifact_filename === entry.filename
    );
    const itemSourceId = matchedSource?.source_version_id || "";
    const itemCanExportMd = Boolean(itemSourceId || origComplete);
    const itemMdUrl = itemCanExportMd
      ? buildMarkdownExportUrl(b.book_id, "original", "", itemSourceId)
      : "";
    return { entry, itemMdUrl };
  });
  const legacySubtableShowsMd = Boolean(
    !origInfo.ready &&
    origLegacyOpen &&
    legacyItems.some((item) => Boolean(item.itemMdUrl))
  );
  const origSubtableShowsMd = Boolean(origInfo.ready && origSubtableOpen);
  if (origCanExport && !origSubtableShowsMd && !legacySubtableShowsMd) {
    origActionsHtml += `<a class="btn btn-secondary btn-sm edition-icon-btn ed-download-md-btn" data-icon-btn href="${escapeHtml(origMdUrl)}" download aria-label="Tải Markdown (.zip)" data-tooltip="Tải Markdown (.zip)">${EDITION_ICONS.markdown}</a>`;
  }

  if (origInfo.ready) {
    origStateHtml += `
      <button type="button" class="edition-history-toggle" data-history-collapse="original" aria-expanded="${origSubtableOpen ? "true" : "false"}">
        Chi tiết Bản gốc <span class="edition-history-caret">${origSubtableOpen ? "▴" : "▾"}</span>
      </button>`;
  } else if (legacyOriginals.length) {
    origStateHtml += `
      <button type="button" class="edition-history-toggle" data-history-toggle="original-legacy" aria-expanded="${origLegacyOpen ? "true" : "false"}">
        Lịch sử (${legacyOriginals.length}) <span class="edition-history-caret">${origLegacyOpen ? "▴" : "▾"}</span>
      </button>`;
  }
  origActionsHtml += renderEditionMoreMenu("Bản gốc", origMenuItems);

  const sourceSummary = currentSource
    ? `${usableSourceVersions.length} EPUB Bản gốc sẵn sàng dịch`
    : "Chưa có EPUB Bản gốc để dịch";
  rows.push(`
    <tr>
      <td class="edition-language">${origTitle}</td>
      <td class="edition-source">${sourceSummary}</td>
      <td class="edition-status">${origStateHtml}</td>
      <td class="edition-action-cell"><div class="edition-action-list">${origActionsHtml}</div></td>
    </tr>
  `);
  if (origInfo.ready && origSubtableOpen) {
    const origDlUrl = `/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(origInfo.filename)}`;
    const origSourceText = origInfo.source_label || "OCR";
    const origModelText = origInfo.model || "—";
    const origDateText = formatEditionTimestamp(origInfo.updated_at);
    rows.push(`
      <tr class="edition-table-panel-row edition-history-row">
        <td colspan="4">
          <div class="edition-subtable-wrap">
            <div class="edition-subtable-bar">
              <span class="edition-subtable-title">Chi tiết Bản gốc</span>
              <button type="button" class="btn btn-secondary btn-sm edition-icon-btn edition-subtable-collapse-btn" data-icon-btn data-history-collapse="original" aria-expanded="true" aria-label="Thu nhỏ" data-tooltip="Thu nhỏ">${EDITION_ICONS.chevronUp}</button>
            </div>
            <table class="edition-subtable" aria-label="Chi tiết Bản gốc">
              <thead>
                <tr>
                  <th scope="col">Nguồn</th>
                  <th scope="col">Model OCR</th>
                  <th scope="col">Ngày tạo</th>
                  <th scope="col" class="edition-subtable-actions-col">Thao tác</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td class="edition-subtable-source">${escapeHtml(origSourceText)}</td>
                  <td><code>${escapeHtml(origModelText)}</code></td>
                  <td class="edition-subtable-date">${escapeHtml(origDateText)}</td>
                  <td class="edition-subtable-actions-col">
                    <div class="edition-subtable-actions">
                      <a class="btn btn-secondary btn-sm edition-icon-btn" data-icon-btn href="${origDlUrl}" download aria-label="Tải EPUB" data-tooltip="Tải EPUB">${EDITION_ICONS.download}</a>
                      <a class="btn btn-secondary btn-sm edition-icon-btn ed-download-md-btn" data-icon-btn href="${escapeHtml(origMdUrl)}" download aria-label="Tải Markdown (.zip)" data-tooltip="Tải Markdown (.zip)">${EDITION_ICONS.markdown}</a>
                      <button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-preview-btn" data-icon-btn data-rmode="original" aria-label="Đọc thử" data-tooltip="Đọc thử">${EDITION_ICONS.preview}</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </td>
      </tr>
    `);
  } else if (!origInfo.ready && legacyOriginals.length && origLegacyOpen) {
    rows.push(`
      <tr class="edition-table-panel-row edition-history-row">
        <td colspan="4">
          <div class="edition-history-panel">
            <div class="edition-history-panel-head">
              <strong>Lịch sử (${legacyOriginals.length})</strong>
              <button type="button" class="btn btn-secondary btn-sm edition-icon-btn" data-icon-btn data-history-toggle="original-legacy" aria-label="Đóng" data-tooltip="Đóng">${EDITION_ICONS.close}</button>
            </div>
            <div class="edition-history-list">
              ${legacyItems.map(({ entry, itemMdUrl }) => {
                const filename = encodeURIComponent(entry.filename);
                const mdBtnHtml = itemMdUrl
                  ? `<a class="btn btn-secondary btn-sm edition-icon-btn ed-download-md-btn" data-icon-btn href="${escapeHtml(itemMdUrl)}" download aria-label="Tải Markdown (.zip)" data-tooltip="Tải Markdown (.zip)">${EDITION_ICONS.markdown}</a>`
                  : "";
                return `
                  <div class="edition-history-item">
                    <span>${escapeHtml(entry.filename)}</span>
                    <div class="edition-subtable-actions">
                      <a class="btn btn-secondary btn-sm edition-icon-btn" data-icon-btn href="/api/books/${encodeURIComponent(b.book_id)}/exports/${filename}" download aria-label="Tải EPUB cũ" data-tooltip="Tải EPUB cũ">${EDITION_ICONS.download}</a>
                      ${mdBtnHtml}
                    </div>
                  </div>
                `;
              }).join("")}
            </div>
          </div>
        </td>
      </tr>
    `);
  }

  // Keep every target visible because each row can use a different source version.
  // The selected source may differ per target language, so don't hide the
  // book's OCR language globally. Each row validates against its own source.
  const targetLangs = Object.keys(LANG_META);
  for (const code of targetLangs) {
    const meta = LANG_META[code];
    const info = ed[code] || { ready: false, filename: "", size_kb: 0 };
    const sourceSelectionKey = `${b.book_id}:${code}`;
    const explicitSourceId = sourceVersionSelections.get(sourceSelectionKey) ||
      (translationPanelState?.bookId === b.book_id && translationPanelState.targetLang === code
        ? translationPanelState.sourceVersionId
        : "");
    const pinnedSource = usableSourceVersions.find(
      (version) => version.source_version_id === info.source_version_id
    );
    const explicitSource = usableSourceVersions.find(
      (version) => version.source_version_id === explicitSourceId
    );
    const defaultSource = explicitSource || pinnedSource || (!info.source_version_id
      ? usableSourceVersions.find((version) => version.is_current) || usableSourceVersions[0]
      : null);
    const requiresSourceChoice = Boolean(info.source_version_id && !pinnedSource && !explicitSource);
    const selectedSourceLanguage = String(defaultSource?.language || "").toLowerCase().split("-")[0];
    const sourceMatchesTarget = Boolean(defaultSource && selectedSourceLanguage === code);
    const canUseSelectedSource = translationSourceReady && Boolean(defaultSource) && !sourceMatchesTarget;
    const sourceSelectHtml = `
      <select class="edition-source-select" data-source-version="${code}" aria-label="Nguồn dùng để dịch ${meta.label}" ${isRunning || !usableSourceVersions.length ? "disabled" : ""}>
        ${!defaultSource ? `<option value="" selected disabled>${requiresSourceChoice ? "Nguồn trước đây chưa lưu · chọn nguồn" : "Chọn nguồn dịch"}</option>` : ""}
        ${usableSourceVersions.map((version) => {
          const versionId = escapeHtml(version.source_version_id);
          const languageCode = String(version.language || "").toLowerCase().split("-")[0];
          const languageLabel = LANG_META[languageCode]?.label || version.language || "chưa rõ ngôn ngữ";
          const artifactTime = Number(version.artifact_updated_at || 0);
          const shortVersion = artifactTime
            ? SOURCE_VERSION_DATE_FORMATTER.format(new Date(artifactTime * 1000))
            : version.artifact_filename || version.label;
          const versionLabel = version.is_current
            ? `Mới nhất · ${shortVersion}`
            : `Bản gốc · ${shortVersion} · ${String(version.source_version_id).slice(-4)}`;
          const selected = version.source_version_id === defaultSource?.source_version_id ? "selected" : "";
          return `<option value="${versionId}" title="${escapeHtml(version.artifact_filename || version.label)}" ${selected}>${escapeHtml(versionLabel)} · ${escapeHtml(languageLabel)}</option>`;
        }).join("")}
      </select>`;
    let stateHtml = "";
    let actionsHtml = "";
    const advancedOpen = translationPanelState?.bookId === b.book_id &&
      translationPanelState.targetLang === code;
    const advancedForce = Boolean(info.ready && !info.partial);
    const latestRun = (b.translation_runs || [])
      .filter((run) => run.target_lang === code)
      .sort((a, c) => String(c.updated_at || "").localeCompare(String(a.updated_at || "")))[0];
    const incompleteRun = latestRun && ["stopped", "failed", "preview_ready"].includes(latestRun.status)
      ? latestRun
      : null;

    const advLabel = advancedOpen ? "Đóng dịch nâng cao" : "Dịch nâng cao";
    const advancedBtn = `
      <button type="button" class="btn btn-secondary btn-sm edition-icon-btn ${advancedOpen ? "is-active" : ""}" data-icon-btn data-translation-advanced-btn="${code}" data-force="${advancedForce ? "1" : "0"}" aria-label="${advLabel}" data-tooltip="${advLabel}" ${translationPanelBusy || !canUseSelectedSource || isRunning ? "disabled" : ""}>
        ${EDITION_ICONS.advanced}
      </button>`;
    const resumeBtnClass = info.ready || info.partial ? "btn-secondary" : "btn-primary";
    const resumeIconBtn = incompleteRun && !isRunning
      ? `<button type="button" class="btn ${resumeBtnClass} btn-sm edition-icon-btn ed-resume-translation-btn" data-icon-btn data-translation-id="${escapeHtml(incompleteRun.translation_id)}" data-lang="${code}" aria-label="Tiếp tục lượt dịch" data-tooltip="Tiếp tục lượt dịch">${EDITION_ICONS.play}</button>`
      : "";
    const rerunIconBtn = info.ready || info.partial
      ? `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="translated" data-lang="${code}" data-force="1" aria-label="Dịch lại từ đầu" data-tooltip="Dịch lại từ đầu" ${!canUseSelectedSource || isRunning || !aiReady ? "disabled" : ""}>${EDITION_ICONS.rebuild}</button>`
      : "";
    const menuSections = [];

    const historyEntries = info.history || [];
    const hasHistory = historyEntries.length > 0;
    const historyKey = `${b.book_id}:translation-${code}`;
    const historyOpen = hasHistory && !collapsedEditionHistoryKeys.has(historyKey);
    const hasCompletedTranslation = Boolean(
      info.ready || (b.available_translations || []).includes(code)
    );
    const subtableHasLatestMd = Boolean(
      hasHistory && historyOpen && historyEntries[0]?.can_preview !== false
    );
    const latestTrId = historyEntries[0]?.translation_id || "";
    const latestMdUrl = buildMarkdownExportUrl(b.book_id, code, latestTrId);
    const rowMdIconBtn = hasCompletedTranslation && !subtableHasLatestMd
      ? `<a class="btn btn-secondary btn-sm edition-icon-btn ed-download-md-btn" data-icon-btn href="${escapeHtml(latestMdUrl)}" download aria-label="Tải Markdown (.zip)" data-tooltip="Tải Markdown (.zip)">${EDITION_ICONS.markdown}</a>`
      : "";

    if (
      info.partial &&
      !isRunning &&
      translationSourceReady &&
      defaultSource?.is_current
    ) {
      const pd = info.partial;
      const prog = pd.total ? `${pd.done}/${pd.total} cụm` : `${pd.done} cụm`;
      const oldNote = info.ready ? `<span class="edition-state-detail">Có bản cũ</span>` : "";
      stateHtml = `<div class="edition-status-main"><span class="edition-badge partial">⏸ Dịch dở ${prog}</span>${oldNote}</div>`;
      const continueBtn = `<button type="button" class="btn btn-primary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="translated" data-lang="${code}" data-force="0" aria-label="Tiếp tục dịch" data-tooltip="Tiếp tục dịch" ${!canUseSelectedSource || !aiReady ? "disabled" : ""}>${EDITION_ICONS.play}</button>`;
      const previewPartialBtn = hasHistory
        ? ""
        : `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-preview-btn" data-icon-btn data-rmode="${code}" aria-label="Đọc thử phần đã dịch xong" data-tooltip="Đọc thử phần đã dịch xong">${EDITION_ICONS.preview}</button>`;
      actionsHtml = `${continueBtn}${previewPartialBtn}${advancedBtn}${rerunIconBtn}${rowMdIconBtn}`;
    } else if (info.ready && isUnsafeCapture && !translationSourceReady) {
      stateHtml = `<div class="edition-status-main"><span class="edition-badge partial">⚠️ Tạo trước xác minh</span></div>`;
      actionsHtml = `${advancedBtn}${rerunIconBtn}${rowMdIconBtn}`;
    } else if (info.ready && (!isAutopilot || !isPartialCapture || translationSourceReady)) {
      stateHtml = `<div class="edition-status-main"><span class="edition-badge ready">✅ Đã xong</span><span class="edition-size">${info.size_kb} KB</span></div>`;
      actionsHtml = `${rerunIconBtn}${advancedBtn}${resumeIconBtn}${rowMdIconBtn}`;
    } else {
      if (info.partial) {
        const progress = info.partial.total
          ? `${info.partial.done}/${info.partial.total} cụm`
          : `${info.partial.done} cụm`;
        stateHtml = `<div class="edition-status-main"><span class="edition-badge partial">Dịch dở ${progress}</span><span class="edition-state-detail">Chọn EPUB Bản gốc tương ứng để tiếp tục.</span></div>`;
      } else if (!translationSourceReady) {
        stateHtml = `<div class="edition-status-main"><span class="edition-state">Cần tạo EPUB Bản gốc trước khi dịch</span></div>`;
      } else if (!defaultSource) {
        stateHtml = `<div class="edition-status-main"><span class="edition-state">${requiresSourceChoice ? "Nguồn của bản dịch cũ không còn trong danh sách" : "Chọn một nguồn hoàn chỉnh để dịch"}</span></div>`;
      } else if (sourceMatchesTarget) {
        stateHtml = `<div class="edition-status-main"><span class="edition-state">Nguồn đang chọn là ${escapeHtml(meta.label.toLowerCase())}, không cần dịch</span></div>`;
      } else {
        stateHtml = `<div class="edition-status-main"><span class="edition-state">Chưa dịch</span></div>`;
      }
      const btnClass = code === "vi" ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
      const disabledAttr = !canUseSelectedSource || isRunning || !aiReady ? "disabled" : "";
      if (incompleteRun && !isRunning) {
        const newTranslateBtn = `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-build-btn" data-icon-btn data-mode="translated" data-lang="${code}" data-force="0" aria-label="Dịch mới ${escapeHtml(meta.label)}" data-tooltip="Dịch mới ${escapeHtml(meta.label)}" ${disabledAttr}>${EDITION_ICONS.sparkles}</button>`;
        actionsHtml = `${resumeIconBtn}${newTranslateBtn}${advancedBtn}${rerunIconBtn}${rowMdIconBtn}`;
      } else {
        actionsHtml = `
          <button type="button" class="${btnClass} edition-icon-btn ed-build-btn" data-icon-btn data-mode="translated" data-lang="${code}" data-force="0" aria-label="Dịch ${escapeHtml(meta.label)}" data-tooltip="Dịch ${escapeHtml(meta.label)}" ${disabledAttr}>${EDITION_ICONS.sparkles}</button>
          ${advancedBtn}${rerunIconBtn}${rowMdIconBtn}
        `;
      }
    }

    const menuItemsHtml = menuSections
      .filter((section) => section && section.trim())
      .join('<div class="edition-menu-divider" role="separator"></div>');
    actionsHtml = `${actionsHtml}${renderEditionMoreMenu(meta.label, menuItemsHtml)}`;

    if (sourceMatchesTarget && info.ready) {
      stateHtml += `<div class="edition-source-warning">Nguồn đang chọn cùng ngôn ngữ với đích; hãy chọn nguồn khác để dịch lại.</div>`;
    } else if (requiresSourceChoice && info.ready) {
      stateHtml += `<div class="edition-source-warning">Nguồn của bản dịch hiện tại không còn trong danh sách. Chọn nguồn để tạo bản dịch mới.</div>`;
    }
    if (hasHistory) {
      stateHtml += `
        <button type="button" class="edition-history-toggle" data-history-collapse="translation-${code}" aria-expanded="${historyOpen ? "true" : "false"}">
          Lịch sử (${historyEntries.length}) <span class="edition-history-caret">${historyOpen ? "▴" : "▾"}</span>
        </button>`;
    }

    rows.push(`
      <tr>
        <td class="edition-language">${meta.icon} ${meta.label}</td>
        <td class="edition-source">${sourceSelectHtml}</td>
        <td class="edition-status">${stateHtml}</td>
        <td class="edition-action-cell"><div class="edition-action-list">${actionsHtml}</div></td>
      </tr>
    `);
    if (hasHistory && historyOpen) {
      rows.push(`
        <tr class="edition-table-panel-row edition-history-row">
          <td colspan="4">
            <div class="edition-subtable-wrap">
              <div class="edition-subtable-bar">
                <span class="edition-subtable-title">Lịch sử (${historyEntries.length})</span>
                <button type="button" class="btn btn-secondary btn-sm edition-icon-btn edition-subtable-collapse-btn" data-icon-btn data-history-collapse="translation-${code}" aria-expanded="true" aria-label="Thu nhỏ" data-tooltip="Thu nhỏ">${EDITION_ICONS.chevronUp}</button>
              </div>
              <table class="edition-subtable" aria-label="Lịch sử bản dịch ${escapeHtml(meta.label)}">
                <thead>
                  <tr>
                    <th scope="col">Nguồn dịch</th>
                    <th scope="col">Model</th>
                    <th scope="col">Phong cách</th>
                    <th scope="col">Ngày dịch</th>
                    <th scope="col" class="edition-subtable-actions-col">Thao tác</th>
                  </tr>
                </thead>
                <tbody>
                  ${historyEntries.map((entry) => {
                    const sourceText = entry.source_version_label || "—";
                    const modelText = entry.model || "—";
                    const styleText = entry.style_name || (entry.style ? getStyleDisplayName(entry.style) : "") || "—";
                    const dateText = formatEditionTimestamp(entry.updated_at);
                    const downloadUrl = `/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(entry.filename)}`;
                    const mdDownloadUrl = buildMarkdownExportUrl(b.book_id, code, entry.translation_id || "");
                    const mdBtnHtml = entry.can_preview !== false
                      ? `<a class="btn btn-secondary btn-sm edition-icon-btn ed-download-md-btn" data-icon-btn href="${escapeHtml(mdDownloadUrl)}" download aria-label="Tải Markdown (.zip)" data-tooltip="Tải Markdown (.zip)">${EDITION_ICONS.markdown}</a>`
                      : "";
                    const previewBtnHtml = entry.can_preview !== false
                      ? `<button type="button" class="btn btn-secondary btn-sm edition-icon-btn ed-preview-btn" data-icon-btn data-rmode="${code}" data-translation-id="${escapeHtml(entry.translation_id || "")}" aria-label="Đọc thử" data-tooltip="Đọc thử">${EDITION_ICONS.preview}</button>`
                      : "";
                    return `
                      <tr>
                        <td class="edition-subtable-source">${escapeHtml(sourceText)}</td>
                        <td><code>${escapeHtml(modelText)}</code></td>
                        <td>${escapeHtml(styleText)}</td>
                        <td class="edition-subtable-date">${escapeHtml(dateText)}</td>
                        <td class="edition-subtable-actions-col">
                          <div class="edition-subtable-actions">
                            <a class="btn btn-secondary btn-sm edition-icon-btn" data-icon-btn href="${downloadUrl}" download aria-label="Tải EPUB" data-tooltip="Tải EPUB">${EDITION_ICONS.download}</a>
                            ${mdBtnHtml}
                            ${previewBtnHtml}
                          </div>
                        </td>
                      </tr>
                    `;
                  }).join("")}
                </tbody>
              </table>
            </div>
          </td>
        </tr>
      `);
    }
    if (advancedOpen) {
      rows.push(`<tr class="edition-table-panel-row"><td colspan="4">${renderTranslationPanel(translationPanelState)}</td></tr>`);
    }
  }

  const editionsMatrix = $("editionsMatrix");
  editionsMatrix.innerHTML = `
    <table class="editions-table">
      <thead><tr><th scope="col">Phiên bản</th><th scope="col">Nguồn dịch</th><th scope="col">Trạng thái</th><th scope="col">Thao tác</th></tr></thead>
      <tbody>${rows.join("")}</tbody>
    </table>`;
  editionsMatrix.scrollLeft = 0;
  bindEditionMenuGlobalListeners();
  editionsMatrix.querySelectorAll(".edition-more-trigger").forEach((trigger) => {
    trigger.addEventListener("click", (event) => {
      event.stopPropagation();
      const popover = trigger.parentElement?.querySelector(".edition-more-popover");
      if (!popover) return;
      if (activeEditionMenu?.trigger === trigger) {
        closeActiveEditionMenu();
      } else {
        openEditionMenu(trigger, popover);
      }
    });
  });
  editionsMatrix.querySelectorAll(".edition-menu-item").forEach((item) => {
    item.addEventListener("click", () => {
      closeActiveEditionMenu();
    });
  });
  editionsMatrix.querySelectorAll("[data-history-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = `${b.book_id}:${btn.dataset.historyToggle}`;
      if (openEditionHistoryKeys.has(key)) {
        openEditionHistoryKeys.delete(key);
      } else {
        openEditionHistoryKeys.add(key);
      }
      renderEditionsMatrix(b, isRunning);
    });
  });
  editionsMatrix.querySelectorAll("[data-history-collapse]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = `${b.book_id}:${btn.dataset.historyCollapse}`;
      if (collapsedEditionHistoryKeys.has(key)) {
        collapsedEditionHistoryKeys.delete(key);
      } else {
        collapsedEditionHistoryKeys.add(key);
      }
      renderEditionsMatrix(b, isRunning);
    });
  });
  editionsMatrix.querySelectorAll("[data-source-version]").forEach((select) => {
    select.addEventListener("change", () => {
      const targetLang = select.dataset.sourceVersion;
      const scrollLeft = editionsMatrix.scrollLeft;
      sourceVersionSelections.set(`${b.book_id}:${targetLang}`, select.value);
      if (translationPanelState?.targetLang === targetLang) {
        translationPanelState.sourceVersionId = select.value;
        invalidateTranslationPreview();
        translationPanelState.status = "Đã đổi nguồn. Hãy tạo lại bản dịch thử trước khi dịch cả sách.";
      }
      renderEditionsMatrix(b, isRunning);
      requestAnimationFrame(() => {
        const updatedSelect = [...editionsMatrix.querySelectorAll("[data-source-version]")]
          .find((item) => item.dataset.sourceVersion === targetLang);
        updatedSelect?.focus({ preventScroll: true });
        editionsMatrix.scrollLeft = scrollLeft;
      });
    });
  });


  document.querySelectorAll(".ed-preview-btn").forEach((btn) => {
    btn.addEventListener("click", () => openReader(btn.dataset.rmode, btn.dataset.translationId || ""));
  });
  document.querySelectorAll(".ed-build-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.captureOriginal === "1") {
        triggerCaptureAndBuildOriginal(b, btn.dataset.resumeCapture === "1");
        return;
      }
      if (btn.dataset.mode === "original") {
        triggerProcessEdition(btn.dataset.mode, btn.dataset.lang, false);
      } else {
        const sourceVersionId = editionsMatrix.querySelector(
          `[data-source-version="${btn.dataset.lang}"]`
        )?.value || null;
        triggerSimpleTranslation(btn.dataset.lang, btn.dataset.force === "1", sourceVersionId);
      }
    });
  });

  document.querySelectorAll(".ed-resume-ocr-btn").forEach((button) => {
    button.addEventListener("click", resumeOcrFromSavedPages);
  });

  editionsMatrix.querySelectorAll("[data-translation-advanced-btn]").forEach((button) => {
    button.addEventListener("click", () => {
      const targetLang = button.dataset.translationAdvancedBtn;
      if (translationPanelState?.bookId === b.book_id && translationPanelState.targetLang === targetLang) {
        closeTranslationPanel();
        return;
      }
      const sourceVersionId = editionsMatrix.querySelector(
        `[data-source-version="${targetLang}"]`
      )?.value || null;
      openTranslationPanel(targetLang, button.dataset.force === "1", null, sourceVersionId);
    });
  });

  const panel = $("editionsMatrix").querySelector(".translation-panel");
  if (panel && translationPanelState?.bookId === b.book_id) {
    bindTranslationPanel(panel);
    if (translationPanelState.previewData) {
      renderTranslationPreview(translationPanelState.previewData);
    }
  }
  document.querySelectorAll(".ed-resume-translation-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const provider = $("detailProviderSelect")?.value || null;
      if (provider && !isProviderReady(provider)) {
        updateMissingAiBanner();
        alert("Vui lòng đăng nhập Gemini / ChatGPT hoặc nhập API Key trước.");
        return;
      }
      const targetLang = btn.dataset.lang || "";
      const translateModel = (
        translationPanelState?.bookId === b.book_id
        && translationPanelState.targetLang === targetLang
        && translationPanelState.model
      ) ? translationPanelState.model : null;
      try {
        await api(
          `/api/books/${encodeURIComponent(b.book_id)}/translations/${encodeURIComponent(btn.dataset.translationId)}/resume`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider,
              translate_model: translateModel,
            }),
          }
        );
        await refreshCurrentBook();
      } catch (err) {
        alert(err.message);
      }
    });
  });
}

async function triggerProcessEdition(mode, targetLang, forceTranslate = false) {
  if (!currentBookId) return;
  if (forceTranslate && mode === "translated" && !confirm("Dịch lại từ đầu? Quá trình sẽ dùng token cho toàn bộ sách.")) return;
  const prov = $("detailProviderSelect").value;
  if (!isProviderReady(prov)) {
    updateMissingAiBanner();
    alert("Vui lòng đăng nhập Gemini / ChatGPT hoặc nhập API Key trước.");
    return;
  }
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/process`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode,
        target_lang: targetLang,
        provider: prov,
        force_translate: forceTranslate
      })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}

async function triggerCaptureAndBuildOriginal(book, resumeCapture = false) {
  if (!book?.asin || isAmazonLoginBusy()) return;
  if (!confirmDailySafetyIfNeeded(book.asin)) return;

  const provider = $("detailProviderSelect").value;
  try {
    const res = await api("/api/autopilot/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kindle_input: book.asin,
        domain: book.domain || "read.amazon.co.jp",
        direction: "auto",
        mode: "original",
        target_lang: "vi",
        provider,
        speed_profile: selectedSpeedProfile,
        max_pages: 1000,
        headless: false,
        resume: resumeCapture,
        capture_only: !isProviderReady(provider)
      })
    });
    currentBookId = res.book_id;
    switchView("detail");
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
}

async function resumeOcrFromSavedPages() {
  if (!currentBookId || !currentBookDetail) return;
  // Always honour the provider currently selected in the UI so users can switch
  // (e.g. Gemini quota exhausted -> ChatGPT) and continue from cached pages.
  const provider = $("detailProviderSelect").value ||
    currentBookDetail.last_autopilot_request?.provider;
  if (!isProviderReady(provider)) {
    updateMissingAiBanner();
    alert("Vui lòng đăng nhập Gemini / ChatGPT hoặc nhập API Key trước.");
    return;
  }
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/resume-ocr`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, mode: "original" })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}

/* ================= IN-APP READER (LIVE PREVIEW) ================= */
async function openReader(preferredMode = "auto", translationId = "") {
  if (!currentBookId) return;
  readerMode = preferredMode || "auto";
  readerTranslationId = translationId || "";
  readerChapterIdx = 0;
  readerPageIdx = 0;
  switchView("reader");
  await loadPreviewData();
}

async function loadPreviewData() {
  if (!currentBookId) return;
  const query = new URLSearchParams({ mode: readerMode });
  if (readerTranslationId) {
    query.set("translation_id", readerTranslationId);
  }
  previewData = await api(
    `/api/books/${encodeURIComponent(currentBookId)}/preview?${query.toString()}`
  );
  readerMode = previewData.active_mode;
  readerTranslationId = previewData.active_translation_id || "";
  renderReader();
  const latestHistoryId = currentBookDetail?.editions?.[readerMode]?.history?.[0]?.translation_id || "";
  const viewingLatest = !readerTranslationId || !latestHistoryId || readerTranslationId === latestHistoryId;
  if (LANG_META[readerMode] && !previewData.translated_title && viewingLatest) {
    void ensureTranslatedReaderTitle(currentBookId, readerMode);
  }
}

async function ensureTranslatedReaderTitle(bookId, targetLang) {
  if (!bookId || !LANG_META[targetLang] || previewData?.translated_title) return;
  const requestKey = `${bookId}:${targetLang}`;
  if (readerTitleTranslationsPending.has(requestKey)) return;
  readerTitleTranslationsPending.add(requestKey);
  const status = $("readerAuditStatus");
  status.hidden = false;
  status.textContent = "Đang dịch tên sách sang ngôn ngữ bản dịch...";
  try {
    const started = await api(
      `/api/books/${encodeURIComponent(bookId)}/translations/${encodeURIComponent(targetLang)}/translate-title`,
      { method: "POST" }
    );
    if (started.translated_title) {
      if (currentBookId === bookId && readerMode === targetLang) await loadPreviewData();
      return;
    }
    const job = started.job || started;
    const completed = await waitForJobUpdates(job, (current) => {
      status.hidden = false;
      status.textContent = current?.message || "Đang dịch tên sách...";
    });
    if (completed?.status !== "completed") {
      throw new Error(completed?.error || completed?.message || "Không dịch được tên sách.");
    }
    if (currentBookId === bookId && readerMode === targetLang) {
      await refreshCurrentBook();
      await loadPreviewData();
      status.hidden = false;
      status.textContent = `Đã dịch tên sách: ${completed.result?.translated_title || "hoàn tất"}.`;
    }
  } catch (err) {
    if (currentBookId === bookId && readerMode === targetLang) {
      status.hidden = false;
      status.textContent = `Chưa dịch được tên sách. Bấm Làm mới để thử lại: ${err.message}`;
    }
  } finally {
    readerTitleTranslationsPending.delete(requestKey);
  }
}

async function replaceAllInTranslation() {
  if (!currentBookId || !previewData || previewData.active_mode === "original" || previewData.active_mode === "images") return;
  const findText = $("readerFindText").value;
  const replaceText = $("readerReplaceText").value;
  if (!findText) return alert("Nhập nội dung cần tìm.");
  if (!confirm(`Thay tất cả “${findText}” trong bản dịch ${previewData.active_mode}? Moneta sẽ tạo một phiên bản EPUB mới.`)) return;
  const button = $("readerReplaceAllBtn");
  button.disabled = true;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/translations/${encodeURIComponent(previewData.active_mode)}/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_lang: previewData.active_mode, find_text: findText, replace_text: replaceText })
    });
    await refreshCurrentBook();
    await loadPreviewData();
    alert("Đã thay nội dung và tạo EPUB mới.");
  } catch (err) {
    alert(err.message);
  } finally {
    button.disabled = false;
  }
}

async function auditRepairTranslation() {
  if (!currentBookId || !previewData || !LANG_META[previewData.active_mode]) return;
  const button = $("readerAuditRepairBtn");
  const status = $("readerAuditStatus");
  button.disabled = true;
  status.hidden = false;
  status.textContent = "Đang rà các đoạn còn chữ Nhật...";
  try {
    const started = await api(
      `/api/books/${encodeURIComponent(currentBookId)}/translations/${encodeURIComponent(previewData.active_mode)}/audit-repair`,
      { method: "POST" }
    );
    const completed = await waitForJob(started.job.job_id, status);
    const result = completed.result || {};
    if (result.repaired_blocks > 0) {
      await refreshCurrentBook();
      await loadPreviewData();
      status.hidden = false;
      status.textContent = `Đã sửa ${result.repaired_blocks} đoạn và tạo EPUB mới: ${result.output_epub}.`;
    } else {
      status.hidden = false;
      status.textContent = result.message || "Đã rà xong; không có lỗi dịch cần sửa.";
    }
  } catch (err) {
    status.hidden = false;
    status.textContent = `Rà soát chưa hoàn tất: ${err.message}`;
  } finally {
    button.disabled = false;
  }
}

function renderReader() {
  if (!previewData) return;
  $("readerBookTitle").textContent = previewData.title || previewData.book_id;
  $("readerCoverBtn").setAttribute("aria-label", `Xem bìa EPUB của ${previewData.title || previewData.book_id}`);

  const isRunning = currentBookDetail?.latest_job?.status === "running";
  $("readerTocToggleBtn").hidden = previewData.active_mode === "images" || (previewData.chapters || []).length < 2;
  $("readerPartialPill").style.display = isRunning ? "inline-block" : "none";

  // Notice when partial
  const notice = $("readerPartialNotice");
  if (previewData.is_partial_preview && previewData.active_mode !== "images") {
    notice.style.display = "block";
    notice.textContent = `⏳ Đang xem nội dung của ${previewData.processed_pages}/${previewData.page_count} trang đã xử lý xong.`;
  } else if (
    ["partial", "incomplete", "unverified"].includes(previewData.capture_state) &&
    previewData.active_mode === "images"
  ) {
    notice.style.display = "block";
    notice.textContent = previewData.capture_state === "incomplete"
      ? `⚠️ Đang xem ${previewData.page_count} trang ảnh; mục lục cho thấy thiếu chương đầu.`
      : previewData.capture_state === "unverified"
      ? `⚠️ Đang xem ${previewData.page_count} trang ảnh; chưa xác minh được điểm bắt đầu.`
      : `⏸ Đang xem ${previewData.page_count} trang ảnh đã lấy về máy (chưa tới cuối sách).`;
  } else {
    notice.style.display = "none";
  }

  // Mode buttons
  const avail = new Set(previewData.available_modes || []);
  document.querySelectorAll(".rmode-btn").forEach((btn) => {
    const m = btn.dataset.rmode;
    if (LANG_META[m]) {
      btn.style.display = avail.has(m) ? "inline-block" : "none";
    }
    btn.classList.toggle("active", m === previewData.active_mode);
    btn.disabled = !avail.has(m);
  });
  const auditBtn = $("readerAuditRepairBtn");
  const canAuditJapaneseTranslation =
    previewData.source_language === "ja" &&
    previewData.active_mode !== "original" &&
    previewData.active_mode !== "images";
  auditBtn.style.display = canAuditJapaneseTranslation ? "inline-flex" : "none";
  auditBtn.disabled = canAuditJapaneseTranslation && isRunning;

  // Download buttons if EPUB or completed Markdown exists for this mode
  const dlBtn = $("readerDownloadBtn");
  const edInfo = (previewData.editions || {})[previewData.active_mode];
  const dlFilename = previewData.active_translation_filename || (edInfo?.ready ? edInfo.filename : "");
  if (dlFilename) {
    dlBtn.style.display = "inline-flex";
    dlBtn.href = `/api/books/${encodeURIComponent(previewData.book_id)}/exports/${encodeURIComponent(dlFilename)}`;
  } else {
    dlBtn.style.display = "none";
  }
  const dlMdBtn = $("readerDownloadMdBtn");
  if (dlMdBtn) {
    const canExportMd = Boolean(
      previewData.active_mode !== "images" &&
      (previewData.can_export_markdown ?? !previewData.is_partial_preview)
    );
    if (canExportMd) {
      dlMdBtn.style.display = "inline-flex";
      dlMdBtn.href = buildMarkdownExportUrl(
        previewData.book_id,
        previewData.active_mode,
        previewData.active_translation_id || ""
      );
    } else {
      dlMdBtn.style.display = "none";
      dlMdBtn.href = "#";
    }
  }

  if (previewData.active_mode === "images") {
    $("readerTextShell").style.display = "none";
    $("readerImagesShell").style.display = "flex";
    if ($("readerLayoutBtn")) $("readerLayoutBtn").style.display = "none";
    if ($("readerSpreadBtn")) $("readerSpreadBtn").style.display = "none";
    renderReaderImages();
  } else {
    $("readerImagesShell").style.display = "none";
    $("readerTextShell").style.display = "grid";
    if ($("readerLayoutBtn")) $("readerLayoutBtn").style.display = "inline-flex";
    renderReaderChapters(false);
  }
}

function renderReaderCoverDialog() {
  if (!previewData) return;
  const image = $("readerCoverImage");
  const url = previewData.cover_url || "";
  $("readerCoverMetadata").textContent = `${previewData.title || previewData.book_id} · ${previewData.author || "Chưa rõ tác giả"} · Dùng chung cho các phiên bản`;
  $("readerCoverError").style.display = "none";
  $("readerCoverRetryBtn").style.display = "none";
  $("readerCoverEmpty").style.display = url ? "none" : "grid";
  $("readerCoverLoading").style.display = url ? "grid" : "none";
  image.style.display = "none";
  image.onload = () => {
    $("readerCoverLoading").style.display = "none";
    $("readerCoverEmpty").style.display = "none";
    image.style.display = "block";
  };
  image.onerror = () => {
    $("readerCoverLoading").style.display = "none";
    image.style.display = "none";
    $("readerCoverEmpty").style.display = "grid";
    $("readerCoverError").textContent = "Không tải được ảnh bìa. Hãy chọn ảnh khác hoặc thử tải lại.";
    $("readerCoverError").style.display = "block";
    $("readerCoverRetryBtn").style.display = "inline-flex";
  };
  if (url) {
    image.src = url + (url.includes("?") ? "&" : "?") + "v=" + Date.now();
  } else {
    image.removeAttribute("src");
  }
}

function openReaderCoverDialog() {
  $("readerCoverDialog").style.display = "grid";
  renderReaderCoverDialog();
}

function closeReaderCoverDialog() {
  $("readerCoverDialog").style.display = "none";
}

async function uploadReaderCover(file) {
  if (!file || !currentBookId) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const result = await api(`/api/books/${encodeURIComponent(currentBookId)}/cover`, {
      method: "POST",
      body: form
    });
    previewData.cover_url = result.cover_url;
    renderReaderCoverDialog();
  } catch (err) {
    $("readerCoverError").textContent = err.message;
    $("readerCoverError").style.display = "block";
  } finally {
    $("readerCoverFile").value = "";
  }
}

function renderReaderChapters(goToLastPage = false) {
  const chapters = previewData.chapters || [];
  const tocEl = $("readerTocSidebar");
  const pageEl = $("readerPageContent");
  pageEl.style.fontSize = `${readerFontSize}px`;

  if (!chapters.length) {
    $("readerTextShell").classList.add("no-toc");
    tocEl.style.display = "none";
    pageEl.innerHTML = `<p class="muted-text">Chưa có nội dung chữ để hiển thị.</p>`;
    readerPageIdx = 0;
    readerTotalPages = 1;
    layoutReaderPages(false);
    return;
  }

  if (readerChapterIdx >= chapters.length) {
    readerChapterIdx = 0;
    readerPageIdx = 0;
  }

  if (chapters.length > 1 && $("readerTocToggleBtn").getAttribute("aria-pressed") === "true") {
    $("readerTextShell").classList.remove("no-toc");
    tocEl.style.display = "flex";
    tocEl.innerHTML = chapters
      .map(
        (ch, i) =>
          `<button type="button" class="toc-item ${i === readerChapterIdx ? "active" : ""}" data-idx="${i}">${escapeHtml(ch.title)}</button>`
      )
      .join("");
    tocEl.querySelectorAll(".toc-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        readerChapterIdx = Number(btn.dataset.idx);
        readerPageIdx = 0;
        renderReaderChapters(false);
      });
    });
  } else {
    $("readerTextShell").classList.add("no-toc");
    tocEl.style.display = "none";
  }

  const ch = chapters[readerChapterIdx];
  const html = (ch.blocks || [])
    .map((blk) => {
      if (blk.type === "heading") {
        const tag = blk.level >= 1 && blk.level <= 3 ? `h${blk.level}` : "h2";
        return `<${tag}>${escapeHtml(blk.text)}</${tag}>`;
      }
      if (blk.type === "illustration" && blk.image_url) {
        const cap = blk.text ? `<figcaption>${escapeHtml(blk.text)}</figcaption>` : "";
        return `<figure><img src="${blk.image_url}" alt="${escapeHtml(blk.text)}" />${cap}</figure>`;
      }
      if (blk.type === "table" && blk.table_rows?.length) {
        const cap = blk.text ? `<p><strong>${escapeHtml(blk.text)}</strong></p>` : "";
        const rows = blk.table_rows
          .map((row, rIdx) => {
            const cell = rIdx === 0 && blk.table_rows.length > 1 ? "th" : "td";
            return `<tr>${row.map((c) => `<${cell}>${escapeHtml(c)}</${cell}>`).join("")}</tr>`;
          })
          .join("");
        return `${cap}<table>${rows}</table>`;
      }
      return `<p>${escapeHtml(blk.text)}</p>`;
    })
    .join("");

  pageEl.innerHTML = html || `<p class="muted-text">Chương này chưa có đoạn văn nào.</p>`;
  pageEl.querySelectorAll("img").forEach((img) => {
    img.addEventListener("load", () => layoutReaderPages(false), { once: true });
  });

  if ($("readerPageViewport")) {
    $("readerPageViewport").scrollTop = 0;
  }
  requestAnimationFrame(() => layoutReaderPages(goToLastPage));
}

function layoutReaderPages(goToLastPage = false) {
  const viewport = $("readerPageViewport");
  const inner = $("readerPageViewportInner");
  const pageEl = $("readerPageContent");
  const layoutBtn = $("readerLayoutBtn");
  const spreadBtn = $("readerSpreadBtn");
  const navBar = $("readerPageNav");
  if (!viewport || !inner || !pageEl) return;

  const isHoriz = readerLayout === "horizontal";
  viewport.classList.toggle("reader-viewport--horizontal", isHoriz);
  viewport.classList.toggle("reader-viewport--vertical", !isHoriz);
  pageEl.classList.toggle("reader-page--horizontal", isHoriz);

  if (layoutBtn) {
    setActionButton(
      layoutBtn,
      isHoriz ? "Đọc ngang (bấm để đổi Cuộn dọc)" : "Cuộn dọc (bấm để đổi Đọc ngang)",
      isHoriz ? "openBook" : "scroll",
      { active: !isHoriz }
    );
  }
  if (spreadBtn) {
    spreadBtn.style.display = isHoriz ? "inline-flex" : "none";
    setActionButton(
      spreadBtn,
      readerSpreadCols === 2 ? "Đang hiện 2 trang (bấm để đổi 1 trang)" : "Đang hiện 1 trang (bấm để đổi 2 trang)",
      "columns",
      { active: readerSpreadCols === 2 }
    );
  }
  if (navBar) {
    navBar.style.display = isHoriz ? "flex" : "none";
  }

  if (!isHoriz) {
    pageEl.style.width = "";
    pageEl.style.columnWidth = "";
    pageEl.style.columnGap = "";
    pageEl.style.columnRule = "";
    pageEl.style.transform = "";
    return;
  }

  const innerW = inner.clientWidth;
  if (innerW <= 0) return;

  const cols = readerSpreadCols === 2 && innerW >= 640 ? 2 : 1;
  const gap = cols === 2 ? 44 : 32;
  const colW = cols === 2 ? Math.floor((innerW - gap) / 2) : innerW;

  pageEl.style.width = `${cols === 2 ? colW * 2 + gap : colW}px`;
  pageEl.style.columnWidth = `${colW}px`;
  pageEl.style.columnGap = `${gap}px`;
  pageEl.style.columnRule = cols === 2 ? "1px solid #e2e8f0" : "none";

  readerStridePx = cols * (colW + gap);
  const totalCols = Math.max(1, Math.round((pageEl.scrollWidth + gap) / (colW + gap)));
  readerTotalPages = Math.max(1, Math.ceil(totalCols / cols));

  if (goToLastPage) {
    readerPageIdx = readerTotalPages - 1;
  } else {
    readerPageIdx = Math.max(0, Math.min(readerPageIdx, readerTotalPages - 1));
  }
  applyReaderPageOffset();
}

function applyReaderPageOffset() {
  const pageEl = $("readerPageContent");
  const chapters = previewData?.chapters || [];
  const chTitle = chapters[readerChapterIdx]?.title || "";
  if (pageEl && readerLayout === "horizontal") {
    pageEl.style.transform = `translateX(-${readerPageIdx * readerStridePx}px)`;
  }

  const ind = $("readerPageIndicator");
  if (ind) {
    const chShort = chTitle.length > 34 ? `${chTitle.slice(0, 34)}…` : chTitle;
    ind.textContent = chShort
      ? `Trang ${readerPageIdx + 1} / ${readerTotalPages} · ${chShort}`
      : `Trang ${readerPageIdx + 1} / ${readerTotalPages}`;
  }
  const fill = $("readerPageProgressFill");
  if (fill) {
    const pct = Math.round(((readerPageIdx + 1) / Math.max(1, readerTotalPages)) * 100);
    fill.style.width = `${pct}%`;
  }

  const atFirst = readerChapterIdx === 0 && readerPageIdx === 0;
  const atLast = readerChapterIdx >= chapters.length - 1 && readerPageIdx >= readerTotalPages - 1;
  if ($("readerPrevPageBtn")) $("readerPrevPageBtn").disabled = atFirst;
  if ($("readerTapPrev")) $("readerTapPrev").disabled = atFirst;
  if ($("readerNextPageBtn")) $("readerNextPageBtn").disabled = atLast;
  if ($("readerTapNext")) $("readerTapNext").disabled = atLast;
}

function turnReaderPage(delta) {
  if (readerLayout !== "horizontal") return;
  const chapters = previewData?.chapters || [];
  if (!chapters.length) return;
  if (delta > 0) {
    if (readerPageIdx + 1 < readerTotalPages) {
      readerPageIdx += 1;
      applyReaderPageOffset();
    } else if (readerChapterIdx + 1 < chapters.length) {
      readerChapterIdx += 1;
      readerPageIdx = 0;
      renderReaderChapters(false);
    }
  } else if (delta < 0) {
    if (readerPageIdx > 0) {
      readerPageIdx -= 1;
      applyReaderPageOffset();
    } else if (readerChapterIdx > 0) {
      readerChapterIdx -= 1;
      renderReaderChapters(true);
    }
  }
}

function renderReaderImages() {
  const pages = previewData.pages || [];
  if (!pages.length) return;
  if (readerImgIdx >= pages.length) readerImgIdx = pages.length - 1;
  if (readerImgIdx < 0) readerImgIdx = 0;

  const pname = pages[readerImgIdx];
  const baseUrl = `/api/books/${encodeURIComponent(previewData.book_id)}/pages/`;
  $("readerMainImg").src = `${baseUrl}${encodeURIComponent(pname)}`;

  const sel = $("imgPageSelect");
  sel.innerHTML = pages
    .map((p, i) => `<option value="${i}" ${i === readerImgIdx ? "selected" : ""}>Trang ${i + 1} / ${pages.length}</option>`)
    .join("");

  const strip = $("readerThumbStrip");
  strip.innerHTML = pages
    .map(
      (p, i) => `
      <div class="thumb-chip ${i === readerImgIdx ? "active" : ""}" data-idx="${i}">
        <img loading="lazy" src="${baseUrl}${encodeURIComponent(p)}" alt="${escapeHtml(p)}" />
        <span>${i + 1}</span>
      </div>`
    )
    .join("");

  strip.querySelectorAll(".thumb-chip").forEach((el) => {
    el.addEventListener("click", () => {
      readerImgIdx = Number(el.dataset.idx);
      renderReaderImages();
    });
  });
}

/* ================= EVENT LISTENERS ================= */
$("themeToggleBtn").addEventListener("click", () => {
  const currentTheme = document.documentElement.dataset.theme;
  applyAppTheme(currentTheme === "dark" ? "light" : "dark", true);
});

$("navNewBookBtn").addEventListener("click", () => switchView("new"));
$("toggleManualAsinBtn")?.addEventListener("click", () => {
  const row = $("manualAsinRow");
  if (!row) return;
  row.hidden = !row.hidden;
  $("toggleManualAsinBtn").setAttribute("aria-expanded", String(!row.hidden));
  if (!row.hidden) $("autoKindleInput")?.focus();
});

$("shelfSearchInput")?.addEventListener("input", (event) => {
  shelfSearchQuery = event.currentTarget.value || "";
  renderAmazonShelf();
});

document.querySelectorAll(".shelf-filter-pill").forEach((pill) => {
  pill.addEventListener("click", () => {
    shelfStatusFilter = pill.dataset.filter || "all";
    renderAmazonShelf();
  });
});

$("shelfShowExtrasCheck")?.addEventListener("change", (event) => {
  shelfShowExtras = Boolean(event.currentTarget.checked);
  renderAmazonShelf();
});

$("shelfSelectVisibleBtn")?.addEventListener("click", () => {
  for (const b of getFilteredShelfBooks()) {
    if (b.asin) selectedShelfAsins.add(String(b.asin).toUpperCase());
  }
  syncShelfSelectionUI();
  syncNewBookWorkflowUI();
});

$("shelfClearSelectionBtn")?.addEventListener("click", () => {
  selectedShelfAsins.clear();
  syncShelfSelectionUI();
  syncNewBookWorkflowUI();
});

$("amazonShelfList")?.addEventListener("click", (event) => {
  const openBtn = event.target.closest(".shelf-open-local-btn");
  if (openBtn) {
    event.stopPropagation();
    const bookId = openBtn.dataset.bookId;
    if (bookId) selectBook(bookId);
    return;
  }
  const card = event.target.closest(".shelf-book-card");
  if (!card) return;
  const asin = String(card.dataset.asin || "").toUpperCase();
  if (!asin) return;
  if (event.target.matches(".shelf-book-check")) {
    if (event.target.checked) selectedShelfAsins.add(asin);
    else selectedShelfAsins.delete(asin);
  } else {
    if (selectedShelfAsins.has(asin)) selectedShelfAsins.delete(asin);
    else selectedShelfAsins.add(asin);
  }
  syncShelfSelectionUI();
  syncNewBookWorkflowUI();
});

$("shelfEmptyLoginBtn")?.addEventListener("click", () =>
  triggerAmazonLogin("read.amazon.co.jp")
);
$("shelfEmptySyncBtn")?.addEventListener("click", () =>
  $("amazonLibraryBtn")?.click()
);

$("batchQueueResumeBtn")?.addEventListener("click", async () => {
  if (isAmazonLoginBusy()) return;
  let overrideQuota = false;
  if (
    batchQueueState?.status === "paused_quota" &&
    !batchQueueState?.quota_ready_to_resume
  ) {
    const todayCount = Number(batchQueueState?.today_captured_books?.count || 0);
    const limit = Number(batchQueueState?.safe_daily_limit || 3);
    const ok = confirm(
      `Hôm nay bạn đã tải ${todayCount}/${limit} cuốn ở chế độ 🛡️ An toàn.\n` +
        `Bạn có muốn tiếp tục chạy vượt hạn mức hôm nay không? (Bấm Hủy để chờ sang ngày mới).`
    );
    if (!ok) return;
    overrideQuota = true;
  }
  try {
    batchQueueState = await api("/api/batch-queue/resume", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ override_daily_quota: overrideQuota })
    });
    renderBatchQueue();
    renderAmazonShelf();
  } catch (err) {
    alert(err.message);
  }
});

$("batchQueueLoginBtn")?.addEventListener("click", () =>
  triggerAmazonLogin("read.amazon.co.jp")
);

$("batchQueueStopBtn")?.addEventListener("click", async () => {
  try {
    batchQueueState = await api("/api/batch-queue/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cancel_remaining: false })
    });
    renderBatchQueue();
    renderAmazonShelf();
  } catch (err) {
    alert(err.message);
  }
});

$("batchQueueClearBtn")?.addEventListener("click", async () => {
  try {
    batchQueueState = await api("/api/batch-queue/clear-finished", {
      method: "POST"
    });
    renderBatchQueue();
    renderAmazonShelf();
  } catch (err) {
    alert(err.message);
  }
});

$("batchQueueList")?.addEventListener("click", async (event) => {
  const openBtn = event.target.closest(".batch-item-open-btn");
  if (openBtn) {
    const bookId = openBtn.dataset.bookId;
    if (bookId) selectBook(bookId);
    return;
  }
  const removeBtn = event.target.closest(".batch-item-remove-btn");
  if (removeBtn) {
    const itemId = removeBtn.dataset.itemId;
    if (!itemId) return;
    try {
      batchQueueState = await api(`/api/batch-queue/items/${encodeURIComponent(itemId)}`, {
        method: "DELETE"
      });
      renderBatchQueue();
      renderAmazonShelf();
    } catch (err) {
      alert(err.message);
    }
  }
});

document.querySelectorAll(".tr-opt-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    translateImmediately = btn.dataset.translate === "yes";
    syncNewBookWorkflowUI();
  });
});

document.querySelectorAll(".lang-pill").forEach((pill) => {
  pill.addEventListener("click", () => {
    if (pill.disabled) return;
    selectedTargetLang = pill.dataset.lang || "vi";
    syncNewBookWorkflowUI();
  });
});

$("autoKindleInput").addEventListener("input", syncNewBookWorkflowUI);

document.querySelectorAll(".speed-pill").forEach((btn) => {
  btn.addEventListener("click", () => {
    selectedSpeedProfile = btn.dataset.speed || "safe";
    syncSpeedProfileUI();
    api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ capture_speed: selectedSpeedProfile })
    }).catch(() => {});
  });
});

$("autoProviderSelect").addEventListener("change", updateMissingAiBanner);
$("autoProviderSelect").addEventListener("change", () => {
  const provider = $("autoProviderSelect").value;
  persistSettingsPreference({ provider }).catch(() => {
    $("autoTranslationModelStatus").textContent = "Không lưu được lựa chọn provider.";
  });
  loadAutoTranslationModel();
});
$("autoTranslationModel").addEventListener("change", (event) => {
  saveTranslationModelPreference(
    $("autoProviderSelect").value,
    event.currentTarget.value,
    $("autoTranslationModelStatus")
  );
});
$("refreshAutoTranslationModelsBtn").addEventListener("click", () => {
  loadAutoTranslationModel(true);
});
$("autoTranslationAdvanced").addEventListener("change", syncNewBookWorkflowUI);
$("detailProviderSelect").addEventListener("change", () => {
  const provider = $("detailProviderSelect").value;
  persistSettingsPreference({ translation_provider: provider }).catch(() => {
    if (translationPanelState) {
      translationPanelState.status = "Không lưu được provider đã chọn.";
      syncTranslationPanelControls();
    }
  });
  updateMissingAiBanner();
  if (currentBookDetail) {
    if (translationPanelState && !translationPanelState.busy) {
      translationPanelState.model = getConfiguredTranslationModel(provider);
      invalidateTranslationPreview();
    }
    renderEditionsMatrix(
      currentBookDetail,
      currentBookDetail.latest_job?.status === "running"
    );
    if (translationPanelState && !translationPanelState.busy) loadTranslationPanelModels();
  }
});

async function triggerAmazonLogin(domain) {
  if (isAmazonLoginBusy() || amazonLibraryPending) return;
  amazonLoginPending = true;
  amazonLoginError = "";
  renderAmazonLoginState();
  try {
    const job = await api("/api/amazon/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domain })
    });
    amazonLoginAttemptId = job.job_id;
    if (amazonStatus?.auth_job?.job_id !== job.job_id) {
      amazonStatusRevision++;
      amazonStatus = { ...amazonStatus, auth_job: job };
    }
  } catch (err) {
    amazonLoginError = err.message;
  } finally {
    amazonLoginPending = false;
    renderAmazonLoginState();
    await loadAmazonStatus();
  }
}

$("amazonLoginBtn").addEventListener("click", () =>
  triggerAmazonLogin($("autoDomainSelect").value)
);
$("setLoginAmazonJpBtn").addEventListener("click", () =>
  triggerAmazonLogin("read.amazon.co.jp")
);
$("retryAmazonLoginBtn").addEventListener("click", () => {
  const domain = amazonStatus?.auth_job?.request?.domain;
  if (domain) triggerAmazonLogin(domain);
});

async function stopAmazonLogin() {
  if (amazonStopPending || amazonStatus?.auth_job?.status !== "running") return;
  amazonStopPending = true;
  amazonLoginError = "";
  renderAmazonLoginState();
  try {
    await api("/api/amazon/login/stop", { method: "POST" });
  } catch (err) {
    amazonLoginError = err.message;
  } finally {
    await loadAmazonStatus();
    amazonStopPending = false;
    renderAmazonLoginState();
  }
}

$("stopAmazonLoginBtn").addEventListener("click", stopAmazonLogin);
$("setStopAmazonLoginBtn").addEventListener("click", stopAmazonLogin);

$("stopBrowserSessionBtn").addEventListener("click", async () => {
  const btn = $("stopBrowserSessionBtn");
  btn.disabled = true;
  setActionButton(btn, "Đang gửi yêu cầu dừng…", "stop", { spinning: true });
  try {
    await api("/api/kindle-browser/stop", { method: "POST" });
    await loadAmazonStatus();
  } catch (err) {
    btn.disabled = false;
    setActionButton(btn, "Dừng phiên Kindle", "stop", { spinning: false });
    alert(err.message);
  }
});

$("amazonLibraryBtn").addEventListener("click", async () => {
  if (isAmazonLoginBusy() || amazonLibraryPending) return;
  const domain = $("autoDomainSelect").value;
  const headless = Boolean($("autoHeadlessCheck")?.checked);
  const btn = $("amazonLibraryBtn");
  amazonLibraryPending = true;
  renderAmazonLoginState();
  setActionButton(btn, "Đang làm mới tủ sách…", "refresh", { spinning: true });
  try {
    const job = await api("/api/amazon/library", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domain, headless })
    });
    const finalJob = await waitForJobUpdates(job, (current) => {
      if (current?.status === "running") {
        setActionButton(btn, "Đang làm mới tủ sách…", "refresh", { spinning: true });
        $("autoLoginHint").textContent = current.message || "Đang quét thư viện Kindle…";
      }
    });
    if (finalJob?.status === "failed") {
      throw new Error(finalJob.error || finalJob.message || "Không quét được thư viện Kindle.");
    }
    amazonLoginRequired = false;
    await loadAmazonStatus();
    if (finalJob?.status === "stopped") {
      $("autoLoginHint").textContent = finalJob.message || "Đã dừng quét thư viện Kindle.";
      return;
    }
    const foundBooks = amazonStatus?.library?.books || [];
    renderAmazonShelf();
    $("autoLoginHint").textContent = `Đã đồng bộ ${foundBooks.length} sách trên ${domain}.`;
  } catch (err) {
    if (isAmazonSessionError(err.message)) {
      amazonLoginRequired = true;
      renderAmazonLoginState();
      renderAmazonShelf();
    }
    $("autoLoginHint").textContent = err.message;
  } finally {
    amazonLibraryPending = false;
    setActionButton(btn, "Làm mới tủ sách", "refresh", { spinning: false });
    renderAmazonLoginState();
  }
});

$("autoRunBtn").addEventListener("click", async () => {
  if (isAmazonLoginBusy()) return;

  const prov = $("autoProviderSelect").value;
  const captureOnly = !isProviderReady(prov);
  const mode = translateImmediately ? "translated" : "original";
  const targetLang = selectedTargetLang || "vi";
  const sharedPayload = {
    domain: $("autoDomainSelect").value,
    direction: $("autoDirectionSelect").value,
    mode,
    target_lang: targetLang,
    provider: prov,
    translate_model: $("autoTranslationAdvanced").checked
      ? $("autoTranslationModel").value || null
      : null,
    translation_style: $("autoTranslationAdvanced").checked
      ? $("autoTranslationStyle").value
      : getDefaultTranslationStyle(),
    translation_notes: $("autoTranslationAdvanced").checked
      ? ($("autoTranslationNotes")?.value || "")
      : "",
    max_pages: Number($("autoMaxPages").value) || 1000,
    speed_profile: selectedSpeedProfile,
    headless: Boolean($("autoHeadlessCheck")?.checked),
    capture_only: captureOnly
  };

  if (selectedShelfAsins.size > 0) {
    const libBooks = amazonStatus?.library?.books || [];
    const byAsin = new Map(
      libBooks.map((b) => [String(b.asin || "").toUpperCase(), b])
    );
    const chosenBooks = Array.from(selectedShelfAsins).map((asin) => {
      const info = byAsin.get(asin) || {};
      return {
        asin,
        title: info.title || asin,
        author: info.author || "",
        cover_url: info.cover_url || "",
        domain: info.domain || sharedPayload.domain
      };
    });

    if (
      chosenBooks.length === 1 &&
      $("autoTranslationAdvanced").checked &&
      $("autoTranslationPreview").checked
    ) {
      const only = chosenBooks[0];
      if (!confirmDailySafetyIfNeeded(only.asin)) return;
      try {
        const res = await api("/api/autopilot/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ...sharedPayload,
            kindle_input: `https://${only.domain}/?asin=${only.asin}`,
            translation_preview_first: true
          })
        });
        selectedShelfAsins.clear();
        currentBookId = res.book_id;
        switchView("detail");
        await loadBooks(true);
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    try {
      batchQueueState = await api("/api/batch-queue/enqueue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...sharedPayload,
          books: chosenBooks
        })
      });
      selectedShelfAsins.clear();
      syncNewBookWorkflowUI();
      renderBatchQueue();
      renderAmazonShelf();
      await loadAmazonStatus();
      await loadBooks(true);
      $("batchQueueCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      alert(err.message);
    }
    return;
  }

  const kindleInput = $("autoKindleInput").value.trim();
  if (!kindleInput) {
    alert("Hãy tick chọn ít nhất 1 cuốn sách từ tủ Amazon, hoặc bấm '🔗 Dán link / ASIN' để nhập thủ công.");
    if ($("manualAsinRow")) $("manualAsinRow").hidden = false;
    $("autoKindleInput").focus();
    return;
  }
  if (!confirmDailySafetyIfNeeded(kindleInput)) return;

  try {
    const res = await api("/api/autopilot/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...sharedPayload,
        kindle_input: kindleInput,
        translation_preview_first:
          $("autoTranslationAdvanced").checked && $("autoTranslationPreview").checked
      })
    });
    currentBookId = res.book_id;
    switchView("detail");
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

// Detail Header Actions
$("editMetaToggleBtn").addEventListener("click", () => {
  $("detailTitleDisplay").style.display = "none";
  $("detailMetaEdit").style.display = "flex";
});
$("cancelEditMetaBtn").addEventListener("click", () => {
  $("detailMetaEdit").style.display = "none";
  $("detailTitleDisplay").style.display = "block";
});
$("saveMetaBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: $("editBookTitle").value.trim(),
        author: $("editBookAuthor").value.trim(),
        reading_direction: $("editBookDirection").value
      })
    });
    $("detailMetaEdit").style.display = "none";
    $("detailTitleDisplay").style.display = "block";
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

$("deleteBookBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  if (!confirm("Bạn có chắc muốn xóa toàn bộ dữ liệu của cuốn sách này?")) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}`, { method: "DELETE" });
    switchView("new");
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

$("openReaderBtn").addEventListener("click", () => openReader("auto"));
$("livePreviewWhileRunningBtn").addEventListener("click", () => openReader("auto"));
$("partialViewImagesBtn").addEventListener("click", () => openReader("images"));
$("forceCreateEpubBtn").addEventListener("click", async () => {
  if (!currentBookId || !currentBookDetail) return;
  const missing = (currentBookDetail.capture_missing_sections || []).join("\n• ");
  const message = [
    "Moneta chưa đối chiếu được các mục này với tiêu đề OCR:",
    missing ? `• ${missing}` : "• Chưa xác định được tiêu đề chương",
    "",
    "Tạo EPUB từ nội dung hiện có? EPUB sẽ giữ cảnh báo chưa xác minh mục lục."
  ].join("\n");
  if (!confirm(message)) return;
  const button = $("forceCreateEpubBtn");
  button.disabled = true;
  try {
    const job = await api(`/api/books/${encodeURIComponent(currentBookId)}/force-create-epub`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm_incomplete: true })
    });
    await waitForJob(job.job_id, $("partialDescription"));
    await refreshCurrentBook();
    alert("Đã tạo EPUB. Mục lục vẫn được đánh dấu chưa xác minh.");
  } catch (err) {
    alert(err.message);
  } finally {
    button.disabled = false;
  }
});
$("retryDetailLoadBtn").addEventListener("click", async () => {
  const button = $("retryDetailLoadBtn");
  button.disabled = true;
  try {
    await refreshCurrentBook();
  } catch (_) {
    // The detail error panel already shows the connection failure and retry action.
  } finally {
    button.disabled = false;
  }
});
$("reviewTranslationPreviewBtn").addEventListener("click", async () => {
  const job = currentBookDetail?.latest_job;
  const preview = job?.result?.translation_preview;
  if (!preview) return;
  $("detailProviderSelect").value = preview.provider;
  updateMissingAiBanner();
  renderEditionsMatrix(currentBookDetail, currentBookDetail.latest_job?.status === "running");
  await openTranslationPanel(
    currentBookDetail.latest_job.request?.target_lang || "vi",
    false,
    { preview, translationId: job.result.translation_id },
    currentBookDetail.latest_job.request?.source_version_id || null
  );
});

function buildCaptureRetryRequest(book) {
  const saved = book.last_autopilot_request || {};
  const provider = saved.provider || $("detailProviderSelect").value;
  return {
    kindle_input: saved.kindle_input || book.asin,
    domain: saved.domain || book.domain || "read.amazon.co.jp",
    direction: saved.direction || "auto",
    mode: saved.mode || "original",
    target_lang: saved.target_lang || "vi",
    provider,
    max_pages: Number(saved.max_pages) || 1000,
    delay: Number(saved.delay) || 0.8,
    speed_profile: saved.speed_profile || selectedSpeedProfile,
    headless: saved.headless ?? false,
    resume: book.page_count > 0,
    capture_only: Boolean(saved.capture_only) || !isProviderReady(provider)
  };
}

$("resumeCaptureBtn").addEventListener("click", async () => {
  const b = currentBookDetail;
  if (!b || (b.asin && (isAmazonLoginBusy() || amazonStatus?.browser_session?.active))) return;
  try {
    if (b.asin) {
      await api("/api/autopilot/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildCaptureRetryRequest(b))
      });
    } else {
      await api(`/api/books/${encodeURIComponent(b.book_id)}/mac-capture`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          direction: b.reading_direction || "left",
          resume: true
        })
      });
    }
    await refreshCurrentBook();
    const res = await api("/api/books");
    books = res.books || [];
    renderSidebar();
  } catch (err) {
    alert(err.message);
  }
});

$("resumeJobBtn").addEventListener("click", async () => {
  const job = currentBookDetail?.latest_job;
  if (!currentBookId || !job?.request) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/process`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...job.request, force_ocr: false, force_translate: false })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
});

$("stopJobBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  await api(`/api/books/${encodeURIComponent(currentBookId)}/stop`, { method: "POST" });
  await refreshCurrentBook();
});

$("floatingJobJumpBtn")?.addEventListener("click", () => {
  if (!activeFloatingJobBookId) return;
  if (activeFloatingJobBookId === "__amazon_library__") {
    switchView("new");
    $("amazonShelfSection")?.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  selectBook(activeFloatingJobBookId);
});

$("floatingJobStopBtn")?.addEventListener("click", async () => {
  if (!activeFloatingJobBookId || activeFloatingJobBookId === "__amazon_library__") return;
  const targetId = activeFloatingJobBookId;
  const btn = $("floatingJobStopBtn");
  btn.disabled = true;
  setActionButton(btn, "Đang dừng", "stop", { spinning: true });
  try {
    await api(`/api/books/${encodeURIComponent(targetId)}/stop`, { method: "POST" });
    if (currentBookId === targetId) {
      await refreshCurrentBook();
    } else {
      await loadBooks(true);
    }
  } catch (err) {
    alert(err.message);
    renderFloatingJobBar();
  }
});

function bindModalBackdropClose(modalEl, onClose) {
  if (!modalEl || typeof onClose !== "function") return;
  let pressedOnBackdrop = false;
  modalEl.addEventListener("mousedown", (event) => {
    pressedOnBackdrop = event.target === modalEl;
  });
  modalEl.addEventListener("click", (event) => {
    if (event.target === modalEl && (pressedOnBackdrop || event.detail === 0)) {
      onClose();
    }
    pressedOnBackdrop = false;
  });
}

function openNewBookModal() {
  const modal = $("newBookModal");
  if (!modal) return;
  $("newBookTitle").value = "";
  $("newBookAuthor").value = "";
  modal.style.display = "flex";
  modal.setAttribute("aria-hidden", "false");
  $("newBookTitle")?.focus({ preventScroll: true });
}

function closeNewBookModal() {
  const modal = $("newBookModal");
  if (!modal || modal.style.display === "none") return;
  modal.style.display = "none";
  modal.setAttribute("aria-hidden", "true");
}

// Manual Mac / Upload
$("createManualMacBtn").addEventListener("click", openNewBookModal);
$("cancelNewBookBtn").addEventListener("click", closeNewBookModal);
bindModalBackdropClose($("newBookModal"), closeNewBookModal);
$("confirmNewBookBtn").addEventListener("click", async () => {
  const title = $("newBookTitle").value.trim() || "Sách Kindle mới";
  const author = $("newBookAuthor").value.trim() || "Unknown";
  const reading_direction = $("newBookDirection").value;
  try {
    const created = await api("/api/books", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, author, reading_direction, source_type: "mac" })
    });
    closeNewBookModal();
    await selectBook(created.book_id);
    $("manualCaptureDetails").open = true;
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

async function triggerMacCapture(maxPagesOverride = null) {
  if (!currentBookId) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/mac-capture`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        direction: currentBookDetail?.reading_direction || "left",
        max_pages: maxPagesOverride || Number($("macMaxPages").value) || 1000,
        delay: Number($("macDelay").value) || 1.2,
        same_limit: 3,
        display: Number($("macDisplay").value) || 1,
        countdown: 5,
        resume: $("macResume").checked
      })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}
$("macQuickTestBtn").addEventListener("click", () => triggerMacCapture(5));
$("macStartBtn").addEventListener("click", () => triggerMacCapture(null));

$("uploadBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  const files = $("uploadInput").files;
  if (!files || !files.length) {
    alert("Hãy chọn ít nhất 1 file ảnh.");
    return;
  }
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/upload-pages`, {
      method: "POST",
      body: fd
    });
    $("uploadInput").value = "";
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

// Reader Controls
$("readerBackBtn").addEventListener("click", () => {
  switchView("detail");
  refreshCurrentBook();
});
$("readerCoverBtn").addEventListener("click", openReaderCoverDialog);
$("readerCoverCloseBtn").addEventListener("click", closeReaderCoverDialog);
$("readerCoverRetryBtn").addEventListener("click", renderReaderCoverDialog);
bindModalBackdropClose($("readerCoverDialog"), closeReaderCoverDialog);
$("readerCoverFile").addEventListener("change", (event) => {
  uploadReaderCover(event.target.files?.[0]);
});
document.querySelectorAll(".rmode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    readerMode = btn.dataset.rmode;
    readerTranslationId = "";
    readerChapterIdx = 0;
    readerPageIdx = 0;
    loadPreviewData();
  });
});
$("readerRefreshBtn").addEventListener("click", loadPreviewData);
$("readerTocToggleBtn").addEventListener("click", () => {
  const button = $("readerTocToggleBtn");
  button.setAttribute("aria-pressed", button.getAttribute("aria-pressed") === "true" ? "false" : "true");
  renderReaderChapters(false);
});
$("readerReplaceAllBtn").addEventListener("click", replaceAllInTranslation);
$("readerAuditRepairBtn").addEventListener("click", auditRepairTranslation);
$("readerLayoutBtn").addEventListener("click", () => {
  readerLayout = readerLayout === "horizontal" ? "vertical" : "horizontal";
  readerPageIdx = 0;
  layoutReaderPages(false);
});
$("readerSpreadBtn").addEventListener("click", () => {
  readerSpreadCols = readerSpreadCols === 1 ? 2 : 1;
  readerPageIdx = 0;
  layoutReaderPages(false);
});
$("readerPrevPageBtn").addEventListener("click", () => turnReaderPage(-1));
$("readerNextPageBtn").addEventListener("click", () => turnReaderPage(1));
$("readerTapPrev").addEventListener("click", () => turnReaderPage(-1));
$("readerTapNext").addEventListener("click", () => turnReaderPage(1));

$("readerFontMinusBtn").addEventListener("click", () => {
  readerFontSize = Math.max(12, readerFontSize - 2);
  $("readerPageContent").style.fontSize = `${readerFontSize}px`;
  layoutReaderPages(false);
});
$("readerFontPlusBtn").addEventListener("click", () => {
  readerFontSize = Math.min(26, readerFontSize + 2);
  $("readerPageContent").style.fontSize = `${readerFontSize}px`;
  layoutReaderPages(false);
});

let _readerWheelCooldown = 0;
$("readerPageViewport").addEventListener(
  "wheel",
  (e) => {
    if (readerLayout !== "horizontal" || currentView !== "reader") return;
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY) && Math.abs(e.deltaX) > 18) {
      e.preventDefault();
      const now = Date.now();
      if (now - _readerWheelCooldown < 260) return;
      _readerWheelCooldown = now;
      turnReaderPage(e.deltaX > 0 ? 1 : -1);
    }
  },
  { passive: false }
);

window.addEventListener("resize", () => {
  if (currentView === "reader" && readerLayout === "horizontal" && previewData?.active_mode !== "images") {
    layoutReaderPages(false);
  }
});

document.addEventListener("keydown", (e) => {
  const settingsModal = $("settingsModal");
  if (settingsModal.style.display !== "none") {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeSettingsModal();
      return;
    }
    if (e.key === "Tab") {
      const dialog = settingsModal.querySelector("[role='dialog']");
      const focusable = [...dialog.querySelectorAll(
        "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex='-1'])"
      )].filter((element) => !element.hidden && element.getClientRects().length > 0);
      if (!focusable.length) {
        e.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
        e.preventDefault();
        first.focus();
      }
    }
    return;
  }
  if (e.key === "Escape" && $("newBookModal")?.style.display !== "none") {
    e.preventDefault();
    closeNewBookModal();
    return;
  }
  if (e.key === "Escape" && $("readerCoverDialog").style.display !== "none") {
    closeReaderCoverDialog();
    return;
  }
  if (currentView !== "reader") return;
  const tag = (document.activeElement?.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return;
  if (previewData?.active_mode === "images") {
    if (e.key === "ArrowLeft" && readerImgIdx > 0) {
      readerImgIdx -= 1;
      renderReaderImages();
    } else if (e.key === "ArrowRight" && previewData && readerImgIdx < previewData.pages.length - 1) {
      readerImgIdx += 1;
      renderReaderImages();
    }
    return;
  }
  if (readerLayout !== "horizontal") return;
  if (e.key === "ArrowRight" || e.key === "PageDown") {
    e.preventDefault();
    turnReaderPage(1);
  } else if (e.key === "ArrowLeft" || e.key === "PageUp") {
    e.preventDefault();
    turnReaderPage(-1);
  }
});
$("imgPrevBtn").addEventListener("click", () => {
  if (readerImgIdx > 0) {
    readerImgIdx -= 1;
    renderReaderImages();
  }
});
$("imgNextBtn").addEventListener("click", () => {
  if (previewData && readerImgIdx < previewData.pages.length - 1) {
    readerImgIdx += 1;
    renderReaderImages();
  }
});
$("imgPageSelect").addEventListener("change", () => {
  readerImgIdx = Number($("imgPageSelect").value) || 0;
  renderReaderImages();
});

async function loadSubscriptionModelOptions(provider, select, savedModel, forceRefresh = false, statusElement = null) {
  if (statusElement) statusElement.textContent = "Đang tải danh sách model...";
  try {
    const refresh = forceRefresh ? "&refresh=true" : "";
    const response = await api(
      `/api/providers/models?provider=${encodeURIComponent(provider)}${refresh}`
    );
    const models = response.models || [];
    translationModelCatalog[provider] = models;
    const saved = String(savedModel || "").trim();
    const orderedModels = [...models].sort((left, right) => {
      const leftDefault = left.default === true || left.default === "true";
      const rightDefault = right.default === true || right.default === "true";
      return Number(rightDefault) - Number(leftDefault);
    });
    const visibleModels = orderedModels.slice(0, 10);
    const exists = visibleModels.some((model) => model.id === saved);
    select.replaceChildren();
    if (saved && !exists) {
      const savedModelEntry = models.find((model) => model.id === saved);
      select.add(new Option(
        savedModelEntry
          ? `Model đã lưu · ${savedModelEntry.name}`
          : `Model đã lưu không còn trong danh sách · ${saved}`,
        saved
      ));
    }
    for (const model of visibleModels) {
      select.add(new Option(model.name, model.id));
    }
    const defaultModel = visibleModels.find((model) => model.default === true || model.default === "true")?.id || "";
    select.value = saved || defaultModel || models[0]?.id || "";
    if (statusElement) {
      statusElement.textContent = models.length > 10
        ? `${visibleModels.length} model đầu · ${models.length} model có sẵn`
        : models.length
        ? `${models.length} model có sẵn`
        : "Không có model";
    }
    return models;
  } catch (err) {
    const saved = String(savedModel || "").trim();
    select.replaceChildren(
      new Option(saved ? `Model đã lưu · ${saved}` : "Không tải được model", saved)
    );
    if (statusElement) statusElement.textContent = "Không tải được · bấm Tải lại để thử lại";
    throw err;
  }
}

function getConfiguredTranslationModel(provider) {
  if (provider === "gemini_sub") return settingsData?.gemini_sub_model || "gemini-4-hydrogen-low";
  if (provider === "chatgpt_sub") return settingsData?.chatgpt_sub_model || "";
  if (provider === "openai") return settingsData?.openai_translate_model || "gpt-6-luna";
  return settingsData?.gemini_translate_model || "gemini-3-flash-preview";
}

function translationModelSettingKey(provider) {
  return {
    gemini_sub: "gemini_sub_model",
    chatgpt_sub: "chatgpt_sub_model",
    openai: "openai_translate_model",
    gemini: "gemini_translate_model"
  }[provider];
}

async function persistSettingsPreference(updates) {
  const saved = await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(updates)
  });
  settingsData = { ...settingsData, ...saved };
}

async function saveTranslationModelPreference(provider, model, statusElement = null) {
  const settingKey = translationModelSettingKey(provider);
  if (!settingKey || !model) return;
  if (statusElement) statusElement.textContent = "Đang lưu lựa chọn model...";
  try {
    await persistSettingsPreference({ [settingKey]: model });
    const available = translationModelCatalog[provider]?.length || 0;
    const countStatus = available > 10
      ? `10 model đầu · ${available} model có sẵn`
      : available
      ? `${available} model có sẵn`
      : "";
    if (statusElement) {
      statusElement.textContent = [countStatus, "Đã lưu"].filter(Boolean).join(" · ");
    }
  } catch (_) {
    if (statusElement) statusElement.textContent = "Đã chọn model nhưng không lưu được. Hãy thử lại.";
  }
}

async function loadAutoTranslationModel(forceRefresh = false) {
  const provider = $("autoProviderSelect").value;
  const select = $("autoTranslationModel");
  const status = $("autoTranslationModelStatus");
  const refreshButton = $("refreshAutoTranslationModelsBtn");
  if (provider === "gemini_sub" || provider === "chatgpt_sub") {
    refreshButton.hidden = false;
    refreshButton.disabled = true;
    select.disabled = true;
    try {
      await loadSubscriptionModelOptions(
        provider,
        select,
        getConfiguredTranslationModel(provider),
        forceRefresh,
        status
      );
    } catch (_) {
    } finally {
      refreshButton.disabled = false;
      select.disabled = false;
    }
  } else {
    refreshButton.hidden = true;
    const configured = getConfiguredTranslationModel(provider);
    select.replaceChildren(new Option(configured, configured));
    status.textContent = "Đang dùng model đã cài đặt.";
  }
}

async function waitForJob(jobId, progressElement) {
  while (true) {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    progressElement.hidden = false;
    progressElement.textContent = job.message || "Đang xử lý...";
    if (job.status === "running") continue;
    if (job.status !== "completed") {
      throw new Error(job.error || job.message || "Tiến trình thất bại.");
    }
    return job;
  }
}

async function triggerSimpleTranslation(targetLang, forceTranslate = false, sourceVersionId = null) {
  if (!currentBookId) return;
  if (forceTranslate && !confirm("Dịch lại từ đầu? Quá trình sẽ dùng token cho toàn bộ sách.")) return;
  const provider = $("detailProviderSelect").value;
  if (!isProviderReady(provider)) {
    updateMissingAiBanner();
    alert("Vui lòng đăng nhập Gemini / ChatGPT hoặc nhập API Key trước.");
    return;
  }
  try {
    await api("/api/books/" + encodeURIComponent(currentBookId) + "/translations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_lang: targetLang,
        provider,
        translate_model: null,
        translation_style: currentBookDetail?.translation_style || getDefaultTranslationStyle(),
        translation_notes: currentBookDetail?.translation_notes || "",
        force_translate: forceTranslate,
        source_version_id: sourceVersionId
      })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}

function renderTranslationPanel(state) {
  const provider = $("detailProviderSelect").value;
  const configured = getConfiguredTranslationModel(provider);
  const models = translationModelCatalog[provider] || [];
  const orderedModels = [...models].sort((left, right) => {
    const leftDefault = left.default === true || left.default === "true";
    const rightDefault = right.default === true || right.default === "true";
    return Number(rightDefault) - Number(leftDefault);
  });
  const visibleModels = orderedModels.slice(0, 10);
  const selectedModel = state.model || configured || "";
  const options = [];
  if (selectedModel && !visibleModels.some((model) => model.id === selectedModel)) {
    const savedModel = models.find((model) => model.id === selectedModel);
    const label = savedModel ? `Model đã lưu · ${savedModel.name}` : selectedModel;
    options.push("<option value=\"" + escapeHtml(selectedModel) + "\" selected>" + escapeHtml(label) + "</option>");
  }
  for (const model of visibleModels) {
    options.push("<option value=\"" + escapeHtml(model.id) + "\" " +
      (model.id === selectedModel ? "selected" : "") + ">" + escapeHtml(model.name) + "</option>");
  }
  if (!options.length) {
    options.push("<option value=\"" + escapeHtml(configured) + "\" selected>" +
      escapeHtml(configured || "Mặc định của provider") + "</option>");
  }
  const language = LANG_META[state.targetLang]?.label || state.targetLang;
  const canRefreshModels = provider === "gemini_sub" || provider === "chatgpt_sub";
  const startActionLabel = state.hasPreview ? "Dịch cả sách" :
    state.previewFirst ? "Dịch thử" : state.force ? "Dịch lại" : "Dịch";
  const startActionIcon = state.hasPreview || !state.previewFirst
    ? APP_ICONS.sparkles
    : APP_ICONS.eye;
  return "<section class=\"translation-panel\" aria-label=\"Cài đặt dịch nâng cao\">" +
    "<div class=\"translation-panel-head\"><div><strong>Cài đặt dịch · " + escapeHtml(language) +
    "</strong><p class=\"muted-text\">Chọn model, phong cách và ghi chú riêng cho cuốn sách; có thể dịch thử trước khi dịch toàn bộ.</p></div>" +
    "<button type=\"button\" class=\"btn btn-secondary btn-sm\" data-icon-btn data-translation-action=\"close\" " +
    "aria-label=\"Thu gọn\" data-tooltip=\"Thu gọn\" " +
    (state.busy ? "disabled" : "") + ">" + APP_ICONS.close + "</button></div>" +
    "<div class=\"translation-panel-fields\"><div class=\"translation-model-field\"><label for=\"translationModel\">Model dịch</label>" +
    "<select id=\"translationModel\" " + (state.loadingModels ? "disabled" : "") + ">" +
    options.join("") + "</select><div class=\"translation-model-footer\"><small id=\"translationModelStatus\" role=\"status\">" +
    escapeHtml(state.modelStatus || "") + "</small>" +
    (canRefreshModels ? "<button id=\"refreshTranslationModelsBtn\" type=\"button\" class=\"btn btn-secondary btn-sm\" data-icon-btn " +
      "aria-label=\"Tải lại danh sách model\" data-tooltip=\"Tải lại danh sách model\" " + (state.loadingModels ? "disabled" : "") + ">" + APP_ICONS.refresh + "</button>" : "") +
    "</div></div><label>Phong cách<span class=\"translation-style-select-row\"><select id=\"translationStyle\">" +
    renderStyleSelectOptionsHtml(state.style || getDefaultTranslationStyle(), true) +
    "</select><button id=\"manageStylesFromPanelBtn\" type=\"button\" class=\"btn btn-secondary btn-sm\" data-icon-btn data-tooltip=\"Quản lý phong cách trong Cài đặt\" aria-label=\"Quản lý phong cách trong Cài đặt\">" + APP_ICONS.sliders + "</button></span></label>" +
    "<label class=\"translation-advanced-check\"><input id=\"translationPreviewFirst\" " +
    "type=\"checkbox\" " + (state.previewFirst ? "checked" : "") +
    " /> Dịch thử trước khi dịch cả sách</label></div>" +
    "<label class=\"translation-notes-field\">Ghi chú riêng cho cuốn này (tùy chọn)" +
    "<textarea id=\"translationBookNotes\" rows=\"2\" placeholder=\"VD: Nhân vật chính xưng 'tôi' - 'cậu', bối cảnh lịch sử, quy tắc xưng hô...\" " +
    (state.busy ? "disabled" : "") + ">" + escapeHtml(state.bookNotes || "") + "</textarea></label>" +
    "<section id=\"translationPanelPreview\" class=\"translation-panel-preview\" " +
    (state.hasPreview ? "" : "hidden") + " aria-live=\"polite\"><h4 id=\"translationPanelPreviewHeading\">Dịch thử</h4>" +
    "<div id=\"translationPanelPreviewBlocks\" class=\"translation-panel-preview-blocks\"></div></section>" +
    "<p id=\"translationPanelStatus\" class=\"muted-text translation-panel-status\" role=\"status\" " +
    (state.status ? "" : "hidden") + ">" + escapeHtml(state.status || "") + "</p>" +
    "<div class=\"translation-panel-footer\"><button type=\"button\" class=\"btn btn-secondary btn-sm\" data-icon-btn " +
    "data-translation-action=\"close\" aria-label=\"Hủy\" data-tooltip=\"Hủy\" " + (state.busy ? "disabled" : "") + ">" + APP_ICONS.close + "</button>" +
    "<button id=\"startTranslationBtn\" type=\"button\" class=\"btn btn-primary btn-sm\" data-icon-btn " +
    "aria-label=\"" + escapeHtml(startActionLabel) + "\" data-tooltip=\"" + escapeHtml(startActionLabel) + "\" " +
    (state.busy || state.loadingModels ? "disabled" : "") + ">" +
    startActionIcon +
    "</button></div></section>";
}

function bindTranslationPanel(panel) {
  panel.querySelectorAll("[data-translation-action=\"close\"]").forEach((button) =>
    button.addEventListener("click", closeTranslationPanel));
  panel.querySelector("#startTranslationBtn")?.addEventListener("click", submitBookTranslation);
  panel.querySelector("#refreshTranslationModelsBtn")?.addEventListener("click", () => {
    loadTranslationPanelModels(true);
  });
  panel.querySelector("#manageStylesFromPanelBtn")?.addEventListener("click", (event) => {
    openSettingsModal(event, "styles");
  });
  panel.querySelector("#translationModel")?.addEventListener("change", (event) => {
    if (!translationPanelState) return;
    translationPanelState.model = event.currentTarget.value;
    invalidateTranslationPreview();
    syncTranslationPanelControls();
    saveTranslationModelPreference(
      $("detailProviderSelect").value,
      event.currentTarget.value,
      panel.querySelector("#translationModelStatus")
    );
  });
  panel.querySelector("#translationStyle")?.addEventListener("change", (event) => {
    if (!translationPanelState) return;
    translationPanelState.style = event.currentTarget.value;
    invalidateTranslationPreview();
    syncTranslationPanelControls();
  });
  panel.querySelector("#translationBookNotes")?.addEventListener("input", (event) => {
    if (!translationPanelState) return;
    translationPanelState.bookNotes = event.currentTarget.value;
    invalidateTranslationPreview();
    syncTranslationPanelControls();
  });
  panel.querySelector("#translationPreviewFirst")?.addEventListener("change", (event) => {
    if (!translationPanelState) return;
    translationPanelState.previewFirst = event.currentTarget.checked;
    syncTranslationPanelControls();
  });
}

function renderCurrentEditionsMatrix() {
  if (currentBookDetail) {
    renderEditionsMatrix(currentBookDetail, currentBookDetail.latest_job?.status === "running");
  }
}

function closeTranslationPanel() {
  if (translationPanelState?.busy || translationPanelState?.loadingModels) return;
  translationPanelState = null;
  renderCurrentEditionsMatrix();
}

function invalidateTranslationPreview() {
  if (!translationPanelState) return;
  translationPanelState.hasPreview = false;
  translationPanelState.previewData = null;
  translationPanelState.translationId = null;
  translationPanelState.resolvedStyle = null;
  translationPanelState.status = "";
  const preview = $("translationPanelPreview");
  if (preview) preview.hidden = true;
  $("translationPanelPreviewBlocks")?.replaceChildren();
}

function syncTranslationPanelControls() {
  const state = translationPanelState;
  if (!state) return;
  const button = $("startTranslationBtn");
  if (button) {
    const label = state.hasPreview ? "Dịch cả sách" :
      state.previewFirst ? "Dịch thử" : state.force ? "Dịch lại" : "Dịch";
    const iconName = state.hasPreview || !state.previewFirst ? "sparkles" : "eye";
    setActionButton(button, label, iconName);
    button.disabled = Boolean(state.busy || state.loadingModels);
  }
  const status = $("translationPanelStatus");
  if (status) {
    status.textContent = state.status || "";
    status.hidden = !state.status;
  }
  const locked = Boolean(state.busy || state.loadingModels);
  $("detailProviderSelect").disabled = locked;
  const modelSelect = $("translationModel");
  if (modelSelect) modelSelect.disabled = locked;
  const refreshButton = $("refreshTranslationModelsBtn");
  if (refreshButton) refreshButton.disabled = locked;
}

async function loadTranslationPanelModels(forceRefresh = false) {
  const state = translationPanelState;
  if (!state) return;
  const provider = $("detailProviderSelect").value;
  const select = $("translationModel");
  const status = $("translationModelStatus");
  if (!select) return;
  state.loadingModels = true;
  state.modelStatus = "Đang tải danh sách model...";
  syncTranslationPanelControls();
  try {
    if (provider === "gemini_sub" || provider === "chatgpt_sub") {
      await loadSubscriptionModelOptions(provider, select,
        state.model || getConfiguredTranslationModel(provider), forceRefresh, status);
    } else {
      const configured = getConfiguredTranslationModel(provider);
      select.replaceChildren(new Option(configured, configured));
      select.value = configured;
      if (status) status.textContent = "Đang dùng model đã cài đặt.";
    }
    if (translationPanelState !== state) return;
    state.model = select.value;
    state.modelStatus = status?.textContent || "";
  } catch (_) {
    if (translationPanelState !== state) return;
    state.model = select.value;
    state.modelStatus = status?.textContent || "Không tải được danh sách model.";
  } finally {
    if (translationPanelState === state) {
      state.loadingModels = false;
      renderCurrentEditionsMatrix();
      if (state.previewData) renderTranslationPreview(state.previewData);
      syncTranslationPanelControls();
    }
  }
}

async function openTranslationPanel(targetLang = "vi", forceTranslate = false, previewContext = null, sourceVersionId = null) {
  if (!currentBookDetail || !currentBookId) return;
  if (sourceVersionId) {
    sourceVersionSelections.set(`${currentBookId}:${targetLang}`, sourceVersionId);
  }
  const provider = $("detailProviderSelect").value;
  const preview = previewContext?.preview || null;
  translationPanelState = {
    bookId: currentBookId,
    targetLang,
    sourceVersionId,
    force: forceTranslate,
    model: preview?.model || getConfiguredTranslationModel(provider),
    style: preview?.translation_style || currentBookDetail?.translation_style || getDefaultTranslationStyle(),
    bookNotes: preview?.translation_notes ?? currentBookDetail?.translation_notes ?? "",
    previewFirst: Boolean(preview),
    translationId: previewContext?.translationId || null,
    resolvedStyle: preview?.resolved_translation_style || null,
    hasPreview: Boolean(preview),
    previewData: preview,
    status: "",
    modelStatus: "Đang tải danh sách model...",
    busy: false,
    loadingModels: true
  };
  renderCurrentEditionsMatrix();
  await loadTranslationPanelModels();
  if (translationPanelState?.bookId === currentBookId) $("translationModel")?.focus();
}

function renderTranslationPreview(preview) {
  const translatedById = new Map((preview.translated_blocks || []).map((block) => [block.id, block]));
  const wrapper = $("translationPanelPreviewBlocks");
  if (!wrapper) {
    if (translationPanelState) translationPanelState.previewData = preview;
    return;
  }
  wrapper.replaceChildren();
  for (const source of preview.source_blocks || []) {
    const translated = translatedById.get(source.id);
    const block = document.createElement("div");
    block.className = "translation-preview-block";
    const sourceTitle = document.createElement("strong");
    sourceTitle.textContent = "Nguyên văn";
    const sourceText = document.createElement("p");
    sourceText.textContent = source.text || (source.table_rows || []).map((row) => row.join(" | ")).join("\n");
    const translatedTitle = document.createElement("strong");
    translatedTitle.textContent = "Bản dịch";
    const translatedText = document.createElement("p");
    translatedText.textContent = translated?.text || (translated?.table_rows || []).map((row) => row.join(" | ")).join("\n");
    block.append(sourceTitle, sourceText, translatedTitle, translatedText);
    wrapper.append(block);
  }
  const styleLabel = preview.resolved_translation_style_name || getStyleDisplayName(preview.resolved_translation_style);
  $("translationPanelPreviewHeading").textContent = "Dịch thử · Phong cách: " + styleLabel;
  $("translationPanelPreview").hidden = false;
  if (translationPanelState) {
    translationPanelState.previewData = preview;
    translationPanelState.hasPreview = true;
    translationPanelState.resolvedStyle = preview.resolved_translation_style;
  }
  syncTranslationPanelControls();
}

async function submitBookTranslation() {
  const state = translationPanelState;
  if (!state || state.bookId !== currentBookId || !currentBookId || state.busy || state.loadingModels) return;
  if (state.force && !state.confirmed &&
      !confirm("Dịch lại từ đầu? Quá trình sẽ dùng token cho toàn bộ sách.")) return;
  state.confirmed = true;
  const previewMode = state.previewFirst && !state.hasPreview;
  const provider = $("detailProviderSelect").value;
  if (!isProviderReady(provider)) {
    updateMissingAiBanner();
    state.status = "Hãy đăng nhập provider hoặc nhập API Key trước.";
    syncTranslationPanelControls();
    return;
  }
  const selectedSourceId = document.querySelector(
    `#editionsMatrix [data-source-version="${state.targetLang}"]`
  )?.value || state.sourceVersionId || null;
  const selectedSource = currentBookDetail?.source_versions?.find(
    (version) => version.source_version_id === selectedSourceId
  );
  const selectedSourceLanguage = String(selectedSource?.language || "").toLowerCase().split("-")[0];
  if (selectedSourceLanguage && selectedSourceLanguage === state.targetLang) {
    state.status = `Nguồn đang chọn đã là ${LANG_META[state.targetLang]?.label || state.targetLang}. Hãy đổi nguồn hoặc ngôn ngữ đích.`;
    syncTranslationPanelControls();
    return;
  }
  const request = {
    target_lang: state.targetLang,
    provider,
    translate_model: state.model || null,
    translation_style: state.style || getDefaultTranslationStyle(),
    translation_notes: state.bookNotes || "",
    resolved_translation_style: previewMode ? null : state.resolvedStyle,
    force_translate: state.force,
    translation_id: state.translationId,
    source_version_id: selectedSourceId
  };
  state.busy = true;
  state.status = previewMode ? "Đang chuẩn bị bản dịch thử..." : "Đang dịch sách...";
  syncTranslationPanelControls();
  try {
    const endpoint = previewMode ? "translation-preview" : "translations";
    const job = await api("/api/books/" + encodeURIComponent(currentBookId) + "/" + endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request)
    });
    state.translationId = job.request?.translation_id || request.translation_id;
    const completed = await waitForJob(job.job_id, $("translationPanelStatus"));
    if (previewMode) {
      state.busy = false;
      state.translationId = completed.result.translation_id;
      renderTranslationPreview(completed.result.translation_preview);
      state.status = "Xem bản thử rồi chọn “Dịch cả sách” để tiếp tục.";
      syncTranslationPanelControls();
      return;
    }
    translationPanelState = null;
    await refreshCurrentBook();
  } catch (err) {
    if (translationPanelState === state) {
      state.busy = false;
      state.status = err.message;
      renderCurrentEditionsMatrix();
      syncTranslationPanelControls();
    }
  } finally {
    if (translationPanelState === state) {
      state.busy = false;
      syncTranslationPanelControls();
    }
  }
}

// Settings & Quick Status Chips
const SETTINGS_TABS = [
  ["general", "settingsTabGeneralBtn", "settingsTabGeneral"],
  ["styles", "settingsTabStylesBtn", "settingsTabStyles"],
  ["advanced", "settingsTabAdvancedBtn", "settingsTabAdvanced"]
];

function selectSettingsTab(tabKey) {
  activeSettingsTab = SETTINGS_TABS.some(([key]) => key === tabKey) ? tabKey : "general";
  for (const [key, btnId, panelId] of SETTINGS_TABS) {
    const selected = key === activeSettingsTab;
    $(btnId)?.setAttribute("aria-selected", String(selected));
    const panel = $(panelId);
    if (panel) panel.hidden = !selected;
  }
  if (activeSettingsTab === "styles" && $("compiledPromptDetails")?.open) {
    refreshCompiledPromptPreview();
  }
}

function getSystemPromptWarnings(template) {
  const text = (template || "").trim();
  if (!text) return [];
  const warnings = [];
  const checks = [
    ["{{style_prompt}}", "Thiếu biến {{style_prompt}} — hướng dẫn của từng phong cách dịch sẽ không được đưa vào prompt."],
    ["{{glossary}}", "Thiếu biến {{glossary}} — bảng thuật ngữ tự động sẽ không được áp dụng."],
    ["{{target_lang}}", "Thiếu biến {{target_lang}} — AI có thể không biết rõ ngôn ngữ đích."],
    ["{{book_notes}}", "Thiếu biến {{book_notes}} — ghi chú riêng theo từng cuốn sách sẽ bị bỏ qua."]
  ];
  for (const [token, message] of checks) {
    if (!text.includes(token)) warnings.push(message);
  }
  const lowered = text.toLowerCase();
  const hasJson = (lowered.includes("items") && lowered.includes("id")) || lowered.includes("json");
  if (!hasJson) {
    warnings.push("Không thấy ràng buộc định dạng JSON (`items` và `id`) — output có thể làm hỏng cấu trúc bản dịch.");
  }
  return warnings;
}

function renderPromptWarnings(containerEl, warningMessages) {
  if (!containerEl) return;
  if (!warningMessages.length) {
    containerEl.hidden = true;
    containerEl.replaceChildren();
    return;
  }
  const title = document.createElement("strong");
  title.textContent = "⚠️ Cảnh báo kiểm tra System Prompt:";
  const list = document.createElement("ul");
  for (const msg of warningMessages) {
    const li = document.createElement("li");
    li.textContent = msg;
    list.append(li);
  }
  containerEl.replaceChildren(title, list);
  containerEl.hidden = false;
}

function getDraftSelectedStyle() {
  if (!settingsModalDraft) return null;
  return settingsModalDraft.styles.find((st) => st.id === settingsModalDraft.selectedStyleId)
    || settingsModalDraft.styles[0]
    || null;
}

function syncDraftDefaultStyleSelect() {
  const select = $("setDefaultTranslationStyle");
  if (!select || !settingsModalDraft) return;
  const builtins = settingsModalDraft.styles.filter((st) => st.is_builtin);
  const customs = settingsModalDraft.styles.filter((st) => !st.is_builtin);
  const nodes = [new Option("Tự động theo nội dung sách", "auto")];
  const addGroup = (label, items) => {
    if (!items.length) return;
    const group = document.createElement("optgroup");
    group.label = label;
    for (const st of items) {
      group.append(new Option(st.name || "(Chưa đặt tên)", st.id));
    }
    nodes.push(group);
  };
  addGroup("Mặc định", builtins);
  addGroup("Tùy chỉnh", customs);
  select.replaceChildren(...nodes);
  const valid = new Set(["auto", ...settingsModalDraft.styles.map((st) => st.id)]);
  if (!valid.has(settingsModalDraft.defaultStyleId)) {
    settingsModalDraft.defaultStyleId = "auto";
  }
  select.value = settingsModalDraft.defaultStyleId;
}

function renderDraftStylesList() {
  const container = $("stylesList");
  if (!container || !settingsModalDraft) return;
  container.replaceChildren();
  for (const st of settingsModalDraft.styles) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "style-list-item" + (st.id === settingsModalDraft.selectedStyleId ? " is-selected" : "");
    btn.dataset.styleId = st.id;
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", String(st.id === settingsModalDraft.selectedStyleId));

    const head = document.createElement("div");
    head.className = "style-list-item-head";
    const nameSpan = document.createElement("span");
    nameSpan.className = "style-list-item-name";
    nameSpan.textContent = st.name || "(Chưa đặt tên)";
    const badge = document.createElement("span");
    const isDefault = settingsModalDraft.defaultStyleId === st.id;
    badge.className = "style-badge" + (isDefault ? " is-default" : st.is_builtin ? "" : " is-custom");
    badge.textContent = isDefault ? "★ Mặc định" : st.is_builtin ? "Mẫu gốc" : "Tùy chỉnh";
    head.append(nameSpan, badge);

    const descSpan = document.createElement("span");
    descSpan.className = "style-list-item-desc";
    descSpan.textContent = st.description || st.style_prompt || "Chưa có mô tả";
    btn.append(head, descSpan);

    btn.addEventListener("click", () => {
      settingsModalDraft.selectedStyleId = st.id;
      renderDraftStylesList();
      renderDraftStyleEditor();
    });
    container.append(btn);
  }
}

function renderDraftStyleEditor() {
  const st = getDraftSelectedStyle();
  if (!st || !settingsModalDraft) return;
  const isBuiltin = Boolean(st.is_builtin);
  const isDefault = settingsModalDraft.defaultStyleId === st.id;
  const badge = $("styleEditorBadge");
  if (badge) {
    badge.className = "style-badge" + (isBuiltin ? "" : " is-custom");
    badge.textContent = isBuiltin ? "Mẫu mặc định (chỉ đọc)" : "Phong cách tùy chỉnh";
  }
  if ($("styleEditName")) $("styleEditName").value = st.name || "";
  if ($("styleEditDesc")) $("styleEditDesc").value = st.description || "";
  if ($("styleEditPrompt")) $("styleEditPrompt").value = st.style_prompt || "";
  if ($("styleEditExamples")) $("styleEditExamples").value = st.examples || "";
  for (const fieldId of ["styleEditName", "styleEditDesc", "styleEditPrompt", "styleEditExamples"]) {
    if ($(fieldId)) $(fieldId).readOnly = isBuiltin;
  }
  if ($("deleteStyleBtn")) $("deleteStyleBtn").hidden = isBuiltin;
  if ($("setAsDefaultStyleBtn")) {
    $("setAsDefaultStyleBtn").disabled = isDefault;
    setActionButton(
      $("setAsDefaultStyleBtn"),
      isDefault ? "Đang là mặc định" : "Đặt làm mặc định",
      isDefault ? "starFilled" : "star",
      { active: isDefault }
    );
  }
  if ($("compiledPromptDetails")?.open) {
    refreshCompiledPromptPreview();
  }
}

function createDraftCustomStyle(baseStyle = null) {
  if (!settingsModalDraft) return;
  const tempId = "custom-draft-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6);
  const created = baseStyle
    ? {
        id: tempId,
        client_new: true,
        name: `${baseStyle.name} (Bản sao)`,
        description: baseStyle.description || "",
        style_prompt: baseStyle.style_prompt || "",
        examples: baseStyle.examples || "",
        is_builtin: false
      }
    : {
        id: tempId,
        client_new: true,
        name: "Phong cách mới",
        description: "",
        style_prompt: "",
        examples: "",
        is_builtin: false
      };
  settingsModalDraft.styles.push(created);
  settingsModalDraft.selectedStyleId = created.id;
  syncDraftDefaultStyleSelect();
  renderDraftStylesList();
  renderDraftStyleEditor();
  $("styleEditName")?.focus();
  $("styleEditName")?.select();
}

function syncActiveStyleListRow() {
  const st = getDraftSelectedStyle();
  if (!st) return;
  const item = $("stylesList")?.querySelector(`.style-list-item[data-style-id="${CSS.escape(st.id)}"]`);
  if (!item) return;
  const nameEl = item.querySelector(".style-list-item-name");
  const descEl = item.querySelector(".style-list-item-desc");
  if (nameEl) nameEl.textContent = st.name || "(Chưa đặt tên)";
  if (descEl) descEl.textContent = st.description || st.style_prompt || "Chưa có mô tả";
}

function getEffectiveDraftSystemTemplate() {
  if (!settingsModalDraft) return "";
  const defaultTpl = (settingsData?.default_system_prompt_template || "").trim();
  const current = (settingsModalDraft.systemPromptTemplate || "").trim();
  return current === defaultTpl ? "" : settingsModalDraft.systemPromptTemplate;
}

function renderAdvancedSystemPromptTab() {
  if (!settingsModalDraft) return;
  const defaultTpl = settingsData?.default_system_prompt_template || "";
  const effectiveCustom = getEffectiveDraftSystemTemplate();
  const isCustom = Boolean((effectiveCustom || "").trim());
  const textarea = $("setSystemPromptTemplate");
  if (textarea) {
    textarea.value = isCustom ? settingsModalDraft.systemPromptTemplate : defaultTpl;
  }
  const badge = $("systemPromptStateBadge");
  if (badge) {
    badge.className = "style-badge" + (isCustom ? " is-custom" : "");
    badge.textContent = isCustom ? "Đã tùy chỉnh" : "Đang dùng mặc định";
  }
  const varsContainer = $("systemPromptVarList");
  if (varsContainer) {
    const vars = settingsData?.system_prompt_variables || [];
    varsContainer.replaceChildren(...vars.map((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "prompt-var-chip";
      btn.textContent = `{{${item.name}}}`;
      btn.title = item.description || item.name;
      btn.addEventListener("click", () => {
        const area = $("setSystemPromptTemplate");
        if (!area) return;
        const token = `{{${item.name}}}`;
        const start = area.selectionStart ?? area.value.length;
        const end = area.selectionEnd ?? area.value.length;
        area.value = area.value.slice(0, start) + token + area.value.slice(end);
        area.focus();
        area.setSelectionRange(start + token.length, start + token.length);
        settingsModalDraft.systemPromptTemplate = area.value;
        syncAdvancedWarningsAndBadge();
        scheduleSettingsAutoSave(0);
      });
      return btn;
    }));
  }
  syncAdvancedWarningsAndBadge();
}

function syncAdvancedWarningsAndBadge() {
  if (!settingsModalDraft) return;
  const effectiveCustom = getEffectiveDraftSystemTemplate();
  const isCustom = Boolean((effectiveCustom || "").trim());
  const badge = $("systemPromptStateBadge");
  if (badge) {
    badge.className = "style-badge" + (isCustom ? " is-custom" : "");
    badge.textContent = isCustom ? "Đã tùy chỉnh" : "Đang dùng mặc định";
  }
  const warnings = isCustom ? getSystemPromptWarnings(effectiveCustom) : [];
  renderPromptWarnings($("systemPromptWarnings"), warnings);
}

async function refreshCompiledPromptPreview(target = "style") {
  if (!settingsModalDraft) return;
  const st = getDraftSelectedStyle() || FALLBACK_BUILTIN_STYLES[0];
  const outEl = target === "advanced" ? $("advancedCompiledPromptOutput") : $("compiledPromptOutput");
  const hashEl = target === "advanced" ? $("advancedCompiledPromptHash") : $("compiledPromptHash");
  const warnEl = target === "advanced" ? null : $("compiledPromptWarnings");
  if (outEl) {
    outEl.hidden = false;
    outEl.textContent = "Đang biên dịch prompt xem trước...";
  }
  try {
    const res = await api("/api/settings/styles/preview-prompt", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        style_id: st.client_new ? "natural" : st.id,
        style_name: st.name || "Phong cách thử",
        style_prompt: st.style_prompt || "",
        examples: st.examples || "",
        system_prompt_template: getEffectiveDraftSystemTemplate(),
        target_lang: $("styleTestTargetLang")?.value || "vi",
        sample_text: $("styleTestInput")?.value || ""
      })
    });
    if (outEl) outEl.textContent = res.compiled_prompt || "";
    if (hashEl) hashEl.textContent = res.prompt_hash ? `Hash: ${res.prompt_hash}` : "";
    if (warnEl) renderPromptWarnings(warnEl, (res.warnings || []).map((w) => w.message));
  } catch (err) {
    if (outEl) outEl.textContent = `Không tạo được bản xem trước: ${err.message}`;
  }
}

async function runSettingsStyleQuickTest() {
  if (!settingsModalDraft) return;
  const st = getDraftSelectedStyle() || FALLBACK_BUILTIN_STYLES[0];
  const sampleText = ($("styleTestInput")?.value || "").trim();
  const statusEl = $("styleTestStatus");
  const resultEl = $("styleTestResult");
  const runBtn = $("runStyleQuickTestBtn");
  if (!sampleText) {
    if (statusEl) {
      statusEl.hidden = false;
      statusEl.textContent = "Hãy nhập ít nhất 1 đoạn văn mẫu để thử dịch.";
    }
    $("styleTestInput")?.focus();
    return;
  }
  const provider = $("setProvider")?.value || settingsData?.provider || "gemini_sub";
  let model = null;
  if (provider === "gemini_sub") model = $("setGeminiSubModel")?.value || null;
  else if (provider === "chatgpt_sub") model = $("setChatgptSubModel")?.value ?? null;
  else if (provider === "openai") model = $("setOpenaiTranslateModel")?.value?.trim() || null;
  else if (provider === "gemini") model = $("setGeminiTranslateModel")?.value?.trim() || null;

  if (runBtn) runBtn.disabled = true;
  if (statusEl) {
    statusEl.hidden = false;
    statusEl.textContent = "Đang gọi AI thử dịch đoạn mẫu...";
  }
  if (resultEl) resultEl.hidden = true;
  try {
    const res = await api("/api/settings/styles/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sample_text: sampleText,
        target_lang: $("styleTestTargetLang")?.value || "vi",
        style_id: st.client_new ? "natural" : st.id,
        style_name: st.name || "Phong cách thử",
        style_prompt: st.style_prompt || "",
        examples: st.examples || "",
        system_prompt_template: getEffectiveDraftSystemTemplate(),
        provider,
        model
      })
    });
    if (statusEl) statusEl.hidden = true;
    if (resultEl) {
      const head = document.createElement("div");
      head.className = "style-test-result-head";
      const badge = document.createElement("span");
      badge.className = "style-badge " + (res.json_valid ? "is-default" : "");
      badge.textContent = res.json_valid
        ? "JSON hợp lệ ✓"
        : `Thiếu ID: ${(res.missing_ids || []).join(", ")} ⚠`;
      const meta = document.createElement("span");
      meta.className = "muted-text";
      meta.textContent = `${res.provider}/${res.model || "default"} · ${res.input_tokens || 0}→${res.output_tokens || 0} tokens`;
      head.append(badge, meta);

      const pairs = (res.items || []).map((item) => {
        const pair = document.createElement("div");
        pair.className = "style-test-pair";
        const src = document.createElement("strong");
        src.textContent = item.source;
        const dst = document.createElement("p");
        dst.textContent = item.translated || "(Trống)";
        pair.append(src, dst);
        return pair;
      });
      resultEl.replaceChildren(head, ...pairs);
      resultEl.hidden = false;
    }
  } catch (err) {
    if (statusEl) {
      statusEl.hidden = false;
      statusEl.textContent = `Lỗi thử dịch: ${err.message}`;
    }
  } finally {
    if (runBtn) runBtn.disabled = false;
  }
}

let settingsAutoSaveTimer = null;
let settingsSaveSeq = 0;
let settingsModalHydrating = false;

function setSettingsSaveStatus(message = "Tự động lưu khi chỉnh sửa", tone = "") {
  const statusEl = $("settingsSaveStatus");
  if (!statusEl) return;
  statusEl.textContent = message;
  statusEl.classList.toggle("is-error", tone === "error");
  statusEl.classList.toggle("is-saved", tone === "saved");
}

function clearSettingsAutoSaveTimer() {
  if (settingsAutoSaveTimer !== null) {
    clearTimeout(settingsAutoSaveTimer);
    settingsAutoSaveTimer = null;
  }
}

function scheduleSettingsAutoSave(delayMs = 450) {
  if (settingsModalHydrating) return;
  const modal = $("settingsModal");
  if (!modal || modal.style.display === "none") return;
  clearSettingsAutoSaveTimer();
  if (delayMs <= 0) {
    void persistSettingsModal();
    return;
  }
  setSettingsSaveStatus("Đang chờ lưu…");
  settingsAutoSaveTimer = setTimeout(() => {
    settingsAutoSaveTimer = null;
    void persistSettingsModal();
  }, delayMs);
}

function closeSettingsModal() {
  const modal = $("settingsModal");
  if (!modal || modal.style.display === "none") return;
  const hadPendingSave = settingsAutoSaveTimer !== null;
  clearSettingsAutoSaveTimer();
  if (hadPendingSave) {
    void persistSettingsModal();
  }
  modal.style.display = "none";
  modal.setAttribute("aria-hidden", "true");
  setSettingsSaveStatus();
  settingsModalDraft = null;
  const opener = settingsModalOpener;
  settingsModalOpener = null;
  if (opener?.isConnected) opener.focus();
}

async function openSettingsModal(event, initialTab = "general") {
  const modal = $("settingsModal");
  if (!modal) return;
  settingsModalOpener = event?.currentTarget || document.activeElement;
  settingsModalHydrating = true;
  clearSettingsAutoSaveTimer();
  try {
    await loadSettings();
    await loadAmazonStatus().catch(() => {});
    if ($("setProvider")) $("setProvider").value = settingsData.provider || "gemini_sub";
    if ($("setOcrWorkers")) $("setOcrWorkers").value = settingsData.ocr_workers || 6;
    if ($("setGeminiSubStatus")) {
      $("setGeminiSubStatus").textContent = settingsData.has_gemini_sub
        ? "✅ Sẵn sàng"
        : "❌ Chưa thấy agy CLI";
    }
    if ($("setChatgptSubStatus")) {
      $("setChatgptSubStatus").textContent = settingsData.has_chatgpt_sub
        ? "✅ Đã đăng nhập"
        : "⚠️ Chưa đăng nhập";
    }
    if ($("setOpenaiKey")) $("setOpenaiKey").value = settingsData.openai_api_key || "";
    if ($("setOpenaiOcrModel")) $("setOpenaiOcrModel").value = settingsData.openai_ocr_model || "gpt-6-luna";
    if ($("setOpenaiTranslateModel")) $("setOpenaiTranslateModel").value = settingsData.openai_translate_model || "gpt-6-luna";
    if ($("setOpenaiBaseUrl")) $("setOpenaiBaseUrl").value = settingsData.openai_base_url || "";
    if ($("setGeminiKey")) $("setGeminiKey").value = settingsData.gemini_api_key || "";
    if ($("setGeminiOcrModel")) $("setGeminiOcrModel").value = settingsData.gemini_ocr_model || "gemini-3-flash-preview";
    if ($("setGeminiTranslateModel")) $("setGeminiTranslateModel").value = settingsData.gemini_translate_model || "gemini-3-flash-preview";
    if ($("setAutoCheckUpdates")) $("setAutoCheckUpdates").checked = settingsData.auto_check_updates !== false;
    if ($("setAutoDownloadUpdates")) $("setAutoDownloadUpdates").checked = settingsData.auto_download_updates !== false;
    renderUpdateUI();
    loadUpdateStatus().catch(() => {});

    const clonedStyles = getAllStyles().map((st) => ({ ...st }));
    const defaultStyleId = getDefaultTranslationStyle();
    settingsModalDraft = {
      styles: clonedStyles,
      defaultStyleId,
      selectedStyleId:
        defaultStyleId !== "auto" && clonedStyles.some((st) => st.id === defaultStyleId)
          ? defaultStyleId
          : (clonedStyles[0]?.id || "natural"),
      systemPromptTemplate: settingsData.system_prompt_template || ""
    };
    syncDraftDefaultStyleSelect();
    renderDraftStylesList();
    renderDraftStyleEditor();
    renderAdvancedSystemPromptTab();
    if ($("advancedCompiledPromptOutput")) $("advancedCompiledPromptOutput").hidden = true;
    if ($("styleTestResult")) $("styleTestResult").hidden = true;
    if ($("styleTestStatus")) $("styleTestStatus").hidden = true;
    setSettingsSaveStatus();
    selectSettingsTab(initialTab);

    modal.style.display = "flex";
    modal.setAttribute("aria-hidden", "false");
    if (initialTab === "styles") {
      $("setDefaultTranslationStyle")?.focus({ preventScroll: true });
    } else if (initialTab === "advanced") {
      $("setSystemPromptTemplate")?.focus({ preventScroll: true });
    } else {
      $("setProvider")?.focus({ preventScroll: true });
    }
    await Promise.allSettled([
      loadSubscriptionModelOptions(
        "gemini_sub",
        $("setGeminiSubModel"),
        settingsData.gemini_sub_model || "gemini-4-hydrogen-low",
        false,
        $("setGeminiModelStatus")
      ),
      loadSubscriptionModelOptions(
        "chatgpt_sub",
        $("setChatgptSubModel"),
        settingsData.chatgpt_sub_model || "",
        false,
        $("setChatgptModelStatus")
      )
    ]);
  } catch (err) {
    console.error("Failed to open settings modal:", err);
    alert("Không mở được Cài đặt: " + (err?.message || String(err)));
  } finally {
    settingsModalHydrating = false;
  }
}

$("settingsTabGeneralBtn")?.addEventListener("click", () => selectSettingsTab("general"));
$("settingsTabStylesBtn")?.addEventListener("click", () => selectSettingsTab("styles"));
$("settingsTabAdvancedBtn")?.addEventListener("click", () => selectSettingsTab("advanced"));
$("autoTranslationStyle")?.addEventListener("change", (event) => {
  event.currentTarget.dataset.userSelected = event.currentTarget.value;
});
$("setDefaultTranslationStyle")?.addEventListener("change", (event) => {
  if (!settingsModalDraft) return;
  settingsModalDraft.defaultStyleId = event.currentTarget.value;
  renderDraftStylesList();
  renderDraftStyleEditor();
});
$("settingsModal")?.querySelector(".settings-modal-body")?.addEventListener("input", (event) => {
  if (event.target?.closest?.(".style-subpanel")) return;
  scheduleSettingsAutoSave(450);
});
$("settingsModal")?.querySelector(".settings-modal-body")?.addEventListener("change", (event) => {
  if (event.target?.closest?.(".style-subpanel")) return;
  scheduleSettingsAutoSave(0);
});
$("addCustomStyleBtn")?.addEventListener("click", () => {
  createDraftCustomStyle(null);
  scheduleSettingsAutoSave(0);
});
$("duplicateStyleBtn")?.addEventListener("click", () => {
  createDraftCustomStyle(getDraftSelectedStyle());
  scheduleSettingsAutoSave(0);
});
$("setAsDefaultStyleBtn")?.addEventListener("click", () => {
  const st = getDraftSelectedStyle();
  if (!st || !settingsModalDraft) return;
  settingsModalDraft.defaultStyleId = st.id;
  syncDraftDefaultStyleSelect();
  renderDraftStylesList();
  renderDraftStyleEditor();
  scheduleSettingsAutoSave(0);
});
$("deleteStyleBtn")?.addEventListener("click", () => {
  const st = getDraftSelectedStyle();
  if (!st || st.is_builtin || !settingsModalDraft) return;
  if (!confirm(`Xóa phong cách "${st.name || "này"}"?`)) return;
  settingsModalDraft.styles = settingsModalDraft.styles.filter((item) => item.id !== st.id);
  if (settingsModalDraft.defaultStyleId === st.id) {
    settingsModalDraft.defaultStyleId = "auto";
  }
  settingsModalDraft.selectedStyleId = settingsModalDraft.styles[0]?.id || "natural";
  syncDraftDefaultStyleSelect();
  renderDraftStylesList();
  renderDraftStyleEditor();
  scheduleSettingsAutoSave(0);
});
for (const [elId, prop] of [
  ["styleEditName", "name"],
  ["styleEditDesc", "description"],
  ["styleEditPrompt", "style_prompt"],
  ["styleEditExamples", "examples"]
]) {
  $(elId)?.addEventListener("input", (event) => {
    const st = getDraftSelectedStyle();
    if (!st || st.is_builtin) return;
    st[prop] = event.currentTarget.value;
    syncActiveStyleListRow();
    if (prop === "name") syncDraftDefaultStyleSelect();
  });
}
$("compiledPromptDetails")?.addEventListener("toggle", (event) => {
  if (event.currentTarget.open) refreshCompiledPromptPreview("style");
});
$("refreshCompiledPromptBtn")?.addEventListener("click", () => refreshCompiledPromptPreview("style"));
$("runStyleQuickTestBtn")?.addEventListener("click", runSettingsStyleQuickTest);
$("setSystemPromptTemplate")?.addEventListener("input", (event) => {
  if (!settingsModalDraft) return;
  settingsModalDraft.systemPromptTemplate = event.currentTarget.value;
  syncAdvancedWarningsAndBadge();
});
$("resetSystemPromptBtn")?.addEventListener("click", () => {
  if (!settingsModalDraft) return;
  settingsModalDraft.systemPromptTemplate = "";
  renderAdvancedSystemPromptTab();
  if ($("advancedCompiledPromptOutput") && !$("advancedCompiledPromptOutput").hidden) {
    refreshCompiledPromptPreview("advanced");
  }
  scheduleSettingsAutoSave(0);
});
$("previewAdvancedPromptBtn")?.addEventListener("click", () => refreshCompiledPromptPreview("advanced"));

$("openSettingsBtn").addEventListener("click", openSettingsModal);
$("quickAiBtn").addEventListener("click", openSettingsModal);
$("bannerSettingsBtn").addEventListener("click", openSettingsModal);
$("quickAmazonBtn").addEventListener("click", () => {
  if (currentView !== "new") switchView("new");
  $("amazonShelfSection")?.scrollIntoView({ behavior: "smooth", block: "start" });
});
$("closeSettingsHeaderBtn")?.addEventListener("click", closeSettingsModal);
bindModalBackdropClose($("settingsModal"), closeSettingsModal);
$("refreshGeminiModelsBtn").addEventListener("click", async () => {
  await loadSubscriptionModelOptions(
    "gemini_sub",
    $("setGeminiSubModel"),
    $("setGeminiSubModel").value,
    true,
    $("setGeminiModelStatus")
  ).catch(() => {});
});
$("refreshChatgptModelsBtn").addEventListener("click", async () => {
  await loadSubscriptionModelOptions(
    "chatgpt_sub",
    $("setChatgptSubModel"),
    $("setChatgptSubModel").value,
    true,
    $("setChatgptModelStatus")
  ).catch(() => {});
});

async function triggerSubLogin(provider) {
  try {
    const res = await api("/api/providers/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider })
    });
    alert(res.message);
  } catch (err) {
    alert(err.message);
  }
}
$("loginGeminiSubBtn").addEventListener("click", () => triggerSubLogin("gemini_sub"));
$("loginChatgptSubBtn").addEventListener("click", () => triggerSubLogin("chatgpt_sub"));
$("bannerLoginGeminiBtn").addEventListener("click", () => triggerSubLogin("gemini_sub"));
$("bannerLoginChatgptBtn").addEventListener("click", () => triggerSubLogin("chatgpt_sub"));
$("setCheckUpdatesBtn")?.addEventListener("click", checkForUpdatesNow);
$("setDownloadUpdateBtn")?.addEventListener("click", downloadUpdateNow);
$("bannerDownloadUpdateBtn")?.addEventListener("click", downloadUpdateNow);
$("setInstallUpdateBtn")?.addEventListener("click", installUpdateNow);
$("bannerInstallUpdateBtn")?.addEventListener("click", installUpdateNow);
$("bannerDismissUpdateBtn")?.addEventListener("click", () => {
  updateBannerDismissedVersion = String(updateState?.latest_version || "");
  renderUpdateUI();
});
$("setAutoCheckUpdates")?.addEventListener("change", () => {
  renderUpdateUI();
});

async function persistSettingsModal() {
  const seq = ++settingsSaveSeq;
  try {
    let payloadStyles = [];
    let defaultStyleToSave = getDefaultTranslationStyle();
    let systemPromptToSave = settingsData?.system_prompt_template || "";
    if (settingsModalDraft) {
      const invalidStyle = settingsModalDraft.styles.find(
        (st) => !st.is_builtin && !(st.name || "").trim()
      );
      if (invalidStyle) {
        setSettingsSaveStatus("Tên phong cách không được để trống — chưa lưu", "error");
        return;
      }
      systemPromptToSave = getEffectiveDraftSystemTemplate();
      const chosenDefault = settingsModalDraft.styles.find(
        (st) => st.id === settingsModalDraft.defaultStyleId
      );
      defaultStyleToSave = settingsModalDraft.defaultStyleId;
      payloadStyles = settingsModalDraft.styles
        .filter((st) => !st.is_builtin)
        .map((st) => {
          let finalId = st.id;
          if (st.client_new) {
            const slug = (st.name || "style")
              .normalize("NFKD")
              .replace(/[\u0300-\u036f]/g, "")
              .toLowerCase()
              .replace(/[^a-z0-9]+/g, "-")
              .replace(/^-+|-+$/g, "")
              .slice(0, 28) || "style";
            finalId = `custom-${slug}-${Math.random().toString(36).slice(2, 6)}`;
            const prevId = st.id;
            st.id = finalId;
            delete st.client_new;
            if (chosenDefault && chosenDefault.id === prevId) {
              defaultStyleToSave = finalId;
              settingsModalDraft.defaultStyleId = finalId;
            }
            if (settingsModalDraft.selectedStyleId === prevId) {
              settingsModalDraft.selectedStyleId = finalId;
            }
            const itemBtn = $("stylesList")?.querySelector(`.style-list-item[data-style-id="${CSS.escape(prevId)}"]`);
            if (itemBtn) itemBtn.dataset.styleId = finalId;
            syncDraftDefaultStyleSelect();
          }
          return {
            id: finalId,
            name: (st.name || "").trim(),
            description: (st.description || "").trim(),
            style_prompt: (st.style_prompt || "").trim(),
            examples: (st.examples || "").trim()
          };
        });
    }

    setSettingsSaveStatus("Đang lưu…");
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: $("setProvider").value,
        ocr_workers: Number($("setOcrWorkers").value) || 6,
        gemini_sub_model: $("setGeminiSubModel").value.trim() || "gemini-4-hydrogen-low",
        chatgpt_sub_model: $("setChatgptSubModel").value.trim(),
        openai_api_key: $("setOpenaiKey").value.trim(),
        openai_ocr_model: $("setOpenaiOcrModel").value.trim() || "gpt-6-luna",
        openai_translate_model: $("setOpenaiTranslateModel").value.trim() || "gpt-6-luna",
        openai_base_url: $("setOpenaiBaseUrl").value.trim(),
        gemini_api_key: $("setGeminiKey").value.trim(),
        gemini_ocr_model: $("setGeminiOcrModel").value.trim() || "gemini-3-flash-preview",
        gemini_translate_model: $("setGeminiTranslateModel").value.trim() || "gemini-3-flash-preview",
        auto_check_updates: settingsData?.updates_supported === false
          ? settingsData.auto_check_updates
          : Boolean($("setAutoCheckUpdates")?.checked),
        auto_download_updates: settingsData?.updates_supported === false
          ? settingsData.auto_download_updates
          : Boolean($("setAutoDownloadUpdates")?.checked),
        default_translation_style: defaultStyleToSave,
        custom_translation_styles: payloadStyles,
        system_prompt_template: systemPromptToSave
      })
    });
    if (seq !== settingsSaveSeq) return;
    await loadSettings();
    if (seq !== settingsSaveSeq) return;
    await loadAutoTranslationModel().catch(() => {});
    if (currentView === "detail" && currentBookDetail) {
      renderCurrentEditionsMatrix();
    }
    setSettingsSaveStatus("✅ Đã tự động lưu", "saved");
  } catch (err) {
    if (seq !== settingsSaveSeq) return;
    setSettingsSaveStatus(err?.message || "Không thể lưu cài đặt", "error");
  }
}

// Background Poll
async function pollLoop() {
  try {
    await loadAmazonStatus();
    if (
      typeof updateState !== "undefined" &&
      (updateState?.download_state === "downloading" || updateState?.status === "checking")
    ) {
      await loadUpdateStatus();
    }
    const hasSidebarRunning = books.some((b) => b.latest_job?.status === "running");
    const batchRunning =
      typeof batchQueueState !== "undefined" && batchQueueState?.status === "running";
    const browserBusy =
      typeof amazonStatus !== "undefined" && Boolean(amazonStatus?.browser_session?.active);
    let shouldReloadBooks = hasSidebarRunning || batchRunning || browserBusy;
    let currentChanged = false;
    if (currentBookId) {
      const prevCount = currentBookDetail?.page_count || 0;
      const prevStatus = currentBookDetail?.latest_job?.status;
      const prevExports = currentBookDetail?.exports?.length || 0;
      await refreshCurrentBook();
      const newCount = currentBookDetail?.page_count || 0;
      const newStatus = currentBookDetail?.latest_job?.status;
      const newExports = currentBookDetail?.exports?.length || 0;
      currentChanged =
        newCount !== prevCount || newStatus !== prevStatus || newExports !== prevExports;
      if (currentChanged) {
        shouldReloadBooks = true;
      }
    }
    if (shouldReloadBooks) {
      const prevShelfSig = books
        .map(
          (b) =>
            `${b.book_id}:${b.page_count}:${b.capture_state}:${b.source_lang || ""}:${b.latest_job?.status || ""}:${JSON.stringify(b.editions || {})}`
        )
        .join("|");
      const res = await api("/api/books");
      books = res.books || [];
      const nextShelfSig = books
        .map(
          (b) =>
            `${b.book_id}:${b.page_count}:${b.capture_state}:${b.source_lang || ""}:${b.latest_job?.status || ""}:${JSON.stringify(b.editions || {})}`
        )
        .join("|");
      renderSidebar();
      if (nextShelfSig !== prevShelfSig && typeof renderAmazonShelf === "function") {
        renderAmazonShelf();
      }
      if (typeof renderFloatingJobBar === "function") {
        renderFloatingJobBar();
      }
      if (currentChanged && currentView === "reader") {
        await loadPreviewData();
      }
    }
  } catch (_) {}
}

(async function bootstrap() {
  hydrateIconButtons();
  bindGlobalTooltipListeners();
  await loadEnvironmentLabel();
  await loadSettings();
  await loadUpdateStatus();
  await loadAutoTranslationModel();
  await loadAmazonStatus();
  await loadBooks(true);
  switchView("new");
  syncNewBookWorkflowUI();
  setInterval(pollLoop, 2000);
})();
