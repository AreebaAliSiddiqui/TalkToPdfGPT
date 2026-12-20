// ============================================================================
// Talk to PDF — Vellum & Ink Frontend
// ============================================================================

// Per-user auth: any 401 from the API means the session ended -> go to sign-in.
(function installAuthRedirect() {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (...args) => {
        const resp = await nativeFetch(...args);
        if (resp.status === 401 && !window.location.pathname.startsWith("/login")) {
            window.location.assign("/login");
        }
        return resp;
    };
    document.addEventListener("DOMContentLoaded", () => {
        const logoutBtns = document.querySelectorAll("#logout-btn, #mobile-logout-btn");
        if (!logoutBtns.length) return;
        logoutBtns.forEach((btn) => {
            btn.addEventListener("click", async () => {
                try { await nativeFetch("/auth/logout", { method: "POST" }); } catch {}
                window.location.assign("/login");
            });
        });
    });
})();

const MAX_PDF_BYTES = 10 * 1024 * 1024;
const MAX_ZIP_BYTES = 10 * 1024 * 1024;
const VALID_MODES = ["general", "research", "legal", "tutor", "json"];

function safeJsonParse(key, fallback) {
    try {
        const raw = localStorage.getItem(key);
        return raw ? JSON.parse(raw) : fallback;
    } catch {
        return fallback;
    }
}

// Global state (preserved keys for compatibility)
let documents = [];
let selectedDocumentIds = new Set(
    safeJsonParse("talktopdf-selected-docs", [])
);
let chatHistory = [];
let conversationLog = [];
let activeConversationId = null;
let activeConversationDocName = null;
let conversations = [];
let pinnedChatIds = new Set(
    safeJsonParse("talktopdf-pinned-chats", [])
);
let renamedDocs = safeJsonParse("talktopdf-doc-names", {});
let renamedChats = safeJsonParse("talktopdf-chat-names", {});
let currentPersona = "general";
let currentStreamController = null;
let activeUploadXhr = null;
let activeUploadPoll = null;
let pendingDeleteTimers = new Map();
let chatSearchQuery = "";

// Source Viewer state
let viewerSources = [];
let viewerSourceIndex = 0;
let viewerDocId = null;
let viewerPage = 1;
let viewerZoom = "fit";
let viewerReturnFocusEl = null;

// Elements
const $ = (id) => document.getElementById(id);

const sidebar = $("sidebar");
const sidebarToggle = $("sidebar-toggle");
const closeSidebarBtn = $("close-sidebar-btn");
const sidebarBackdrop = $("sidebar-backdrop");
const sidebarDropOverlay = $("sidebar-drop-overlay");
const tabLibrary = $("tab-library");
const tabChats = $("tab-chats");
const panelLibrary = $("panel-library");
const panelChats = $("panel-chats");
const railAddBtn = $("rail-add-btn");
const railLibraryBtn = $("rail-library-btn");
const railChatsBtn = $("rail-chats-btn");
const railNewChatBtn = $("rail-new-chat-btn");

const toggleUploadBtn = $("toggle-upload-btn");
const uploadForm = $("upload-form");
const fileInput = $("pdf-file");
const dropzone = $("dropzone");
const selectedFileInfo = $("selected-file-info");
const selectedFileName = $("selected-file-name");
const selectedFileSize = $("selected-file-size");
const clearSelectedFileBtn = $("clear-selected-file");
const uploadProgressWrap = $("upload-progress-wrap");
const uploadProgressBar = $("upload-progress-bar");
const uploadProgressLabel = $("upload-progress-label");
const cancelUploadBtn = $("cancel-upload-btn");
const uploadButton = $("upload-button");
const uploadStatus = $("upload-status");

const libraryMetaRow = $("library-meta-row");
const selectedCountBadge = $("selected-count-badge");
const librarySelectToggle = $("library-select-toggle");
const documentList = $("document-list");
const libraryActions = $("library-actions");
const insightsButton = $("insights-button");
const quizButton = $("quiz-button");
const libraryCompareBtn = $("library-compare-btn");

const conversationList = $("conversation-list");
const newChatBtn = $("new-chat-btn");
const chatSearchWrap = $("chat-search-wrap");
const chatSearchInput = $("chat-search-input");

const docSwitcherBtn = $("doc-switcher-btn");
const docSwitcherLabel = $("doc-switcher-label");
const docSwitcherPopover = $("doc-switcher-popover");
const docSwitcherList = $("doc-switcher-list");
const docSwitcherSelectAll = $("doc-switcher-select-all");
const ragInfoBtn = $("rag-info-btn");
const ragInfoPopover = $("rag-info-popover");
const exportMenuBtn = $("export-menu-btn");
const exportMenu = $("export-menu");
const exportChatBtn = $("export-chat");
const exportCopyBtn = $("export-copy-btn");
const exportPrintBtn = $("export-print-btn");
const headerMoreBtn = $("header-more-btn");
const headerMoreMenu = $("header-more-menu");
const clearChatBtn = $("clear-chat");

const offlineBanner = $("offline-banner");
const readyBanner = $("ready-banner");
const insightsBanner = $("insights-banner");
const insightsContent = $("insights-content");
const closeInsightsBtn = $("close-insights");
const chatMessages = $("chat-messages");
const jumpToLatestBtn = $("jump-to-latest");
const noDocBanner = $("no-doc-banner");
const noDocBannerText = $("no-doc-banner-text");
const chooseDocBtn = $("choose-doc-btn");

const composerScopeChips = $("composer-scope-chips");
const questionForm = $("question-form");
const questionInput = $("question");
const composerStateDesc = $("composer-state-desc");
const personaBtn = $("persona-btn");
const personaBtnLabel = $("persona-btn-label");
const personaListbox = $("persona-listbox");
const compareToggleWrap = $("compare-toggle-wrap");
const compareModeCheckbox = $("compare-mode-checkbox");
const kbdHelpBtn = $("kbd-help-btn");
const kbdHelpPopover = $("kbd-help-popover");
const voiceInputButton = $("voice-input-button");
const askButton = $("ask-button");

const sourceViewer = $("source-viewer");
const viewerDocTitle = $("viewer-doc-title");
const viewerPageIndicator = $("viewer-page-indicator");
const closeViewerBtn = $("close-viewer-btn");
const viewerTabPage = $("viewer-tab-page");
const viewerTabPassage = $("viewer-tab-passage");
const viewerPrevBtn = $("viewer-prev-btn");
const viewerNextBtn = $("viewer-next-btn");
const viewerPagePane = $("viewer-page-pane");
const viewerPassagePane = $("viewer-passage-pane");
const viewerImgSkeleton = $("viewer-img-skeleton");
const viewerPageImg = $("viewer-page-img");
const viewerPassageText = $("viewer-passage-text");
const viewerCopyQuote = $("viewer-copy-quote");
const viewerAskPassage = $("viewer-ask-passage");

const quizModal = $("quiz-modal");
const quizBody = $("quiz-body");
const closeQuizModal = $("close-quiz-modal");
const confirmModal = $("confirm-modal");
const confirmModalMessage = $("confirm-modal-message");
const confirmCancelBtn = $("confirm-cancel-btn");
const confirmOkBtn = $("confirm-ok-btn");
const closeConfirmModal = $("close-confirm-modal");
const renameModal = $("rename-modal");
const renameModalTitle = $("rename-modal-title");
const renameForm = $("rename-form");
const renameInput = $("rename-input");
const renameCancelBtn = $("rename-cancel-btn");
const closeRenameModal = $("close-rename-modal");
const cloudSyncOpenBtn = $("cloud-sync-open-btn");
const cloudSyncModal = $("cloud-sync-modal");
const closeCloudSyncModal = $("close-cloud-sync-modal");
const cloudSyncMessage = $("cloud-sync-message");
const cloudSyncLede = $("cloud-sync-lede");
const cloudProviderSelect = $("cloud-provider-select");
const cloudConnectBtn = $("cloud-connect-btn");
const cloudConfigHint = $("cloud-config-hint");
const cloudConnectionsList = $("cloud-connections-list");
const cloudFolderSection = $("cloud-folder-section");
const cloudFolderHeading = $("cloud-folder-heading");
const cloudConnectionSelect = $("cloud-connection-select");
const cloudFolderSelectLabel = $("cloud-folder-select-label");
const cloudFolderSelect = $("cloud-folder-select");
const cloudAddFolderBtn = $("cloud-add-folder-btn");
const cloudFolderEmpty = $("cloud-folder-empty");
const cloudSyncedHeading = $("cloud-synced-heading");
const cloudSourcesList = $("cloud-sources-list");
const cloudRefreshBtn = $("cloud-refresh-btn");
const toastContainer = $("toast-container");

// ============================================================================
// Accessible Layer & Dialog Stack Manager (Focus Trap, Restore, Top-Most Esc)
// ============================================================================

const layerStack = [];

function getFocusable(container) {
    return [...container.querySelectorAll(
        'a[href], button:not(:disabled), textarea:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])'
    )].filter((el) => !el.hidden && el.offsetParent !== null);
}

function openLayer(el, { trigger = null, isModal = false, onClose = null } = {}) {
    if (!el.hidden) return;
    el.hidden = false;
    const entry = { el, trigger: trigger || document.activeElement, isModal, onClose };
    layerStack.push(entry);

    if (isModal) {
        const focusables = getFocusable(el);
        if (focusables[0]) focusables[0].focus();
    }
}

function closeLayer(el) {
    const idx = layerStack.findIndex((item) => item.el === el);
    if (idx === -1) {
        el.hidden = true;
        return;
    }
    const [entry] = layerStack.splice(idx, 1);
    el.hidden = true;
    if (entry.trigger && typeof entry.trigger.setAttribute === "function") {
        entry.trigger.setAttribute("aria-expanded", "false");
    }
    if (entry.onClose) entry.onClose();
    if (entry.trigger && typeof entry.trigger.focus === "function" && document.contains(entry.trigger)) {
        entry.trigger.focus();
    }
}

function closeTopLayer() {
    if (layerStack.length > 0) {
        const top = layerStack[layerStack.length - 1];
        closeLayer(top.el);
        return true;
    }
    if (window.innerWidth <= 900 && !sidebar.classList.contains("collapsed")) {
        setSidebarCollapsed(true);
        return true;
    }
    return false;
}

document.addEventListener("keydown", (event) => {
    // Focus trap for top-most modal
    if (event.key === "Tab" && layerStack.length > 0) {
        const top = layerStack[layerStack.length - 1];
        if (top.isModal) {
            const focusables = getFocusable(top.el);
            if (focusables.length) {
                const first = focusables[0];
                const last = focusables[focusables.length - 1];
                if (event.shiftKey && document.activeElement === first) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            }
        }
    }

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        setSidebarCollapsed(!sidebar.classList.contains("collapsed"));
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        startNewChat();
        questionInput.focus();
    } else if (event.key === "Escape") {
        if (closeTopLayer()) event.preventDefault();
    }
});

// Close popovers/menus on outside click
document.addEventListener("click", (event) => {
    for (let i = layerStack.length - 1; i >= 0; i--) {
        const { el, trigger, isModal } = layerStack[i];
        if (isModal) continue;
        if (!el.contains(event.target) && (!trigger || !trigger.contains(event.target))) {
            closeLayer(el);
        }
    }
});

function togglePopover(panel, trigger) {
    if (panel.hidden) {
        trigger.setAttribute("aria-expanded", "true");
        openLayer(panel, { trigger, isModal: false });
    } else {
        closeLayer(panel);
    }
}

// ============================================================================
// Toasts, Confirm & Rename Dialogs
// ============================================================================

function showToast(message, { type = "info", actionLabel = null, onAction = null, duration = 2200 } = {}) {
    const toast = document.createElement("div");
    toast.classList.add("toast");
    toast.setAttribute("role", type === "error" ? "alert" : "status");
    if (type === "error") toast.classList.add("toast-error");

    const textSpan = document.createElement("span");
    textSpan.textContent = message;
    toast.appendChild(textSpan);

    let timer = null;
    const dismiss = () => {
        clearTimeout(timer);
        toast.remove();
    };

    if (actionLabel && onAction) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.classList.add("toast-action");
        btn.textContent = actionLabel;
        btn.addEventListener("click", () => {
            onAction();
            dismiss();
        });
        toast.appendChild(btn);
    }

    toast.addEventListener("mouseenter", () => clearTimeout(timer));
    toast.addEventListener("mouseleave", () => { timer = setTimeout(dismiss, duration); });
    toast.addEventListener("click", (e) => {
        if (!e.target.closest(".toast-action")) dismiss();
    });

    toastContainer.appendChild(toast);
    timer = setTimeout(dismiss, duration);
    return dismiss;
}

let confirmCallback = null;
function openConfirm(message, onConfirm, trigger = null) {
    confirmModalMessage.textContent = message;
    confirmCallback = onConfirm;
    openLayer(confirmModal, { trigger, isModal: true });
}

confirmCancelBtn.addEventListener("click", () => closeLayer(confirmModal));
closeConfirmModal.addEventListener("click", () => closeLayer(confirmModal));
confirmModal.addEventListener("click", (e) => { if (e.target === confirmModal) closeLayer(confirmModal); });
confirmOkBtn.addEventListener("click", () => {
    const cb = confirmCallback;
    confirmCallback = null;
    closeLayer(confirmModal);
    if (cb) cb();
});

let renameCallback = null;
function openRenameDialog(title, currentVal, onSave, trigger = null) {
    renameModalTitle.textContent = title;
    renameInput.value = currentVal;
    renameCallback = onSave;
    openLayer(renameModal, { trigger, isModal: true });
    renameInput.select();
}

renameCancelBtn.addEventListener("click", () => closeLayer(renameModal));
closeRenameModal.addEventListener("click", () => closeLayer(renameModal));
renameModal.addEventListener("click", (e) => { if (e.target === renameModal) closeLayer(renameModal); });
renameForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = renameInput.value.trim();
    const cb = renameCallback;
    renameCallback = null;
    closeLayer(renameModal);
    if (val && cb) cb(val);
});

// ============================================================================
// 3-Way Theme Control (System / Light / Dark)
// ============================================================================

function applyThemePref(pref) {
    const isDark = pref === "dark" || (pref === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme-pref", pref);
    localStorage.setItem("talktopdf-theme", pref);

    document.querySelectorAll(".theme-seg-btn").forEach((btn) => {
        btn.setAttribute("aria-pressed", btn.dataset.themeChoice === pref ? "true" : "false");
    });
}

applyThemePref(localStorage.getItem("talktopdf-theme") || "system");
window.matchMedia?.("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if ((localStorage.getItem("talktopdf-theme") || "system") === "system") {
        applyThemePref("system");
    }
});

document.querySelectorAll(".theme-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyThemePref(btn.dataset.themeChoice));
});

// ============================================================================
// Sidebar, Tabs & Mobile Default Collapse
// ============================================================================

function setSidebarCollapsed(collapsed) {
    sidebar.classList.toggle("collapsed", collapsed);
    sidebarToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    localStorage.setItem("talktopdf-sidebar-collapsed", collapsed ? "1" : "0");
    if (sidebarBackdrop) {
        const isMobile = window.innerWidth <= 900;
        sidebarBackdrop.hidden = collapsed || !isMobile;
    }
}

const storedSidebar = localStorage.getItem("talktopdf-sidebar-collapsed");
if (storedSidebar === "1" || (storedSidebar === null && window.innerWidth <= 900)) {
    setSidebarCollapsed(true);
} else {
    setSidebarCollapsed(false);
}

sidebarToggle.addEventListener("click", () => setSidebarCollapsed(!sidebar.classList.contains("collapsed")));
closeSidebarBtn.addEventListener("click", () => setSidebarCollapsed(true));
sidebarBackdrop.addEventListener("click", () => setSidebarCollapsed(true));

function switchSidebarTab(tabName) {
    const isLib = tabName === "library";
    tabLibrary.classList.toggle("active", isLib);
    tabLibrary.setAttribute("aria-selected", String(isLib));
    tabChats.classList.toggle("active", !isLib);
    tabChats.setAttribute("aria-selected", String(!isLib));
    panelLibrary.hidden = !isLib;
    panelChats.hidden = isLib;
}

tabLibrary.addEventListener("click", () => switchSidebarTab("library"));
tabChats.addEventListener("click", () => switchSidebarTab("chats"));

railAddBtn.addEventListener("click", () => {
    setSidebarCollapsed(false);
    switchSidebarTab("library");
    uploadForm.hidden = false;
    toggleUploadBtn.setAttribute("aria-expanded", "true");
});
railLibraryBtn.addEventListener("click", () => { setSidebarCollapsed(false); switchSidebarTab("library"); });
railChatsBtn.addEventListener("click", () => { setSidebarCollapsed(false); switchSidebarTab("chats"); });
railNewChatBtn.addEventListener("click", () => { startNewChat(); questionInput.focus(); });

// ============================================================================
// Helpers: Middle Ellipsis, Relative Time, Escaping
// ============================================================================

function middleEllipsis(name, maxLen = 28) {
    if (!name || name.length <= maxLen) return name || "";
    const dotIdx = name.lastIndexOf(".");
    const ext = dotIdx > 0 ? name.slice(dotIdx) : "";
    const keep = maxLen - ext.length - 3;
    if (keep < 6) return name.slice(0, maxLen - 3) + "...";
    const front = Math.ceil(keep * 0.65);
    const back = Math.floor(keep * 0.35);
    return `${name.slice(0, front)}...${name.slice(name.length - ext.length - back)}`;
}

function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatRelativeTime(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
    const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diffSec < 60) return "just now";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function getDateGroup(isoStr) {
    if (!isoStr) return "Earlier";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "Earlier";
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    const target = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    if (target.getTime() === today.getTime()) return "Today";
    if (target.getTime() === yesterday.getTime()) return "Yesterday";
    return "Earlier";
}

function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
}

function getDocDisplayName(doc) {
    return renamedDocs[doc.document_id] || doc.filename;
}

// ============================================================================
// Tolerant Citation Parser & Markdown Renderer
// ============================================================================

function parseCitationTokens(innerText, sources) {
    // Supports: "5", "5, Page 90", "5, 7", "5, Page 90, 91", "Page 90", "5-7", "Source 5"
    const cleaned = innerText.trim();
    const refs = [];

    // Range like "5-7"
    const rangeMatch = cleaned.match(/^(\d+)\s*[-–]\s*(\d+)$/);
    if (rangeMatch) {
        const start = parseInt(rangeMatch[1], 10);
        const end = Math.min(parseInt(rangeMatch[2], 10), start + 10);
        for (let n = start; n <= end; n++) refs.push({ type: "index", num: n });
        return refs;
    }

    // "Page 90" or "Page 90, 91" or "p. 90"
    if (/^(?:page|p\.?)\s*\d+/i.test(cleaned)) {
        const pageNums = cleaned.match(/\d+/g) || [];
        pageNums.forEach((p) => {
            const pNum = parseInt(p, 10);
            const matchIdx = sources.findIndex((s) => s.page_number === pNum);
            if (matchIdx !== -1) {
                refs.push({ type: "index", num: sources[matchIdx].index || matchIdx + 1, page: pNum });
            } else {
                refs.push({ type: "page", page: pNum });
            }
        });
        return refs;
    }

    // "5, Page 90" or "5, Page 90, 91"
    const idxPageMatch = cleaned.match(/^(\d+)\s*,\s*(?:page|p\.?)\s*([\d,\s]+)$/i);
    if (idxPageMatch) {
        const idx = parseInt(idxPageMatch[1], 10);
        const firstPage = parseInt((idxPageMatch[2].match(/\d+/) || ["0"])[0], 10);
        refs.push({ type: "index", num: idx, page: firstPage || null });
        return refs;
    }

    // "Source 5" or "5, 7" or "5"
    const nums = cleaned.match(/\d+/g);
    if (nums && /^(?:source\s*)?\d+(?:\s*,\s*(?:source\s*)?\d+)*$/i.test(cleaned)) {
        nums.forEach((n) => refs.push({ type: "index", num: parseInt(n, 10) }));
        return refs;
    }

    return null;
}

function buildCitationGroupHtml(tokenGroups, sources) {
    const chips = tokenGroups.map((ref) => {
        if (ref.type === "page") {
            return `<span class="cite-wrap"><button type="button" class="inline-cite is-unverified" data-page="${ref.page}" aria-label="Page ${ref.page} (unverified)">p.${ref.page}</button><span class="cite-popover" hidden><span class="cite-popover-head"><span>Page ${ref.page}</span><span>unverified</span></span><span>Not in retrieved passages</span></span></span>`;
        }
        const src = sources.find((s, idx) => (s.index || idx + 1) === ref.num);
        const unverified = !src;
        const pageNum = src ? src.page_number : ref.page;
        const label = pageNum ? `${ref.num} · p.${pageNum}` : `${ref.num}`;
        const title = src ? escapeHtml(src.filename || "Document") : "Unverified citation";
        const snippet = src ? escapeHtml((src.snippet || "").slice(0, 140)) : "Not in retrieved set for this answer.";
        const pageStr = pageNum ? `Page ${pageNum}` : "Source";
        return `<span class="cite-wrap"><button type="button" class="inline-cite${unverified ? " is-unverified" : ""}" data-cite="${ref.num}" aria-label="Citation ${ref.num}, ${pageStr}">${label}</button><span class="cite-popover" hidden><span class="cite-popover-head"><span>${title} · ${pageStr}</span>${unverified ? "<span>unverified</span>" : `<span class="text-link-btn">Open page</span>`}</span><span>${snippet}</span></span></span>`;
    });
    return `<span class="cite-group">${chips.join("")}</span>`;
}

function renderMarkdownSafe(rawText, sources = []) {
    const escaped = escapeHtml(rawText);
    const lines = escaped.split(/\r?\n/);
    const htmlParts = [];
    let listType = null;
    let i = 0;

    const closeList = () => {
        if (listType) {
            htmlParts.push(`</${listType}>`);
            listType = null;
        }
    };

    const formatCitations = (text) => {
        // Match runs of [ ... ] or full-width 【 ... 】
        return text.replace(/((?:(?:\[|【)[^\]】]{1,40}(?:\]|】)\s*)+)/g, (fullRun) => {
            const bracketMatches = [...fullRun.matchAll(/(?:\[|【)([^\]】]+)(?:\]|】)/g)];
            const collected = [];
            for (const m of bracketMatches) {
                const parsed = parseCitationTokens(m[1], sources);
                if (!parsed || parsed.length === 0) return fullRun;
                collected.push(...parsed);
            }
            return buildCitationGroupHtml(collected, sources);
        });
    };

    const formatInline = (line) => {
        let out = line
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/\*(.+?)\*/g, "<em>$1</em>")
            .replace(/`([^`]+)`/g, "<code>$1</code>");
        return formatCitations(out);
    };

    while (i < lines.length) {
        const line = lines[i];

        if (line.trim().startsWith("```")) {
            closeList();
            const lang = line.trim().slice(3).trim() || "text";
            i++;
            const codeLines = [];
            while (i < lines.length && !lines[i].trim().startsWith("```")) {
                codeLines.push(lines[i]);
                i++;
            }
            htmlParts.push(
                `<div class="code-block"><div class="code-block-header"><span>${lang}</span><button type="button" class="code-copy-btn">Copy</button></div><pre><code>${codeLines.join("\n")}</code></pre></div>`
            );
            i++;
            continue;
        }

        if (
            line.trim().startsWith("|") &&
            i + 1 < lines.length &&
            /^\s*\|?[\s:-]+\|/.test(lines[i + 1])
        ) {
            closeList();
            const tableLines = [];
            while (i < lines.length && lines[i].trim().startsWith("|")) {
                tableLines.push(lines[i].trim());
                i++;
            }
            const parseRow = (rowStr) => rowStr.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
            const headers = parseRow(tableLines[0]);
            const bodyRows = tableLines.slice(2).map(parseRow);

            let tableHtml = '<div class="table-wrap"><div class="table-toolbar">' +
                '<button type="button" class="table-export-btn" data-export="csv">Download CSV</button>' +
                '<button type="button" class="table-export-btn" data-export="json">Copy JSON</button>' +
                '</div><table class="md-table"><thead><tr>';
            headers.forEach((h) => { tableHtml += `<th>${formatInline(h)}</th>`; });
            tableHtml += "</tr></thead><tbody>";
            bodyRows.forEach((row) => {
                tableHtml += "<tr>";
                headers.forEach((_, colIdx) => { tableHtml += `<td>${formatInline(row[colIdx] || "")}</td>`; });
                tableHtml += "</tr>";
            });
            tableHtml += "</tbody></table></div>";
            htmlParts.push(tableHtml);
            continue;
        }

        const headingMatch = line.match(/^(#{1,3})\s+(.+)$/);
        if (headingMatch) {
            closeList();
            const lvl = headingMatch[1].length;
            htmlParts.push(`<h${lvl}>${formatInline(headingMatch[2])}</h${lvl}>`);
            i++;
            continue;
        }

        const quoteMatch = line.match(/^&gt;\s*(.+)$/);
        if (quoteMatch) {
            closeList();
            htmlParts.push(`<blockquote>${formatInline(quoteMatch[1])}</blockquote>`);
            i++;
            continue;
        }

        const bulletMatch = line.match(/^\s*[-*]\s+(.+)$/);
        if (bulletMatch) {
            if (listType !== "ul") {
                closeList();
                htmlParts.push("<ul>");
                listType = "ul";
            }
            htmlParts.push(`<li>${formatInline(bulletMatch[1])}</li>`);
            i++;
            continue;
        }

        const orderedMatch = line.match(/^\s*\d+\.\s+(.+)$/);
        if (orderedMatch) {
            if (listType !== "ol") {
                closeList();
                htmlParts.push("<ol>");
                listType = "ol";
            }
            htmlParts.push(`<li>${formatInline(orderedMatch[1])}</li>`);
            i++;
            continue;
        }

        closeList();
        if (line.trim() !== "") {
            htmlParts.push(`<p>${formatInline(line)}</p>`);
        }
        i++;
    }

    closeList();
    return htmlParts.join("") || `<p>${escaped}</p>`;
}

// ============================================================================
// Coherent Document & Composer State
// ============================================================================

function saveSelectedDocsToStorage() {
    localStorage.setItem("talktopdf-selected-docs", JSON.stringify([...selectedDocumentIds]));
}

function updateChatAvailability() {
    const selectedDocs = documents.filter((d) => selectedDocumentIds.has(d.document_id));
    const count = selectedDocs.length;
    const hasDocs = count > 0;
    const totalPages = selectedDocs.reduce((sum, d) => sum + (d.page_count || 0), 0);

    // Header switcher chip + document title
    docSwitcherBtn.classList.remove("is-active", "is-warning");
    if (hasDocs) {
        docSwitcherBtn.classList.add("is-active");
        const firstName = getDocDisplayName(selectedDocs[0]);
        const label = count === 1
            ? `${middleEllipsis(firstName, 30)} · ${totalPages} pages`
            : `${count} documents · ${totalPages} pages`;
        docSwitcherLabel.textContent = label;
        docSwitcherBtn.title = selectedDocs.map((d) => getDocDisplayName(d)).join(", ");
        document.title = `${count === 1 ? firstName : `${count} PDFs`} — Talk to PDF`;
    } else if (activeConversationId || chatHistory.length > 0) {
        docSwitcherBtn.classList.add("is-warning");
        const pastLabel = activeConversationDocName
            ? `Past chat — ${middleEllipsis(activeConversationDocName, 20)} not selected`
            : "Past chat — no document selected";
        docSwitcherLabel.textContent = pastLabel;
        docSwitcherBtn.title = "Select a document to continue asking questions";
        document.title = "Talk to PDF";
    } else {
        docSwitcherLabel.textContent = "No document";
        docSwitcherBtn.title = "Select or upload a PDF";
        document.title = "Talk to PDF";
    }

    // Sidebar actions
    libraryActions.hidden = !hasDocs;
    libraryCompareBtn.hidden = count < 2;
    compareToggleWrap.hidden = count < 2;
    if (count < 2) compareModeCheckbox.checked = false;

    // Composer scope chips
    composerScopeChips.innerHTML = "";
    selectedDocs.forEach((doc) => {
        const chip = document.createElement("span");
        chip.classList.add("scope-chip");
        const name = getDocDisplayName(doc);
        chip.innerHTML = `<span>${escapeHtml(middleEllipsis(name, 22))}</span>`;
        const rm = document.createElement("button");
        rm.type = "button";
        rm.textContent = "×";
        rm.setAttribute("aria-label", `Deselect ${name}`);
        rm.addEventListener("click", () => {
            selectedDocumentIds.delete(doc.document_id);
            saveSelectedDocsToStorage();
            renderDocumentList();
        });
        chip.appendChild(rm);
        composerScopeChips.appendChild(chip);
    });
    const addScopeBtn = document.createElement("button");
    addScopeBtn.type = "button";
    addScopeBtn.classList.add("scope-chip", "scope-chip-add");
    addScopeBtn.textContent = hasDocs ? "+ Add document" : "+ Choose document";
    addScopeBtn.addEventListener("click", (e) => togglePopover(docSwitcherPopover, docSwitcherBtn));
    composerScopeChips.appendChild(addScopeBtn);

    // No-doc banner in composer
    if (!hasDocs && (activeConversationId || chatHistory.length > 0)) {
        noDocBanner.hidden = false;
        noDocBannerText.textContent = activeConversationDocName
            ? `Viewing a past chat — "${activeConversationDocName}" is no longer selected.`
            : "Viewing a past chat — select a document to ask follow-ups.";
    } else {
        noDocBanner.hidden = true;
    }

    // Composer placeholder & state description
    if (!hasDocs) {
        questionInput.placeholder = documents.length
            ? "Choose a document first to ask a question..."
            : "Upload a PDF first to ask a question...";
        composerStateDesc.textContent = "No document is currently selected.";
    } else {
        questionInput.placeholder = count === 1
            ? `Ask about ${getDocDisplayName(selectedDocs[0])}...`
            : `Ask across ${count} selected PDFs...`;
        composerStateDesc.textContent = "";
    }

    updateSendButtonState();
    renderDocSwitcherPopover();
}

function updateSendButtonState() {
    const isStreaming = currentStreamController !== null;
    const hasText = questionInput.value.trim().length > 0;
    const sendIcon = askButton.querySelector(".icon-send");
    const stopIcon = askButton.querySelector(".icon-stop");

    if (isStreaming) {
        askButton.disabled = false;
        askButton.setAttribute("aria-label", "Stop generating");
        askButton.title = "Stop generating";
        sendIcon.hidden = true;
        stopIcon.hidden = false;
    } else {
        askButton.disabled = !hasText;
        askButton.setAttribute("aria-label", "Send question");
        askButton.title = hasText ? "Send question" : "Type a question first";
        sendIcon.hidden = false;
        stopIcon.hidden = true;
    }
}

function renderDocSwitcherPopover() {
    if (!docSwitcherList) return;
    if (!documents.length) {
        docSwitcherList.innerHTML = '<p class="library-empty">No PDFs uploaded yet.</p>';
        docSwitcherSelectAll.hidden = true;
        return;
    }
    docSwitcherSelectAll.hidden = false;
    docSwitcherSelectAll.textContent = selectedDocumentIds.size === documents.length ? "Select none" : "Select all";

    docSwitcherList.innerHTML = "";
    documents.forEach((doc) => {
        const checked = selectedDocumentIds.has(doc.document_id);
        const row = document.createElement("label");
        row.classList.add("menu-item");
        row.style.display = "flex";
        row.style.alignItems = "center";
        row.style.gap = "8px";

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = checked;
        cb.addEventListener("change", () => {
            if (cb.checked) selectedDocumentIds.add(doc.document_id);
            else selectedDocumentIds.delete(doc.document_id);
            saveSelectedDocsToStorage();
            renderDocumentList();
        });

        const span = document.createElement("span");
        span.textContent = `${middleEllipsis(getDocDisplayName(doc), 26)} (${doc.page_count}p)`;
        row.appendChild(cb);
        row.appendChild(span);
        docSwitcherList.appendChild(row);
    });
}

docSwitcherSelectAll.addEventListener("click", () => {
    if (selectedDocumentIds.size === documents.length) selectedDocumentIds.clear();
    else documents.forEach((d) => selectedDocumentIds.add(d.document_id));
    saveSelectedDocsToStorage();
    renderDocumentList();
});

docSwitcherBtn.addEventListener("click", () => togglePopover(docSwitcherPopover, docSwitcherBtn));
ragInfoBtn.addEventListener("click", () => togglePopover(ragInfoPopover, ragInfoBtn));
exportMenuBtn.addEventListener("click", () => togglePopover(exportMenu, exportMenuBtn));
headerMoreBtn.addEventListener("click", () => togglePopover(headerMoreMenu, headerMoreBtn));
kbdHelpBtn.addEventListener("click", () => togglePopover(kbdHelpPopover, kbdHelpBtn));
chooseDocBtn.addEventListener("click", () => {
    setSidebarCollapsed(false);
    switchSidebarTab("library");
});

// ============================================================================
// Onboarding & Empty State
// ============================================================================

function renderEmptyChat() {
    const selectedDocs = documents.filter((d) => selectedDocumentIds.has(d.document_id));
    const hasDocs = selectedDocs.length > 0;

    if (!documents.length && !conversations.length) {
        chatMessages.innerHTML = `
            <div id="empty-chat" class="empty-chat">
                <h1 class="empty-chat-title">A quiet reading room for your PDFs</h1>
                <p class="empty-chat-desc">Upload a document to ask grounded questions, inspect inline citations, and preview exact pages.</p>
                <div class="onboarding-steps">
                    <div class="onboarding-card"><span class="onboarding-num">1</span><h2>Add a PDF</h2><p>Drop a text or scanned PDF into the sidebar.</p></div>
                    <div class="onboarding-card"><span class="onboarding-num">2</span><h2>Ask anything</h2><p>Get streaming answers with Hybrid BM25 + vector search.</p></div>
                    <div class="onboarding-card"><span class="onboarding-num">3</span><h2>Check sources</h2><p>Click any citation chip to inspect the exact page.</p></div>
                </div>
                <div class="starter-prompts">
                    <button type="button" id="onboarding-choose-btn" class="primary-button">Choose PDF</button>
                </div>
            </div>
        `;
        $("onboarding-choose-btn")?.addEventListener("click", () => {
            setSidebarCollapsed(false);
            switchSidebarTab("library");
            uploadForm.hidden = false;
            toggleUploadBtn.setAttribute("aria-expanded", "true");
            fileInput.click();
        });
        return;
    }

    const firstDocName = hasDocs ? getDocDisplayName(selectedDocs[0]) : "";
    chatMessages.innerHTML = `
        <div id="empty-chat" class="empty-chat">
            <h1 class="empty-chat-title">${hasDocs ? escapeHtml(middleEllipsis(firstDocName, 40)) : "Ask anything about your PDFs"}</h1>
            <p class="empty-chat-desc">${hasDocs ? "Pick a starter question below or type your own." : "Select a document in the sidebar to begin."}</p>
            <div id="starter-prompts" class="starter-prompts" ${hasDocs ? "" : "hidden"}>
                <button type="button" class="prompt-chip" data-prompt="Summarize this document.">Summarize this document</button>
                <button type="button" class="prompt-chip" data-prompt="What are the key takeaways?">Key takeaways</button>
                <button type="button" class="prompt-chip" data-prompt="Explain page 1 in plain terms.">Explain page 1</button>
                <button type="button" id="starter-brief-btn" class="prompt-chip">Executive Brief</button>
            </div>
        </div>
    `;
    $("starter-brief-btn")?.addEventListener("click", () => insightsButton.click());
}

// ============================================================================
// Upload Drawer + Staged Stepper
// ============================================================================

toggleUploadBtn.addEventListener("click", () => {
    const nextHidden = !uploadForm.hidden;
    uploadForm.hidden = nextHidden;
    toggleUploadBtn.setAttribute("aria-expanded", String(!nextHidden));
});

function setUploadStep(activeStep) {
    const order = ["upload", "extract", "index", "ready"];
    const idx = order.indexOf(activeStep);
    document.querySelectorAll(".step-dot").forEach((el) => {
        const sIdx = order.indexOf(el.dataset.step);
        el.classList.toggle("done", sIdx < idx);
        el.classList.toggle("active", sIdx === idx);
    });
}

function resetFileSelection() {
    fileInput.value = "";
    selectedFileInfo.hidden = true;
    uploadButton.hidden = true;
    uploadButton.disabled = true;
    uploadButton.querySelector(".btn-spinner").hidden = true;
    uploadButton.querySelector(".btn-text").textContent = "Upload & Process PDF";
    uploadStatus.hidden = true;
    uploadStatus.textContent = "";
}

function handleSelectedFile(file) {
    if (!file) { resetFileSelection(); return; }
    const lowerName = file.name.toLowerCase();
    const isPdf = lowerName.endsWith(".pdf");
    const isZip = lowerName.endsWith(".zip");
    if (!isPdf && !isZip) {
        uploadForm.hidden = false;
        toggleUploadBtn.setAttribute("aria-expanded", "true");
        uploadStatus.hidden = false;
        uploadStatus.className = "upload-status status-error";
        uploadStatus.textContent = "Only PDF or ZIP files are allowed.";
        return;
    }
    const limit = isZip ? MAX_ZIP_BYTES : MAX_PDF_BYTES;
    if (file.size > limit) {
        uploadForm.hidden = false;
        toggleUploadBtn.setAttribute("aria-expanded", "true");
        uploadStatus.hidden = false;
        uploadStatus.className = "upload-status status-error";
        uploadStatus.textContent = isZip
            ? "ZIP archive exceeds the 10 MB upload limit."
            : "PDF exceeds the 10 MB size limit.";
        return;
    }
    uploadForm.hidden = false;
    toggleUploadBtn.setAttribute("aria-expanded", "true");
    uploadStatus.hidden = true;
    selectedFileName.textContent = file.name;
    selectedFileSize.textContent = formatBytes(file.size);
    selectedFileInfo.hidden = false;
    uploadButton.hidden = false;
    uploadButton.disabled = false;
}

fileInput.addEventListener("change", () => handleSelectedFile(fileInput.files[0]));
clearSelectedFileBtn.addEventListener("click", resetFileSelection);
dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
});

["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => { e.preventDefault(); dropzone.classList.add("drag-over"); });
    sidebar.addEventListener(evt, (e) => { e.preventDefault(); sidebarDropOverlay.hidden = false; });
});
["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => { e.preventDefault(); dropzone.classList.remove("drag-over"); });
    sidebar.addEventListener(evt, (e) => {
        if (evt === "drop" || !sidebar.contains(e.relatedTarget)) sidebarDropOverlay.hidden = true;
    });
});
[dropzone, sidebar].forEach((target) => {
    target.addEventListener("drop", (e) => {
        const files = e.dataTransfer?.files;
        if (!files || !files.length) return;
        const dt = new DataTransfer();
        dt.items.add(files[0]);
        fileInput.files = dt.files;
        handleSelectedFile(files[0]);
    });
});

cancelUploadBtn.addEventListener("click", () => {
    if (activeUploadXhr) {
        activeUploadXhr.abort();
        activeUploadXhr = null;
    }
    if (activeUploadPoll) {
        clearTimeout(activeUploadPoll.timer);
        activeUploadPoll.cancelled = true;
        activeUploadPoll = null;
        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        uploadButton.disabled = false;
        uploadButton.querySelector(".btn-spinner").hidden = true;
        uploadButton.querySelector(".btn-text").textContent = "Upload & Process PDF";
        uploadStatus.hidden = false;
        uploadStatus.className = "upload-status";
        uploadStatus.textContent = "Upload continues in the background. Refresh the library to see the document when ready.";
        showToast("Stopped tracking upload progress");
    }
});

uploadForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const file = fileInput.files[0];
    if (!file) return;

    const formData = new FormData();
    formData.append("file", file);

    uploadButton.disabled = true;
    uploadButton.querySelector(".btn-spinner").hidden = false;
    uploadButton.querySelector(".btn-text").textContent = "Processing...";
    uploadProgressWrap.hidden = false;
    uploadProgressBar.classList.remove("indeterminate");
    uploadProgressBar.style.width = "0%";
    uploadProgressLabel.textContent = "Uploading PDF...";
    setUploadStep("upload");
    uploadStatus.hidden = true;

    const failUpload = (msg) => {
        activeUploadXhr = null;
        if (activeUploadPoll) {
            clearTimeout(activeUploadPoll.timer);
            activeUploadPoll.cancelled = true;
            activeUploadPoll = null;
        }
        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        uploadButton.disabled = false;
        uploadButton.querySelector(".btn-spinner").hidden = true;
        uploadButton.querySelector(".btn-text").textContent = "Retry Upload";
        uploadStatus.hidden = false;
        uploadStatus.className = "upload-status status-error";
        uploadStatus.textContent = msg;
    };

    const completeUpload = async (documentId) => {
        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        uploadProgressBar.style.width = "100%";
        setUploadStep("ready");
        resetFileSelection();
        uploadForm.hidden = true;
        toggleUploadBtn.setAttribute("aria-expanded", "false");
        if (documentId) {
            selectedDocumentIds.add(documentId);
            localStorage.setItem("talktopdf-selected-docs", JSON.stringify([...selectedDocumentIds]));
        }
        showToast("PDF indexed and selected");
        await loadDocuments(documentId);
        if (chatHistory.length === 0) renderEmptyChat();
        questionInput.focus();
    };

    const applyJobProgress = (job) => {
        const rawProgress = Number(job.progress);
        const progress = Number.isFinite(rawProgress) ? Math.max(0, Math.min(100, rawProgress)) : 0;
        uploadProgressLabel.textContent = job.message || "Processing PDF...";
        if (job.status === "queued") {
            uploadProgressBar.classList.add("indeterminate");
            uploadProgressBar.style.width = "0%";
            setUploadStep("upload");
            return;
        }
        uploadProgressBar.classList.remove("indeterminate");
        uploadProgressBar.style.width = `${Math.max(4, progress)}%`;
        if (job.stage === "extracting" || job.stage === "chunking") {
            setUploadStep("extract");
        } else if (["embedding", "saving", "indexing", "ready"].includes(job.stage)) {
            setUploadStep("index");
        }
        if (job.status === "completed") setUploadStep("ready");
    };

    const pollJob = async (jobId) => {
        const pollState = activeUploadPoll;
        if (!pollState || pollState.cancelled || pollState.jobId !== jobId) return;
        try {
            const resp = await fetch(`/jobs/${encodeURIComponent(jobId)}`, { cache: "no-store" });
            let job = {};
            try { job = await resp.json(); } catch {}
            if (!resp.ok) throw new Error(job.error || `Job status failed (${resp.status}).`);
            if (!activeUploadPoll || activeUploadPoll.cancelled || activeUploadPoll.jobId !== jobId) return;
            pollState.errors = 0;
            applyJobProgress(job);
            if (job.status === "completed") {
                activeUploadPoll = null;
                const documentId = job.document_id || job.result?.document_id;
                await completeUpload(documentId);
                return;
            }
            if (job.status === "failed") {
                failUpload(job.error || "PDF processing failed.");
                return;
            }
            pollState.timer = setTimeout(() => pollJob(jobId), 600);
        } catch (err) {
            if (!activeUploadPoll || activeUploadPoll.cancelled) return;
            pollState.errors += 1;
            if (pollState.errors >= 5) {
                failUpload(err instanceof Error ? err.message : "Unable to check ingestion status.");
                return;
            }
            pollState.timer = setTimeout(() => pollJob(jobId), 1500);
        }
    };

    const xhr = new XMLHttpRequest();
    activeUploadXhr = xhr;
    xhr.open("POST", "/upload");

    xhr.upload.addEventListener("progress", (ev) => {
        if (ev.lengthComputable) {
            const pct = Math.round((ev.loaded / ev.total) * 100);
            uploadProgressBar.style.width = `${pct}%`;
            if (pct >= 100) {
                uploadProgressBar.classList.add("indeterminate");
                uploadProgressLabel.textContent = "Queuing PDF for processing...";
                setUploadStep("extract");
                setTimeout(() => {
                    if (activeUploadXhr === xhr) {
                        uploadProgressLabel.textContent = "Indexing chunks...";
                        setUploadStep("index");
                    }
                }, 1200);
            } else {
                uploadProgressLabel.textContent = `Uploading (${pct}%)`;
            }
        }
    });

    xhr.onload = async () => {
        activeUploadXhr = null;

        let result = {};
        try { result = JSON.parse(xhr.responseText || "{}"); } catch {}

        if (xhr.status === 401) {
            window.location.assign("/login");
            return;
        }

        if (xhr.status < 200 || xhr.status >= 300) {
            failUpload(result.error || `Upload failed (${xhr.status}).`);
            return;
        }

        if (xhr.status === 202 && result.job_id) {
            uploadProgressBar.classList.add("indeterminate");
            uploadProgressBar.style.width = "0%";
            uploadProgressLabel.textContent = result.message || "Queued for processing...";
            setUploadStep("upload");
            activeUploadPoll = {
                jobId: result.job_id,
                timer: null,
                cancelled: false,
                errors: 0,
            };
            pollJob(result.job_id);
            return;
        }

        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        setUploadStep("ready");
        resetFileSelection();
        uploadForm.hidden = true;
        toggleUploadBtn.setAttribute("aria-expanded", "false");
        if (Array.isArray(result.documents) && result.documents.length > 0) {
            result.documents.forEach((d) => selectedDocumentIds.add(d.document_id));
            localStorage.setItem("talktopdf-selected-docs", JSON.stringify([...selectedDocumentIds]));
            const errCount = Array.isArray(result.errors) ? result.errors.length : 0;
            const msg = errCount > 0
                ? `Indexed ${result.documents.length} PDF(s) from ZIP (${errCount} skipped)`
                : `Indexed ${result.documents.length} PDF(s) from ZIP`;
            showToast(msg);
            await loadDocuments(result.documents[0].document_id);
        } else {
            showToast("PDF indexed and selected");
            await loadDocuments(result.document_id);
        }
        if (chatHistory.length === 0) renderEmptyChat();
        questionInput.focus();
    };

    xhr.onerror = () => failUpload("Network error while uploading PDF.");
    xhr.onabort = () => failUpload("Upload cancelled.");
    xhr.send(formData);
});

// ============================================================================
// Document Library (Thumbnails, Selection, Overflow Menu)
// ============================================================================

function openDocOverflowMenu(doc, triggerBtn) {
    const existing = $("dynamic-overflow-menu");
    if (existing) closeLayer(existing);

    const menu = document.createElement("div");
    menu.id = "dynamic-overflow-menu";
    menu.classList.add("menu-panel");
    menu.setAttribute("role", "menu");
    const rect = triggerBtn.getBoundingClientRect();
    menu.style.position = "fixed";
    menu.style.top = `${rect.bottom + 4}px`;
    menu.style.left = `${Math.min(rect.left, window.innerWidth - 200)}px`;
    menu.style.right = "auto";

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.classList.add("menu-item");
    renameBtn.setAttribute("role", "menuitem");
    renameBtn.textContent = "Rename";
    renameBtn.addEventListener("click", () => {
        closeLayer(menu);
        openRenameDialog("Rename document", getDocDisplayName(doc), async (newName) => {
            renamedDocs[doc.document_id] = newName;
            localStorage.setItem("talktopdf-doc-names", JSON.stringify(renamedDocs));
            doc.filename = newName;
            renderDocumentList();
            try {
                await fetch(`/documents/${encodeURIComponent(doc.document_id)}`, {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ filename: newName }),
                });
            } catch {
                showToast("Renamed locally; server sync failed.", { type: "error" });
            }
        }, triggerBtn);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.classList.add("menu-item", "menu-item-danger");
    delBtn.setAttribute("role", "menuitem");
    delBtn.textContent = "Delete";
    delBtn.addEventListener("click", () => {
        closeLayer(menu);
        openConfirm(`Delete "${getDocDisplayName(doc)}" and its indexed vectors?`, () => {
            deleteDocumentById(doc.document_id);
        }, triggerBtn);
    });

    menu.appendChild(renameBtn);
    menu.appendChild(delBtn);
    document.body.appendChild(menu);
    openLayer(menu, { trigger: triggerBtn, isModal: false, onClose: () => menu.remove() });
}

function renderDocumentList() {
    if (!documents.length) {
        libraryMetaRow.hidden = true;
        documentList.innerHTML = '<div class="library-empty">No PDFs yet — click "+ Add PDF" above or drop a file here.</div>';
        updateChatAvailability();
        return;
    }

    libraryMetaRow.hidden = false;
    selectedCountBadge.textContent = `${selectedDocumentIds.size} of ${documents.length} selected`;
    librarySelectToggle.textContent = selectedDocumentIds.size === documents.length ? "Select none" : "Select all";

    documentList.innerHTML = "";
    documents.forEach((doc) => {
        const isSelected = selectedDocumentIds.has(doc.document_id);
        const name = getDocDisplayName(doc);

        const item = document.createElement("div");
        item.classList.add("doc-item");
        if (isSelected) item.classList.add("selected");

        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.classList.add("doc-checkbox");
        checkbox.checked = isSelected;
        checkbox.setAttribute("aria-label", `Select ${name}`);

        const thumb = document.createElement("img");
        thumb.classList.add("doc-thumb");
        thumb.loading = "lazy";
        thumb.alt = "";
        thumb.src = `/documents/${encodeURIComponent(doc.document_id)}/page/1?dpi=60`;
        thumb.addEventListener("error", () => {
            const fallback = document.createElement("span");
            fallback.classList.add("doc-thumb-fallback");
            fallback.setAttribute("aria-hidden", "true");
            fallback.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;
            thumb.replaceWith(fallback);
        });

        const info = document.createElement("div");
        info.classList.add("doc-info");

        const nameEl = document.createElement("div");
        nameEl.classList.add("doc-name");
        nameEl.textContent = middleEllipsis(name, 26);
        nameEl.title = name;

        const dateStr = formatRelativeTime(doc.uploaded_at);
        const metaEl = document.createElement("div");
        metaEl.classList.add("doc-meta-line");
        metaEl.innerHTML = `<span class="status-dot-sm" title="Indexed"></span><span>${doc.page_count}p${dateStr ? ` · ${dateStr}` : ""}</span>`;

        info.appendChild(nameEl);
        info.appendChild(metaEl);

        const toggleSelection = () => {
            if (selectedDocumentIds.has(doc.document_id)) selectedDocumentIds.delete(doc.document_id);
            else selectedDocumentIds.add(doc.document_id);
            saveSelectedDocsToStorage();
            renderDocumentList();
        };

        checkbox.addEventListener("change", toggleSelection);
        info.addEventListener("click", toggleSelection);

        const moreBtn = document.createElement("button");
        moreBtn.type = "button";
        moreBtn.classList.add("overflow-btn");
        moreBtn.setAttribute("aria-label", `Actions for ${name}`);
        moreBtn.setAttribute("aria-haspopup", "menu");
        moreBtn.title = "More options";
        moreBtn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>`;
        moreBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            openDocOverflowMenu(doc, moreBtn);
        });

        item.appendChild(checkbox);
        item.appendChild(thumb);
        item.appendChild(info);
        item.appendChild(moreBtn);
        documentList.appendChild(item);
    });

    updateChatAvailability();
}

librarySelectToggle.addEventListener("click", () => {
    if (selectedDocumentIds.size === documents.length) selectedDocumentIds.clear();
    else documents.forEach((d) => selectedDocumentIds.add(d.document_id));
    saveSelectedDocsToStorage();
    renderDocumentList();
});

async function loadDocuments(selectId = null) {
    documentList.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
    try {
        const resp = await fetch("/documents");
        if (!resp.ok) throw new Error();
        const data = await resp.json();
        documents = data.documents || [];

        const validIds = new Set(documents.map((d) => d.document_id));
        selectedDocumentIds = new Set([...selectedDocumentIds].filter((id) => validIds.has(id)));
        if (selectId && validIds.has(selectId)) selectedDocumentIds.add(selectId);
        else if (selectedDocumentIds.size === 0 && documents.length > 0 && !activeConversationId) {
            selectedDocumentIds.add(documents[0].document_id);
        }
        saveSelectedDocsToStorage();
        renderDocumentList();
    } catch {
        documentList.innerHTML = "";
        const err = document.createElement("div");
        err.classList.add("state-error-box");
        err.innerHTML = '<span>Failed to load library.</span><button type="button" class="secondary-button">Retry</button>';
        err.querySelector("button").addEventListener("click", () => loadDocuments(selectId));
        documentList.appendChild(err);
        updateChatAvailability();
    }
}

async function deleteDocumentById(documentId) {
    try {
        const resp = await fetch(`/documents/${encodeURIComponent(documentId)}`, { method: "DELETE" });
        if (!resp.ok) throw new Error();
        selectedDocumentIds.delete(documentId);
        saveSelectedDocsToStorage();
        await loadDocuments();
        if (selectedDocumentIds.size === 0) insightsBanner.hidden = true;
        showToast("Document deleted");
    } catch {
        showToast("Failed to delete document.", { type: "error" });
    }
}

// ============================================================================
// Chats List (Pinned, Grouped, Search, Overflow Menu, Undo Delete)
// ============================================================================

function openChatOverflowMenu(conv, triggerBtn) {
    const existing = $("dynamic-overflow-menu");
    if (existing) closeLayer(existing);

    const menu = document.createElement("div");
    menu.id = "dynamic-overflow-menu";
    menu.classList.add("menu-panel");
    menu.setAttribute("role", "menu");
    const rect = triggerBtn.getBoundingClientRect();
    menu.style.position = "fixed";
    menu.style.top = `${rect.bottom + 4}px`;
    menu.style.left = `${Math.min(rect.left, window.innerWidth - 200)}px`;
    menu.style.right = "auto";

    const isPinned = pinnedChatIds.has(conv.id);
    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.classList.add("menu-item");
    pinBtn.setAttribute("role", "menuitem");
    pinBtn.textContent = isPinned ? "Unpin" : "Pin to top";
    pinBtn.addEventListener("click", () => {
        closeLayer(menu);
        if (isPinned) pinnedChatIds.delete(conv.id);
        else pinnedChatIds.add(conv.id);
        localStorage.setItem("talktopdf-pinned-chats", JSON.stringify([...pinnedChatIds]));
        renderConversationList();
    });

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.classList.add("menu-item");
    renameBtn.setAttribute("role", "menuitem");
    renameBtn.textContent = "Rename";
    renameBtn.addEventListener("click", () => {
        closeLayer(menu);
        openRenameDialog("Rename chat", renamedChats[conv.id] || conv.title || "", async (val) => {
            renamedChats[conv.id] = val;
            localStorage.setItem("talktopdf-chat-names", JSON.stringify(renamedChats));
            conv.title = val;
            renderConversationList();
            try {
                await fetch(`/conversations/${encodeURIComponent(conv.id)}`, {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ title: val }),
                });
            } catch {
                showToast("Renamed locally; server sync failed.", { type: "error" });
            }
        }, triggerBtn);
    });

    const shareBtn = document.createElement("button");
    shareBtn.type = "button";
    shareBtn.classList.add("menu-item");
    shareBtn.setAttribute("role", "menuitem");
    shareBtn.textContent = "Share link";
    shareBtn.addEventListener("click", () => {
        closeLayer(menu);
        openShareModal(conv, triggerBtn);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.classList.add("menu-item", "menu-item-danger");
    delBtn.setAttribute("role", "menuitem");
    delBtn.textContent = "Delete";
    delBtn.addEventListener("click", () => {
        closeLayer(menu);
        scheduleDeleteConversation(conv);
    });

    menu.appendChild(pinBtn);
    menu.appendChild(renameBtn);
    menu.appendChild(shareBtn);
    menu.appendChild(delBtn);
    document.body.appendChild(menu);
    openLayer(menu, { trigger: triggerBtn, isModal: false, onClose: () => menu.remove() });
}

function renderConversationList() {
    chatSearchWrap.hidden = conversations.length <= 8;
    const q = chatSearchQuery.trim().toLowerCase();
    const filtered = q
        ? conversations.filter((c) => (renamedChats[c.id] || c.title || "").toLowerCase().includes(q))
        : conversations;

    if (!filtered.length) {
        conversationList.innerHTML = `<div class="library-empty">${q ? "No matching chats." : "No saved chats yet."}</div>`;
        return;
    }

    conversationList.innerHTML = "";
    const groups = { Pinned: [], Today: [], Yesterday: [], Earlier: [] };
    filtered.forEach((conv) => {
        if (pinnedChatIds.has(conv.id)) groups.Pinned.push(conv);
        else groups[getDateGroup(conv.updated_at)].push(conv);
    });

    ["Pinned", "Today", "Yesterday", "Earlier"].forEach((groupName) => {
        const items = groups[groupName];
        if (!items.length) return;
        const label = document.createElement("div");
        label.classList.add("conv-group-label");
        label.textContent = groupName;
        conversationList.appendChild(label);

        items.forEach((conv) => {
            const title = renamedChats[conv.id] || conv.title || "Untitled chat";
            const item = document.createElement("div");
            item.classList.add("conv-item");
            if (conv.id === activeConversationId) item.classList.add("active");

            const textCol = document.createElement("div");
            textCol.classList.add("conv-text-col");
            const titleEl = document.createElement("div");
            titleEl.classList.add("conv-title");
            titleEl.textContent = title;
            titleEl.title = title;
            const subEl = document.createElement("div");
            subEl.classList.add("conv-sub");
            subEl.textContent = formatRelativeTime(conv.updated_at);
            textCol.appendChild(titleEl);
            textCol.appendChild(subEl);

            const moreBtn = document.createElement("button");
            moreBtn.type = "button";
            moreBtn.classList.add("overflow-btn");
            moreBtn.setAttribute("aria-label", `Actions for chat ${title}`);
            moreBtn.setAttribute("aria-haspopup", "menu");
            moreBtn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>`;
            moreBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                openChatOverflowMenu(conv, moreBtn);
            });

            item.addEventListener("click", () => loadConversationById(conv.id));
            item.appendChild(textCol);
            item.appendChild(moreBtn);
            conversationList.appendChild(item);
        });
    });
}

chatSearchInput?.addEventListener("input", () => {
    chatSearchQuery = chatSearchInput.value;
    renderConversationList();
});

async function loadConversations() {
    conversationList.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
    try {
        const resp = await fetch("/conversations");
        if (!resp.ok) throw new Error();
        const data = await resp.json();
        conversations = (data.conversations || []).filter((c) => !pendingDeleteTimers.has(c.id));
        renderConversationList();
    } catch {
        conversationList.innerHTML = "";
        const err = document.createElement("div");
        err.classList.add("state-error-box");
        err.innerHTML = '<span>Unable to load chats.</span><button type="button" class="secondary-button">Retry</button>';
        err.querySelector("button").addEventListener("click", loadConversations);
        conversationList.appendChild(err);
    }
}

async function loadConversationById(convId) {
    try {
        const resp = await fetch(`/conversations/${encodeURIComponent(convId)}`);
        if (!resp.ok) throw new Error();
        const data = await resp.json();
        const msgs = data.messages || [];

        activeConversationId = convId;
        chatHistory = [];
        conversationLog = [];
        chatMessages.innerHTML = "";

        // Infer document context from sources if available
        let inferredDocId = null;
        let inferredDocName = null;
        for (const m of msgs) {
            if (Array.isArray(m.sources)) {
                for (const s of m.sources) {
                    if (s.document_id) inferredDocId = s.document_id;
                    if (s.filename) inferredDocName = s.filename;
                    if (inferredDocId) break;
                }
            }
            if (inferredDocId) break;
        }
        activeConversationDocName = inferredDocName;

        if (inferredDocId && documents.some((d) => d.document_id === inferredDocId)) {
            selectedDocumentIds.add(inferredDocId);
            saveSelectedDocsToStorage();
            renderDocumentList();
        } else {
            updateChatAvailability();
        }

        if (!msgs.length) {
            renderEmptyChat();
        } else {
            let pendingQ = "";
            msgs.forEach((m) => {
                if (m.role === "user") {
                    addMessage(m.content, "user-message");
                    chatHistory.push({ role: "user", content: m.content });
                    pendingQ = m.content;
                } else {
                    const aiMsg = addMessage("", "ai-message");
                    const srcs = m.sources || [];
                    aiMsg.innerHTML = renderMarkdownSafe(m.content || "", srcs);
                    const wrapper = aiMsg.closest(".message-wrapper");
                    attachAnswerControls(wrapper, m.content || "", m.groundedness || null, pendingQ, srcs);
                    if (srcs.length) addSources(wrapper, srcs);
                    chatHistory.push({ role: "assistant", content: m.content });
                    conversationLog.push({ question: pendingQ, answer: m.content, sources: srcs });
                }
            });
            exportMenuBtn.disabled = conversationLog.length === 0;
        }

        renderConversationList();
        chatMessages.scrollTop = chatMessages.scrollHeight;
        if (window.innerWidth <= 900) setSidebarCollapsed(true);
    } catch {
        showToast("Could not load conversation.", { type: "error" });
    }
}

function scheduleDeleteConversation(conv) {
    const convId = conv.id;
    const backup = [...conversations];
    conversations = conversations.filter((c) => c.id !== convId);
    if (activeConversationId === convId) startNewChat();
    else renderConversationList();

    const timer = setTimeout(async () => {
        pendingDeleteTimers.delete(convId);
        try {
            await fetch(`/conversations/${encodeURIComponent(convId)}`, { method: "DELETE" });
        } catch {
            showToast("Failed to delete chat on server.", { type: "error" });
        }
    }, 4500);

    pendingDeleteTimers.set(convId, timer);
    showToast("Chat deleted", {
        actionLabel: "Undo",
        duration: 4500,
        onAction: () => {
            clearTimeout(timer);
            pendingDeleteTimers.delete(convId);
            conversations = backup;
            renderConversationList();
        },
    });
}

function flushPendingDeletes() {
    for (const [convId, timer] of pendingDeleteTimers.entries()) {
        clearTimeout(timer);
        pendingDeleteTimers.delete(convId);
        try {
            fetch(`/conversations/${encodeURIComponent(convId)}`, {
                method: "DELETE",
                keepalive: true,
            });
        } catch {}
    }
}

window.addEventListener("pagehide", flushPendingDeletes);
window.addEventListener("beforeunload", flushPendingDeletes);

function startNewChat() {
    if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
    }
    questionInput.value = "";
    autoResizeTextarea();
    activeConversationId = null;
    activeConversationDocName = null;
    chatHistory = [];
    conversationLog = [];
    exportMenuBtn.disabled = true;
    renderEmptyChat();
    renderConversationList();
    updateChatAvailability();
}

newChatBtn.addEventListener("click", () => {
    startNewChat();
    if (window.innerWidth <= 900) setSidebarCollapsed(true);
    questionInput.focus();
});

// ============================================================================
// Source Viewer (Single Right-Hand Side Panel / Mobile Bottom Sheet)
// ============================================================================

function openSourceViewer(sourcesList, startIndex = 0, initialTab = "page", triggerEl = null) {
    if (!sourcesList || !sourcesList.length) return;
    viewerSources = sourcesList;
    viewerSourceIndex = Math.max(0, Math.min(startIndex, sourcesList.length - 1));
    viewerReturnFocusEl = triggerEl || document.activeElement;
    sourceViewer.hidden = false;
    switchViewerTab(initialTab);
    renderViewerContent();
    closeViewerBtn.focus();
}

function closeSourceViewer() {
    sourceViewer.hidden = true;
    if (viewerReturnFocusEl && document.contains(viewerReturnFocusEl)) {
        viewerReturnFocusEl.focus();
    }
    viewerReturnFocusEl = null;
}

function switchViewerTab(tab) {
    const isPage = tab === "page";
    viewerTabPage.classList.toggle("active", isPage);
    viewerTabPage.setAttribute("aria-selected", String(isPage));
    viewerTabPassage.classList.toggle("active", !isPage);
    viewerTabPassage.setAttribute("aria-selected", String(!isPage));
    viewerPagePane.hidden = !isPage;
    viewerPassagePane.hidden = isPage;
}

function renderViewerContent() {
    const src = viewerSources[viewerSourceIndex];
    if (!src) return;
    viewerDocId = src.document_id || [...selectedDocumentIds][0] || null;
    viewerPage = src.page_number || 1;
    const docObj = documents.find((d) => d.document_id === viewerDocId);
    const totalPages = docObj?.page_count;

    viewerDocTitle.textContent = src.filename || (docObj ? getDocDisplayName(docObj) : "Source");
    viewerPageIndicator.textContent = totalPages ? `p. ${viewerPage} of ${totalPages}` : `p. ${viewerPage}`;
    viewerPassageText.textContent = src.snippet || "No passage snippet available.";

    viewerPrevBtn.disabled = viewerSourceIndex <= 0 && viewerPage <= 1;
    viewerNextBtn.disabled = viewerSourceIndex >= viewerSources.length - 1 && (!totalPages || viewerPage >= totalPages);

    if (viewerDocId) {
        const highlightParam = src.snippet ? `?highlight=${encodeURIComponent(src.snippet)}` : "";
        const nextUrl = `/documents/${encodeURIComponent(viewerDocId)}/page/${viewerPage}${highlightParam}`;
        viewerPageImg.hidden = false;
        if (viewerPageImg.getAttribute("src") === nextUrl && viewerPageImg.complete && viewerPageImg.naturalWidth > 0) {
            viewerImgSkeleton.hidden = true;
            return;
        }
        viewerImgSkeleton.hidden = false;
        viewerPageImg.style.opacity = "0";
        viewerPageImg.onload = () => {
            viewerImgSkeleton.hidden = true;
            viewerPageImg.style.opacity = "1";
        };
        viewerPageImg.onerror = () => {
            viewerImgSkeleton.hidden = true;
            viewerPageImg.hidden = true;
            showToast("Unable to load PDF page preview.", { type: "error" });
        };
        viewerPageImg.src = nextUrl;
    }
}

closeViewerBtn.addEventListener("click", closeSourceViewer);
viewerTabPage.addEventListener("click", () => switchViewerTab("page"));
viewerTabPassage.addEventListener("click", () => switchViewerTab("passage"));
viewerPrevBtn.addEventListener("click", () => {
    if (viewerSourceIndex > 0) {
        viewerSourceIndex--;
        renderViewerContent();
    } else if (viewerPage > 1 && viewerDocId) {
        viewerPage--;
        viewerSources[viewerSourceIndex] = { ...viewerSources[viewerSourceIndex], page_number: viewerPage };
        renderViewerContent();
    }
});
viewerNextBtn.addEventListener("click", () => {
    if (viewerSourceIndex < viewerSources.length - 1) {
        viewerSourceIndex++;
        renderViewerContent();
    } else if (viewerDocId) {
        viewerPage++;
        viewerSources[viewerSourceIndex] = { ...viewerSources[viewerSourceIndex], page_number: viewerPage };
        renderViewerContent();
    }
});

document.querySelectorAll(".zoom-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
        viewerZoom = btn.dataset.zoom;
        document.querySelectorAll(".zoom-btn").forEach((b) => b.classList.toggle("active", b === btn));
        viewerPageImg.className = "viewer-page-img" + (viewerZoom === "100" ? " zoom-100" : viewerZoom === "150" ? " zoom-150" : "");
    });
});

viewerCopyQuote.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(viewerPassageText.textContent || "");
        showToast("Quote copied");
    } catch {
        showToast("Copy failed", { type: "error" });
    }
});

viewerAskPassage.addEventListener("click", () => {
    const quote = (viewerPassageText.textContent || "").slice(0, 160);
    questionInput.value = `Explain this passage from page ${viewerPage}: "${quote}"`;
    autoResizeTextarea();
    updateSendButtonState();
    questionInput.focus();
});

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !sourceViewer.hidden && layerStack.length === 0) {
        event.preventDefault();
        closeSourceViewer();
    }
});

// ============================================================================
// Chat Messages, Grounding Popover, Collapsible Sources & rAF Streaming
// ============================================================================

function isNearBottom() {
    return chatMessages.scrollHeight - chatMessages.scrollTop - chatMessages.clientHeight < 90;
}

function scrollToBottomIfFollowing() {
    if (isNearBottom()) {
        chatMessages.scrollTop = chatMessages.scrollHeight;
        jumpToLatestBtn.hidden = true;
    }
}

chatMessages.addEventListener("scroll", () => {
    jumpToLatestBtn.hidden = isNearBottom();
});

jumpToLatestBtn.addEventListener("click", () => {
    chatMessages.scrollTo({ top: chatMessages.scrollHeight, behavior: "smooth" });
    jumpToLatestBtn.hidden = true;
});

function addMessage(text, className) {
    $("empty-chat")?.remove();
    const wrapper = document.createElement("div");
    wrapper.classList.add("message-wrapper");
    const message = document.createElement("div");
    message.classList.add("message", ...className.split(" "));

    if (className === "user-message") {
        wrapper.classList.add("user");
        message.textContent = text;
        wrapper.appendChild(message);
    } else {
        wrapper.classList.add("ai");
        const aiRow = document.createElement("div");
        aiRow.classList.add("ai-row");

        const avatar = document.createElement("div");
        avatar.classList.add("ai-avatar");
        avatar.setAttribute("aria-hidden", "true");
        avatar.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;

        const contentCol = document.createElement("div");
        contentCol.classList.add("ai-content-col");

        if (className.includes("loading-message")) {
            const docCount = selectedDocumentIds.size;
            const pages = documents.filter((d) => selectedDocumentIds.has(d.document_id)).reduce((s, d) => s + (d.page_count || 0), 0);
            message.innerHTML = `<div class="stream-stage-skeleton"><span class="stream-stage-label">Searching ${pages || ""} pages...</span><div class="skeleton-row"></div></div>`;
        } else {
            message.textContent = text;
        }

        contentCol.appendChild(message);
        aiRow.appendChild(avatar);
        aiRow.appendChild(contentCol);
        wrapper.appendChild(aiRow);
    }

    chatMessages.appendChild(wrapper);
    scrollToBottomIfFollowing();
    return message;
}

function attachAnswerControls(wrapper, rawText, groundedness, originalQuestion = "", sources = []) {
    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    const actionsBar = document.createElement("div");
    actionsBar.classList.add("message-actions-bar");

    const iconsGroup = document.createElement("div");
    iconsGroup.classList.add("action-icons-group");

    // Copy (icon button like ChatGPT)
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.classList.add("msg-action-btn");
    copyBtn.title = "Copy";
    copyBtn.setAttribute("aria-label", "Copy answer");
    const copySvg = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
    const checkSvg = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="20 6 9 17 4 12"/></svg>`;
    copyBtn.innerHTML = copySvg;
    copyBtn.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(rawText);
            copyBtn.innerHTML = checkSvg;
            copyBtn.title = "Copied";
            setTimeout(() => { copyBtn.innerHTML = copySvg; copyBtn.title = "Copy"; }, 1500);
        } catch {
            showToast("Copy failed", { type: "error" });
        }
    });
    iconsGroup.appendChild(copyBtn);

    // Listen
    if ("speechSynthesis" in window) {
        const listenBtn = document.createElement("button");
        listenBtn.type = "button";
        listenBtn.classList.add("msg-action-btn");
        listenBtn.title = "Read aloud";
        listenBtn.setAttribute("aria-label", "Read answer aloud");
        const volSvg = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>`;
        const stopSvg = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`;
        listenBtn.innerHTML = volSvg;
        listenBtn.addEventListener("click", () => {
            if (window.speechSynthesis.speaking) {
                window.speechSynthesis.cancel();
                listenBtn.innerHTML = volSvg;
                listenBtn.title = "Read aloud";
                return;
            }
            const clean = rawText.replace(/\[[^\]]+\]/g, "").replace(/[*`#|]/g, "");
            const utter = new SpeechSynthesisUtterance(clean);
            utter.onend = () => { listenBtn.innerHTML = volSvg; listenBtn.title = "Read aloud"; };
            listenBtn.innerHTML = stopSvg;
            listenBtn.title = "Stop reading";
            window.speechSynthesis.speak(utter);
        });
        iconsGroup.appendChild(listenBtn);
    }

    // Regenerate
    if (originalQuestion) {
        const regenBtn = document.createElement("button");
        regenBtn.type = "button";
        regenBtn.classList.add("msg-action-btn");
        regenBtn.title = "Regenerate";
        regenBtn.setAttribute("aria-label", "Regenerate answer");
        regenBtn.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>`;
        regenBtn.addEventListener("click", () => {
            if (!currentStreamController) submitQuestion(originalQuestion);
        });
        iconsGroup.appendChild(regenBtn);
    }

    // Local Thumbs Up / Down
    ["up", "down"].forEach((dir) => {
        const fbBtn = document.createElement("button");
        fbBtn.type = "button";
        fbBtn.classList.add("msg-action-btn");
        fbBtn.setAttribute("aria-label", dir === "up" ? "Helpful answer" : "Needs improvement");
        fbBtn.title = dir === "up" ? "Helpful" : "Needs improvement";
        fbBtn.textContent = dir === "up" ? "👍" : "👎";
        fbBtn.addEventListener("click", () => {
            fbBtn.classList.toggle("is-active");
            showToast("Feedback saved locally");
        });
        iconsGroup.appendChild(fbBtn);
    });

    actionsBar.appendChild(iconsGroup);

    // Accessible Grounding Chip + Popover
    if (groundedness && groundedness.level) {
        const lvl = groundedness.level.toLowerCase();
        const iconChar = lvl === "high" ? "✓" : lvl === "medium" ? "◐" : "!";
        const anchor = document.createElement("div");
        anchor.classList.add("popover-anchor");

        const chip = document.createElement("button");
        chip.type = "button";
        chip.classList.add("grounding-chip", `level-${lvl}`);
        chip.setAttribute("aria-haspopup", "true");
        chip.setAttribute("aria-expanded", "false");
        chip.innerHTML = `<span aria-hidden="true">${iconChar}</span><span>Grounding: ${groundedness.level}</span>`;

        const pagesList = [...new Set(sources.map((s) => `p.${s.page_number}`))].join(", ");
        const citedCount = (groundedness.cited_indices || []).length;
        const pop = document.createElement("div");
        pop.classList.add("popover-panel", "popover-narrow", "popover-up");
        pop.hidden = true;
        pop.setAttribute("role", "dialog");
        pop.innerHTML = `
            <p class="popover-title">${groundedness.level} Grounding (${groundedness.score}%)</p>
            <p class="popover-copy">${citedCount} cited passage(s)${pagesList ? ` from ${pagesList}` : ""}. ${lvl === "low" ? "Few matching passages found — consider rephrasing or selecting another document." : "Claims align with retrieved document passages."}</p>
        `;

        if (originalQuestion) {
            const retryLink = document.createElement("button");
            retryLink.type = "button";
            retryLink.classList.add("text-link-btn");
            retryLink.style.marginTop = "6px";
            retryLink.textContent = "Rephrase and retry";
            retryLink.addEventListener("click", () => {
                closeLayer(pop);
                questionInput.value = originalQuestion;
                autoResizeTextarea();
                updateSendButtonState();
                questionInput.focus();
            });
            pop.appendChild(retryLink);
        }

        chip.addEventListener("click", () => togglePopover(pop, chip));
        anchor.appendChild(chip);
        anchor.appendChild(pop);
        actionsBar.appendChild(anchor);

        if (lvl === "low") {
            const callout = document.createElement("div");
            callout.classList.add("low-grounding-callout");
            callout.innerHTML = `<span>This answer may not be fully supported by the document. Review the sources or try rephrasing.</span>`;
            const dismissBtn = document.createElement("button");
            dismissBtn.type = "button";
            dismissBtn.classList.add("text-link-btn");
            dismissBtn.textContent = "Dismiss";
            dismissBtn.addEventListener("click", () => callout.remove());
            callout.appendChild(dismissBtn);
            targetCol.appendChild(callout);
        }
    }

    targetCol.appendChild(actionsBar);
}

function addSources(wrapper, sources) {
    if (!sources || !sources.length) return;
    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    targetCol.querySelector(".sources-summary-wrap")?.remove();

    const wrap = document.createElement("div");
    wrap.classList.add("sources-summary-wrap");

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.classList.add("sources-toggle-btn");
    toggleBtn.setAttribute("aria-expanded", "false");
    toggleBtn.textContent = `Sources used (${sources.length}) ▾`;

    const compactRow = document.createElement("div");
    compactRow.classList.add("sources-compact-chips");

    const grid = document.createElement("div");
    grid.classList.add("sources-list");
    grid.hidden = true;

    const normalizedSources = sources.map((s, i) => ({ ...s, index: s.index || i + 1 }));

    normalizedSources.forEach((src, i) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.classList.add("inline-cite");
        chip.textContent = `[${src.index}] p.${src.page_number}`;
        chip.addEventListener("click", () => openSourceViewer(normalizedSources, i, "page", chip));
        compactRow.appendChild(chip);

        const card = document.createElement("button");
        card.type = "button";
        card.classList.add("source-card");
        card.innerHTML = `<div class="source-card-head"><span>[${src.index}] Page ${src.page_number}</span><span>↗</span></div><div class="source-card-snippet">${escapeHtml(src.snippet || "")}</div>`;
        card.addEventListener("click", () => openSourceViewer(normalizedSources, i, "page", card));
        grid.appendChild(card);
    });

    toggleBtn.addEventListener("click", () => {
        const expanded = grid.hidden;
        grid.hidden = !expanded;
        compactRow.hidden = expanded;
        toggleBtn.setAttribute("aria-expanded", String(expanded));
        toggleBtn.textContent = `Sources used (${sources.length}) ${expanded ? "▴" : "▾"}`;
    });

    wrap.appendChild(toggleBtn);
    wrap.appendChild(compactRow);
    wrap.appendChild(grid);
    targetCol.appendChild(wrap);
    targetCol._sources = normalizedSources;
}

function renderMessageErrorWithRetry(loadingMessage, errText, question) {
    loadingMessage.classList.remove("loading-message", "is-streaming");
    loadingMessage.innerHTML = "";
    const box = document.createElement("div");
    box.classList.add("error-state-box");
    const msg = document.createElement("span");
    msg.textContent = errText;
    const actions = document.createElement("div");
    actions.style.display = "flex";
    actions.style.gap = "8px";
    const copyErr = document.createElement("button");
    copyErr.type = "button";
    copyErr.classList.add("secondary-button");
    copyErr.textContent = "Copy error";
    copyErr.addEventListener("click", () => navigator.clipboard.writeText(errText));
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.classList.add("secondary-button");
    retryBtn.textContent = "Retry";
    retryBtn.addEventListener("click", () => {
        loadingMessage.closest(".message-wrapper")?.remove();
        submitQuestion(question);
    });
    actions.appendChild(copyErr);
    actions.appendChild(retryBtn);
    box.appendChild(msg);
    box.appendChild(actions);
    loadingMessage.appendChild(box);
}

// ============================================================================
// Streaming Question Submission (rAF Throttled + AbortController)
// ============================================================================

async function submitQuestion(question) {
    if (!question) return;

    if (selectedDocumentIds.size === 0) {
        if (documents.length > 0) {
            selectedDocumentIds.add(documents[0].document_id);
            saveSelectedDocsToStorage();
            renderDocumentList();
        } else {
            showToast("Upload or select a PDF first.", { type: "error" });
            setSidebarCollapsed(false);
            return;
        }
    }

    const controller = new AbortController();
    currentStreamController = controller;
    chatMessages.setAttribute("aria-busy", "true");
    updateSendButtonState();

    addMessage(question, "user-message");
    questionInput.value = "";
    autoResizeTextarea();
    updateSendButtonState();

    const loadingMessage = addMessage("", "ai-message loading-message");
    const wrapper = loadingMessage.closest(".message-wrapper");
    let accumulatedAnswer = "";
    let pendingSources = [];
    let groundedness = null;
    let rafScheduled = false;

    const flushMarkdown = () => {
        rafScheduled = false;
        if (accumulatedAnswer) {
            loadingMessage.innerHTML = renderMarkdownSafe(accumulatedAnswer, pendingSources);
            scrollToBottomIfFollowing();
        }
    };

    const stageTimer = setTimeout(() => {
        const lbl = loadingMessage.querySelector(".stream-stage-label");
        if (lbl) lbl.textContent = "Reading passages...";
    }, 650);

    try {
        const response = await fetch("/ask/stream", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            signal: controller.signal,
            body: JSON.stringify({
                question,
                document_ids: [...selectedDocumentIds],
                history: chatHistory,
                conversation_id: activeConversationId,
                persona: currentPersona,
                compare_mode: compareModeCheckbox.checked,
            }),
        });

        if (!response.ok) {
            clearTimeout(stageTimer);
            let errText = `Request failed (${response.status}).`;
            try {
                const errJson = await response.json();
                if (errJson.error) errText = errJson.error;
            } catch {}
            renderMessageErrorWithRetry(loadingMessage, errText, question);
            return;
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            const events = buffer.split("\n\n");
            buffer = events.pop() || "";

            for (const rawEvent of events) {
                const line = rawEvent.trim();
                if (!line.startsWith("data:")) continue;
                const payload = JSON.parse(line.slice(5).trim());

                if (payload.type === "sources") {
                    pendingSources = payload.sources || [];
                    const lbl = loadingMessage.querySelector(".stream-stage-label");
                    if (lbl) lbl.textContent = "Writing answer...";
                } else if (payload.type === "token") {
                    clearTimeout(stageTimer);
                    if (!accumulatedAnswer) {
                        loadingMessage.classList.remove("loading-message");
                        loadingMessage.classList.add("is-streaming");
                    }
                    accumulatedAnswer += payload.text;
                    if (!rafScheduled) {
                        rafScheduled = true;
                        requestAnimationFrame(flushMarkdown);
                    }
                } else if (payload.type === "done") {
                    groundedness = payload.groundedness || null;
                    if (payload.conversation_id) activeConversationId = payload.conversation_id;
                } else if (payload.type === "error") {
                    clearTimeout(stageTimer);
                    renderMessageErrorWithRetry(loadingMessage, payload.error || "Generation failed.", question);
                    return;
                }
            }
        }

        clearTimeout(stageTimer);
        flushMarkdown();
        loadingMessage.classList.remove("is-streaming");

        if (accumulatedAnswer) {
            attachAnswerControls(wrapper, accumulatedAnswer, groundedness, question, pendingSources);
            chatHistory.push({ role: "user", content: question });
            chatHistory.push({ role: "assistant", content: accumulatedAnswer });
            conversationLog.push({ question, answer: accumulatedAnswer, sources: pendingSources });
            exportMenuBtn.disabled = false;
            loadConversations();
        }

        if (pendingSources.length > 0) addSources(wrapper, pendingSources);
        scrollToBottomIfFollowing();
    } catch (err) {
        clearTimeout(stageTimer);
        loadingMessage.classList.remove("is-streaming", "loading-message");
        if (err.name === "AbortError") {
            clearTimeout(stageTimer);
        flushMarkdown();
            if (accumulatedAnswer) {
                attachAnswerControls(wrapper, accumulatedAnswer, groundedness, question, pendingSources);
                if (pendingSources.length) addSources(wrapper, pendingSources);
            } else {
                loadingMessage.textContent = "Generation stopped.";
            }
            showToast("Generation stopped");
        } else {
            renderMessageErrorWithRetry(loadingMessage, "Network error while asking the question.", question);
        }
    } finally {
        currentStreamController = null;
        chatMessages.setAttribute("aria-busy", "false");
        updateSendButtonState();
    }
}

// ============================================================================
// Composer, Custom Mode Listbox, Voice & Event Delegation
// ============================================================================

function autoResizeTextarea() {
    questionInput.style.height = "auto";
    questionInput.style.height = `${Math.min(questionInput.scrollHeight, 192)}px`;
}

questionInput.addEventListener("input", () => {
    autoResizeTextarea();
    updateSendButtonState();
});

questionInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (!askButton.disabled && !currentStreamController) questionForm.requestSubmit();
    }
});

questionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (currentStreamController) {
        currentStreamController.abort();
        return;
    }
    await submitQuestion(questionInput.value.trim());
});

personaBtn.addEventListener("click", () => togglePopover(personaListbox, personaBtn));
personaListbox.addEventListener("click", (e) => {
    const opt = e.target.closest("li[role='option']");
    if (!opt) return;
    currentPersona = opt.dataset.value;
    personaBtnLabel.textContent = opt.querySelector("strong").textContent;
    personaListbox.querySelectorAll("li").forEach((li) => li.setAttribute("aria-selected", String(li === opt)));
    closeLayer(personaListbox);
});

// Voice Input with permission/unsupported handling
const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SpeechRecognition) {
    voiceInputButton.hidden = true;
} else {
    const recognition = new SpeechRecognition();
    recognition.lang = "en-US";
    recognition.interimResults = false;

    voiceInputButton.addEventListener("click", () => {
        try {
            voiceInputButton.classList.add("recording");
            voiceInputButton.title = "Listening...";
            recognition.start();
        } catch {
            voiceInputButton.classList.remove("recording");
        }
    });

    recognition.onresult = (e) => {
        const transcript = e.results?.[0]?.[0]?.transcript || "";
        if (transcript) {
            questionInput.value = transcript;
            autoResizeTextarea();
            updateSendButtonState();
            questionInput.focus();
        }
    };
    recognition.onerror = () => {
        voiceInputButton.classList.remove("recording");
        showToast("Microphone permission denied or unavailable.", { type: "error" });
    };
    recognition.onend = () => {
        voiceInputButton.classList.remove("recording");
        voiceInputButton.title = "Ask by voice";
    };
}

// Citation Hover/Click & Table Exports
chatMessages.addEventListener("click", async (e) => {
    const chip = e.target.closest(".prompt-chip[data-prompt]");
    if (chip) {
        submitQuestion(chip.getAttribute("data-prompt"));
        return;
    }

    const citeBtn = e.target.closest(".inline-cite");
    if (citeBtn) {
        const col = citeBtn.closest(".ai-content-col");
        const sources = col?._sources || [];
        const citeNum = parseInt(citeBtn.dataset.cite || "0", 10);
        const idx = sources.findIndex((s) => s.index === citeNum);
        if (idx !== -1) {
            openSourceViewer(sources, idx, "page", citeBtn);
        } else {
            const pop = citeBtn.nextElementSibling;
            if (pop && pop.classList.contains("cite-popover")) togglePopover(pop, citeBtn);
        }
        return;
    }

    const copyCodeBtn = e.target.closest(".code-copy-btn");
    if (copyCodeBtn) {
        const code = copyCodeBtn.closest(".code-block")?.querySelector("code")?.textContent || "";
        await navigator.clipboard.writeText(code);
        copyCodeBtn.textContent = "Copied";
        setTimeout(() => { copyCodeBtn.textContent = "Copy"; }, 1500);
        return;
    }

    const exportBtn = e.target.closest(".table-export-btn");
    if (exportBtn) {
        const table = exportBtn.closest(".table-wrap")?.querySelector("table");
        if (!table) return;
        const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent.trim());
        const rows = [...table.querySelectorAll("tbody tr")].map((tr) => [...tr.querySelectorAll("td")].map((td) => td.textContent.trim()));
        if (exportBtn.dataset.export === "csv") {
            const csv = [headers, ...rows].map((r) => r.map((c) => `"${c.replace(/"/g, '""')}"`).join(",")).join("\n");
            const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = "extracted-table.csv";
            a.click();
            URL.revokeObjectURL(url);
        } else {
            await navigator.clipboard.writeText(JSON.stringify(rows.map((r) => Object.fromEntries(headers.map((h, i) => [h, r[i] ?? ""]))), null, 2));
            exportBtn.textContent = "Copied!";
            setTimeout(() => { exportBtn.textContent = "Copy JSON"; }, 1500);
        }
    }
});

// Show citation popover on hover as well as focus/click
chatMessages.addEventListener("mouseover", (e) => {
    const wrap = e.target.closest(".cite-wrap");
    if (wrap) {
        const pop = wrap.querySelector(".cite-popover");
        if (pop) pop.hidden = false;
    }
});
chatMessages.addEventListener("mouseout", (e) => {
    const wrap = e.target.closest(".cite-wrap");
    if (wrap && !wrap.contains(e.relatedTarget)) {
        const pop = wrap.querySelector(".cite-popover");
        if (pop) pop.hidden = true;
    }
});

// ============================================================================
// Insights, Quiz, Compare, Export & Clear
// ============================================================================

insightsButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;
    insightsBanner.hidden = false;
    insightsContent.innerHTML = '<div class="skeleton-row"></div>';
    try {
        const resp = await fetch(`/documents/${encodeURIComponent(docId)}/insights`, { method: "POST" });
        const data = await resp.json();
        if (!resp.ok) { insightsContent.textContent = data.error || "Unable to generate brief."; return; }
        let html = "<ul>";
        (data.summary || []).forEach((item) => { html += `<li>${escapeHtml(item)}</li>`; });
        html += "</ul>";
        if (data.suggested_questions?.length) {
            html += '<div class="starter-prompts">';
            data.suggested_questions.forEach((q) => {
                html += `<button type="button" class="prompt-chip" data-prompt="${escapeHtml(q)}">${escapeHtml(q)}</button>`;
            });
            html += "</div>";
        }
        insightsContent.innerHTML = html;
    } catch {
        insightsContent.textContent = "Failed to load executive brief.";
    }
});

insightsContent.addEventListener("click", (e) => {
    const chip = e.target.closest(".prompt-chip");
    if (chip) submitQuestion(chip.getAttribute("data-prompt"));
});
closeInsightsBtn.addEventListener("click", () => { insightsBanner.hidden = true; });

quizButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;
    openLayer(quizModal, { trigger: quizButton, isModal: true });
    quizBody.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
    try {
        const resp = await fetch(`/documents/${encodeURIComponent(docId)}/quiz`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ num_questions: 4 }),
        });
        const data = await resp.json();
        if (!resp.ok) { quizBody.textContent = data.error || "Unable to generate quiz."; return; }
        const questions = data.questions || [];
        if (!questions.length) { quizBody.textContent = "No quiz questions generated."; return; }

        quizBody.innerHTML = "";
        questions.forEach((q, qIdx) => {
            const card = document.createElement("div");
            card.classList.add("quiz-question-card");
            const title = document.createElement("strong");
            title.textContent = `Q${qIdx + 1}. ${q.question}`;
            card.appendChild(title);
            const opts = document.createElement("div");
            opts.classList.add("quiz-options");
            const exp = document.createElement("div");
            exp.classList.add("quiz-explanation");
            exp.hidden = true;
            exp.textContent = `${q.explanation || ""} (Page ${q.page_number || "?"})`;

            (q.options || []).forEach((optText, optIdx) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.classList.add("quiz-option-btn");
                btn.textContent = optText;
                btn.addEventListener("click", () => {
                    opts.querySelectorAll("button").forEach((b) => { b.disabled = true; });
                    if (optIdx === q.correct_index) btn.classList.add("correct");
                    else {
                        btn.classList.add("wrong");
                        opts.querySelectorAll("button")[q.correct_index]?.classList.add("correct");
                    }
                    exp.hidden = false;
                });
                opts.appendChild(btn);
            });
            card.appendChild(opts);
            card.appendChild(exp);
            quizBody.appendChild(card);
        });
    } catch {
        quizBody.textContent = "Failed to generate quiz.";
    }
});

closeQuizModal.addEventListener("click", () => closeLayer(quizModal));
quizModal.addEventListener("click", (e) => { if (e.target === quizModal) closeLayer(quizModal); });

libraryCompareBtn.addEventListener("click", () => {
    compareModeCheckbox.checked = true;
    submitQuestion("Compare the selected documents, highlighting key agreements, differences, and any contradictions.");
});

function buildMarkdownTranscript() {
    const md = ["# Talk to PDF Conversation\n"];
    conversationLog.forEach((t, idx) => {
        md.push(`## Q${idx + 1}: ${t.question}\n\n${t.answer}\n`);
        if (t.sources.length) {
            md.push(`*Sources: ${t.sources.map((s) => `${s.filename || "PDF"} (Page ${s.page_number})`).join(", ")}*\n`);
        }
    });
    return md.join("\n");
}

exportChatBtn.addEventListener("click", () => {
    closeLayer(exportMenu);
    if (!conversationLog.length) return;
    const blob = new Blob([buildMarkdownTranscript()], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "talk-to-pdf-chat.md";
    a.click();
    URL.revokeObjectURL(url);
});

exportCopyBtn.addEventListener("click", async () => {
    closeLayer(exportMenu);
    if (!conversationLog.length) return;
    await navigator.clipboard.writeText(buildMarkdownTranscript());
    showToast("Conversation copied to clipboard");
});

exportPrintBtn.addEventListener("click", () => {
    closeLayer(exportMenu);
    window.print();
});

clearChatBtn.addEventListener("click", () => {
    closeLayer(headerMoreMenu);
    if (!chatHistory.length && !conversationLog.length) {
        startNewChat();
        return;
    }
    openConfirm("Clear the current conversation view? Saved chats remain in Chats unless deleted.", () => {
        startNewChat();
        showToast("Conversation cleared");
    }, headerMoreBtn);
});

// ============================================================================
// Cloud Sync (Google Drive, Dropbox & Notion)
// ============================================================================

const cloudSyncState = {
    providers: [],
    connections: [],
    sources: [],
    activeConnectionId: null,
    selectedProvider: null,
};

const CLOUD_SYNC_ERROR_REASONS = {
    authorization_denied: "Cloud storage authorization was cancelled or denied.",
    invalid_state: "The cloud storage connection request expired. Please try again.",
    configuration_required: "Cloud storage is not configured on the server yet.",
    provider_unavailable: "Cloud storage is temporarily unavailable. Please try again.",
    unsupported_provider: "This cloud storage provider is not supported.",
    authentication_required: "Please sign in again before connecting cloud storage.",
    unexpected_error: "Something went wrong while connecting cloud storage.",
};

function cloudSyncProvider(providerName) {
    return cloudSyncState.providers.find((item) => item.name === providerName) || null;
}

function cloudSyncProviderLabel(providerName) {
    const provider = cloudSyncProvider(providerName);
    if (provider?.label) return provider.label;
    if (providerName === "google_drive") return "Google Drive";
    if (providerName === "dropbox") return "Dropbox";
    if (providerName === "notion") return "Notion";
    return "Cloud storage";
}

function cloudSyncItemLabels(providerName, fallbackName = providerName) {
    const provider = cloudSyncProvider(providerName);
    const isNotion = fallbackName === "notion";
    return {
        plural: provider?.item_label || (isNotion ? "pages" : "folders"),
        singular: provider?.item_label_singular || (isNotion ? "page" : "folder"),
    };
}

function cloudSyncCurrentProviderName() {
    const active = cloudSyncState.connections.find(
        (item) => item.connection_id === cloudSyncState.activeConnectionId
    );
    return active?.provider || cloudSyncState.selectedProvider || null;
}

function cloudSyncHelpText(providerName, plural, singular) {
    const provider = cloudSyncProvider(providerName);
    if (provider?.help_text) return provider.help_text;
    const label = cloudSyncProviderLabel(providerName);
    return `Import PDFs from a ${label} ${singular}. Sync only reads PDFs you select; it never edits or deletes cloud files.`;
}

function updateCloudSyncCopy(providerName = cloudSyncCurrentProviderName()) {
    const labels = cloudSyncItemLabels(providerName);
    const label = cloudSyncProviderLabel(providerName);
    cloudSyncLede.textContent = cloudSyncHelpText(providerName, labels.plural, labels.singular);
    cloudFolderHeading.textContent = `Sync a ${labels.singular}`;
    cloudFolderSelectLabel.textContent = `${label} ${labels.singular}`;
    cloudAddFolderBtn.textContent = `Add ${labels.singular}`;
    cloudSyncedHeading.textContent = `Synced ${labels.plural}`;
}

function populateCloudSyncProviderSelect() {
    const providers = cloudSyncState.providers;
    const previous = cloudSyncState.selectedProvider;
    let selected = providers.some((item) => item.name === previous) ? previous : "";
    if (!selected) {
        const configured = providers.find((item) => item.configured);
        selected = configured?.name || providers[0]?.name || "";
    }
    cloudProviderSelect.replaceChildren();
    providers.forEach((provider) => {
        const option = document.createElement("option");
        option.value = provider.name;
        option.textContent = provider.configured
            ? provider.label
            : `${provider.label} (not configured)`;
        cloudProviderSelect.appendChild(option);
    });
    cloudProviderSelect.disabled = providers.length === 0;
    if (selected) cloudProviderSelect.value = selected;
    cloudSyncState.selectedProvider = selected || null;
}

function updateCloudSyncProviderControls() {
    const provider = cloudSyncProvider(cloudSyncState.selectedProvider);
    const configured = Boolean(provider?.configured);
    cloudConnectBtn.hidden = !configured;
    cloudConfigHint.hidden = configured;
    if (!configured) {
        const label = provider?.label || "Cloud storage";
        const missing = provider?.missing_configuration || [];
        cloudConfigHint.textContent = missing.length
            ? `${label} setup required: set ${missing.join(" and ")}.`
            : `${label} is not configured on the server.`;
        return;
    }
    const hasConnection = cloudSyncState.connections.some(
        (item) => item.provider === provider.name
    );
    cloudConnectBtn.textContent = hasConnection
        ? `Reconnect ${provider.label}`
        : `Connect ${provider.label}`;
}

function renderCloudSyncConnectionSelect() {
    const connected = cloudSyncState.connections.filter(
        (item) => item.status === "connected"
    );
    cloudConnectionSelect.replaceChildren();
    connected.forEach((connection) => {
        const option = document.createElement("option");
        option.value = connection.connection_id;
        const account = connection.account_email ||
            `${cloudSyncProviderLabel(connection.provider)} account`;
        option.textContent =
            `${cloudSyncProviderLabel(connection.provider)} — ${account}`;
        cloudConnectionSelect.appendChild(option);
    });
    cloudConnectionSelect.disabled = connected.length === 0;
    let activeId = cloudSyncState.activeConnectionId;
    if (!connected.some((item) => item.connection_id === activeId)) {
        activeId = connected[0]?.connection_id || null;
    }
    cloudSyncState.activeConnectionId = activeId;
    if (activeId) cloudConnectionSelect.value = activeId;
}

function cloudSyncEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
}

function setCloudSyncMessage(text, isError = false) {
    if (!text) {
        cloudSyncMessage.textContent = "";
        cloudSyncMessage.hidden = true;
        cloudSyncMessage.classList.remove("cloud-sync-message-error");
        return;
    }
    cloudSyncMessage.textContent = text;
    cloudSyncMessage.hidden = false;
    cloudSyncMessage.classList.toggle("cloud-sync-message-error", Boolean(isError));
}

async function cloudSyncFetch(url, options = {}) {
    let response;
    try {
        response = await fetch(url, options);
    } catch {
        throw new Error("Unable to reach the server. Check your connection and try again.");
    }
    let payload = null;
    try {
        payload = await response.json();
    } catch {
        payload = null;
    }
    if (!response.ok) {
        const error = new Error(payload?.error || "Cloud sync request failed.");
        error.code = payload?.code || "";
        error.status = response.status;
        throw error;
    }
    return payload || {};
}

function formatCloudSyncTime(value) {
    if (!value) return "Never";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString();
}

function renderCloudSyncConnections() {
    cloudConnectionsList.replaceChildren();
    if (!cloudSyncState.connections.length) {
        cloudConnectionsList.appendChild(cloudSyncEl(
            "p", "cloud-sync-empty", "No cloud storage account is connected yet."
        ));
        return;
    }
    cloudSyncState.connections.forEach((connection) => {
        const providerLabel = cloudSyncProviderLabel(connection.provider);
        const item = cloudSyncEl("div", "cloud-sync-item");
        const info = cloudSyncEl("div", "cloud-sync-item-main");
        info.appendChild(cloudSyncEl(
            "strong", "cloud-sync-item-title",
            connection.account_email || `${providerLabel} account`
        ));
        const statusText = connection.status === "connected"
            ? `Connected · ${providerLabel}`
            : `Reconnect required · ${providerLabel}`;
        info.appendChild(cloudSyncEl(
            "span",
            `cloud-sync-status ${connection.status === "connected" ? "is-ok" : "is-warn"}`,
            statusText
        ));
        if (connection.last_error) {
            info.appendChild(cloudSyncEl("p", "cloud-sync-hint", connection.last_error));
        }
        item.appendChild(info);

        const actions = cloudSyncEl("div", "cloud-sync-item-actions");
        const removeBtn = cloudSyncEl("button", "text-link-btn is-danger", "Disconnect");
        removeBtn.type = "button";
        removeBtn.addEventListener("click", () => {
            const { plural } = cloudSyncItemLabels(connection.provider);
            openConfirm(
                `Disconnect this ${providerLabel} account? Stored access is revoked and synced ${plural} are removed from Cloud Sync. Imported documents stay in your library.`,
                async () => {
                    try {
                        removeBtn.disabled = true;
                        await cloudSyncFetch(`/sync/connections/${encodeURIComponent(connection.connection_id)}`, {
                            method: "DELETE",
                        });
                        await loadCloudSync();
                        setCloudSyncMessage(`${providerLabel} disconnected.`);
                    } catch (error) {
                        setCloudSyncMessage(error.message, true);
                    }
                },
                removeBtn
            );
        });
        actions.appendChild(removeBtn);
        item.appendChild(actions);
        cloudConnectionsList.appendChild(item);
    });
}

function renderCloudSyncSources() {
    cloudSourcesList.replaceChildren();
    if (!cloudSyncState.sources.length) {
        const { plural, singular } = cloudSyncItemLabels(cloudSyncCurrentProviderName());
        cloudSourcesList.appendChild(cloudSyncEl(
            "p", "cloud-sync-empty",
            `No ${plural} are synced yet. Connect a cloud account and add a ${singular}.`
        ));
        return;
    }
    cloudSyncState.sources.forEach((source) => {
        const providerLabel = cloudSyncProviderLabel(source.provider);
        const item = cloudSyncEl("div", "cloud-sync-item cloud-sync-source-item");
        const info = cloudSyncEl("div", "cloud-sync-item-main");
        const titleRow = cloudSyncEl("div", "cloud-sync-title-row");
        titleRow.appendChild(cloudSyncEl("strong", "cloud-sync-item-title", source.name));
        const isHealthy = source.status === "ready";
        titleRow.appendChild(cloudSyncEl(
            "span",
            `cloud-sync-status ${isHealthy ? "is-ok" : "is-warn"}`,
            source.status === "syncing" ? "Syncing" : isHealthy ? "Synced" : "Needs attention"
        ));
        info.appendChild(titleRow);
        info.appendChild(cloudSyncEl(
            "span",
            "cloud-sync-hint",
            source.account_email
                ? `${providerLabel} · ${source.account_email}`
                : providerLabel
        ));
        info.appendChild(cloudSyncEl(
            "span",
            "cloud-sync-meta",
            `${source.synced_files} of ${source.tracked_files} PDFs synced` +
                (source.failed_files ? ` · ${source.failed_files} failed` : "") +
                ` · Last sync: ${formatCloudSyncTime(source.last_synced_at)}`
        ));
        if (source.last_error) {
            info.appendChild(cloudSyncEl("p", "cloud-sync-error", source.last_error));
        }
        item.appendChild(info);

        const actions = cloudSyncEl("div", "cloud-sync-item-actions");
        const syncBtn = cloudSyncEl("button", "secondary-button", "Sync now");
        syncBtn.type = "button";
        syncBtn.addEventListener("click", async () => {
            syncBtn.disabled = true;
            syncBtn.textContent = "Syncing…";
            try {
                const data = await cloudSyncFetch(`/sync/sources/${encodeURIComponent(source.source_id)}/run`, {
                    method: "POST",
                });
                const run = data.run || {};
                let message = run.status === "success"
                    ? `Sync complete: ${run.imported || 0} new, ${run.updated || 0} updated, ${run.skipped || 0} unchanged.`
                    : `Sync ${run.status || "finished"}: ${run.imported || 0} new, ${run.updated || 0} updated, ${run.skipped || 0} unchanged, ${run.failed || 0} failed.`;
                if (run.error) message += ` ${run.error}`;
                await loadCloudSync();
                setCloudSyncMessage(message, run.status !== "success");
            } catch (error) {
                await loadCloudSync().catch(() => {});
                setCloudSyncMessage(error.message, true);
            }
        });
        actions.appendChild(syncBtn);

        const removeBtn = cloudSyncEl("button", "text-link-btn is-danger", "Remove");
        removeBtn.type = "button";
        removeBtn.addEventListener("click", () => {
            openConfirm(
                `Stop syncing “${source.name}”? Imported documents stay in your library.`,
                async () => {
                    try {
                        removeBtn.disabled = true;
                        await cloudSyncFetch(`/sync/sources/${encodeURIComponent(source.source_id)}`, {
                            method: "DELETE",
                        });
                        await loadCloudSync();
                        const { singular } = cloudSyncItemLabels(source.provider);
                        setCloudSyncMessage(
                            `${singular.charAt(0).toUpperCase()}${singular.slice(1)} removed from Cloud Sync.`
                        );
                    } catch (error) {
                        setCloudSyncMessage(error.message, true);
                    }
                },
                removeBtn
            );
        });
        actions.appendChild(removeBtn);
        item.appendChild(actions);
        cloudSourcesList.appendChild(item);
    });
}

async function loadCloudSyncFolders(connectionId, isCurrent = () => true) {
    cloudFolderSection.hidden = !connectionId;
    cloudFolderEmpty.hidden = true;
    cloudFolderSelect.replaceChildren();
    cloudAddFolderBtn.disabled = true;
    if (!connectionId) return;
    const connection = cloudSyncState.connections.find(
        (item) => item.connection_id === connectionId
    );
    const providerName = connection?.provider || cloudSyncState.selectedProvider;
    const providerLabel = connection
        ? cloudSyncProviderLabel(connection.provider)
        : "cloud storage";
    const { plural, singular } = cloudSyncItemLabels(providerName);
    updateCloudSyncCopy(providerName);
    try {
        const data = await cloudSyncFetch(`/sync/connections/${encodeURIComponent(connectionId)}/folders`);
        if (!isCurrent()) return;
        const folders = Array.isArray(data.folders) ? data.folders : [];
        cloudFolderEmpty.textContent = `No ${plural} were found in this ${providerLabel} account.`;
        folders.forEach((folder) => {
            const option = document.createElement("option");
            option.value = folder.id;
            option.textContent = folder.name || `Untitled ${singular}`;
            cloudFolderSelect.appendChild(option);
        });
        cloudFolderEmpty.hidden = folders.length > 0;
        cloudFolderSelect.disabled = folders.length === 0;
        cloudAddFolderBtn.disabled = folders.length === 0;
    } catch (error) {
        if (!isCurrent()) return;
        cloudFolderSection.hidden = true;
        setCloudSyncMessage(error.message, true);
    }
}

async function loadCloudSync() {
    setCloudSyncMessage("");
    const requestId = (cloudSyncState.loadRequestId = (cloudSyncState.loadRequestId || 0) + 1);
    const isCurrent = () => cloudSyncState.loadRequestId === requestId;
    try {
        const [providersPayload, connectionsPayload, sourcesPayload] = await Promise.all([
            cloudSyncFetch("/sync/providers"),
            cloudSyncFetch("/sync/connections"),
            cloudSyncFetch("/sync/sources"),
        ]);
        if (!isCurrent()) return false;
        cloudSyncState.providers = providersPayload.providers || [];
        cloudSyncState.connections = connectionsPayload.connections || [];
        cloudSyncState.sources = sourcesPayload.sources || [];
    } catch (error) {
        if (!isCurrent()) return false;
        populateCloudSyncProviderSelect();
        renderCloudSyncConnections();
        renderCloudSyncConnectionSelect();
        updateCloudSyncProviderControls();
        updateCloudSyncCopy();
        renderCloudSyncSources();
        setCloudSyncMessage(error.message, true);
        return false;
    }

    populateCloudSyncProviderSelect();
    renderCloudSyncConnections();
    renderCloudSyncConnectionSelect();
    updateCloudSyncProviderControls();
    updateCloudSyncCopy();
    renderCloudSyncSources();
    await loadCloudSyncFolders(cloudSyncState.activeConnectionId, isCurrent);
    return isCurrent();
}

cloudSyncOpenBtn.addEventListener("click", () => {
    openLayer(cloudSyncModal, { trigger: cloudSyncOpenBtn, isModal: true });
    loadCloudSync();
});
closeCloudSyncModal.addEventListener("click", () => closeLayer(cloudSyncModal));
cloudSyncModal.addEventListener("click", (event) => {
    if (event.target === cloudSyncModal) closeLayer(cloudSyncModal);
});
cloudRefreshBtn.addEventListener("click", () => loadCloudSync());

cloudProviderSelect.addEventListener("change", () => {
    cloudSyncState.selectedProvider = cloudProviderSelect.value || null;
    updateCloudSyncProviderControls();
    updateCloudSyncCopy(cloudSyncState.selectedProvider);
});

cloudConnectionSelect.addEventListener("change", async () => {
    cloudSyncState.activeConnectionId = cloudConnectionSelect.value || null;
    setCloudSyncMessage("");
    await loadCloudSyncFolders(cloudSyncState.activeConnectionId);
});

cloudConnectBtn.addEventListener("click", async () => {
    const providerName = cloudSyncState.selectedProvider;
    if (!providerName) {
        setCloudSyncMessage("Choose a cloud storage provider first.", true);
        return;
    }
    cloudConnectBtn.disabled = true;
    try {
        const data = await cloudSyncFetch(`/sync/${encodeURIComponent(providerName)}/connect`, {
            method: "POST",
        });
        if (typeof data.authorization_url === "string" && data.authorization_url.startsWith("https://")) {
            window.location.assign(data.authorization_url);
            return;
        }
        throw new Error("The server returned an invalid authorization URL.");
    } catch (error) {
        setCloudSyncMessage(error.message, true);
        cloudConnectBtn.disabled = false;
    }
});

cloudAddFolderBtn.addEventListener("click", async () => {
    const connectionId = cloudSyncState.activeConnectionId;
    const folderId = cloudFolderSelect.value;
    if (!connectionId || !folderId) return;
    cloudAddFolderBtn.disabled = true;
    try {
        await cloudSyncFetch(`/sync/connections/${encodeURIComponent(connectionId)}/sources`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ folder_id: folderId }),
        });
        const connection = cloudSyncState.connections.find(
            (item) => item.connection_id === connectionId
        );
        const { singular } = cloudSyncItemLabels(connection?.provider);
        const title = `${singular.charAt(0).toUpperCase()}${singular.slice(1)}`;
        await loadCloudSync();
        setCloudSyncMessage(`${title} added. Use Sync now to import its PDFs.`);
    } catch (error) {
        setCloudSyncMessage(error.message, true);
        cloudAddFolderBtn.disabled = false;
    }
});

function handleCloudSyncRedirect() {
    const params = new URLSearchParams(window.location.search);
    const sync = params.get("sync");
    if (!sync) return;
    const provider = params.get("provider");
    const reason = params.get("reason");
    if (provider && cloudSyncState.providers.some((item) => item.name === provider)) {
        cloudSyncState.selectedProvider = provider;
    }
    window.history.replaceState({}, "", window.location.pathname + window.location.hash);
    openLayer(cloudSyncModal, { trigger: cloudSyncOpenBtn, isModal: true });
    loadCloudSync().then((loaded) => {
        if (!loaded) return;
        if (sync === "connected") {
            const label = cloudSyncProviderLabel(provider);
            const { singular } = cloudSyncItemLabels(provider);
            setCloudSyncMessage(`${label} connected. Choose a ${singular} to start syncing.`);
        } else {
            setCloudSyncMessage(CLOUD_SYNC_ERROR_REASONS[reason] || "Cloud storage connection failed.", true);
        }
    });
}

// ============================================================================
// Offline & Readiness Banners
// ============================================================================

function updateOnlineBanner() {
    offlineBanner.hidden = navigator.onLine;
}
window.addEventListener("online", updateOnlineBanner);
window.addEventListener("offline", updateOnlineBanner);
updateOnlineBanner();

async function checkReadiness() {
    try {
        const resp = await fetch("/ready");
        if (!resp.ok) {
            readyBanner.hidden = false;
            setTimeout(checkReadiness, 5000);
        } else {
            readyBanner.hidden = true;
        }
    } catch {
        readyBanner.hidden = false;
        setTimeout(checkReadiness, 5000);
    }
}

// ============================================================================
// API Keys & Embeddable Widget UI (#35)
// ============================================================================

const apiKeysBtn = $("api-keys-btn");
const apiKeysModal = $("api-keys-modal");
const closeApiKeysModalBtn = $("close-api-keys-modal");
const apiKeyCreateForm = $("api-key-create-form");
const apiKeyNameInput = $("api-key-name-input");
const apiKeyCreatedBox = $("api-key-created-box");
const apiKeySnippetOutput = $("api-key-snippet-output");
const apiKeyCopySnippetBtn = $("api-key-copy-snippet");
const apiKeyPreviewWidgetBtn = $("api-key-preview-widget");
const apiKeysListEl = $("api-keys-list");

let lastCreatedWidgetKey = null;

async function refreshApiKeysList() {
    if (!apiKeysListEl) return;
    apiKeysListEl.innerHTML = '<p class="api-keys-muted">Loading API keys...</p>';
    try {
        const res = await fetch("/api-keys");
        const data = await res.json();
        const items = data.api_keys || [];
        apiKeysListEl.innerHTML = "";
        if (!items.length) {
            apiKeysListEl.innerHTML = '<p class="api-keys-muted">No API keys created yet.</p>';
            return;
        }
        items.forEach((k) => {
            const row = document.createElement("div");
            row.className = "api-key-row";
            const meta = document.createElement("div");
            meta.className = "api-key-meta";
            const title = document.createElement("strong");
            title.textContent = `${k.name} (${k.key_prefix}...)`;
            const sub = document.createElement("span");
            sub.className = "api-key-sub";
            const docCount = Array.isArray(k.document_ids) ? k.document_ids.length : 0;
            const status = k.revoked_at ? "Revoked" : "Active";
            sub.textContent = `${status} · ${docCount} doc(s) · ${k.requests_count || 0} requests`;
            meta.appendChild(title);
            meta.appendChild(sub);
            row.appendChild(meta);

            if (!k.revoked_at) {
                const revBtn = document.createElement("button");
                revBtn.type = "button";
                revBtn.className = "secondary-button";
                revBtn.textContent = "Revoke";
                revBtn.addEventListener("click", async () => {
                    const r = await fetch(`/api-keys/${encodeURIComponent(k.id)}`, { method: "DELETE" });
                    if (r.ok) {
                        showToast("API key revoked.");
                        await refreshApiKeysList();
                    } else {
                        showToast("Could not revoke API key.", { type: "error" });
                    }
                });
                row.appendChild(revBtn);
            }
            apiKeysListEl.appendChild(row);
        });
    } catch {
        showToast("Failed to load API keys.", { type: "error" });
    }
}

if (apiKeysBtn && apiKeysModal) {
    apiKeysBtn.addEventListener("click", async () => {
        apiKeyCreatedBox.hidden = true;
        apiKeysModal.hidden = false;
        openLayer(apiKeysModal, { trigger: apiKeysBtn, isModal: true, onClose: () => { apiKeysModal.hidden = true; } });
        await refreshApiKeysList();
    });
}
if (closeApiKeysModalBtn && apiKeysModal) {
    closeApiKeysModalBtn.addEventListener("click", () => closeLayer(apiKeysModal));
    apiKeysModal.addEventListener("click", (e) => { if (e.target === apiKeysModal) closeLayer(apiKeysModal); });
}
if (apiKeyCreateForm) {
    apiKeyCreateForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = apiKeyNameInput.value.trim();
        if (!name) return;
        const docIds = [...selectedDocumentIds];
        if (!docIds.length) {
            showToast("Select at least one PDF in the sidebar first.", { type: "error" });
            return;
        }
        const submitBtn = apiKeyCreateForm.querySelector('button[type="submit"]');
        if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Generating..."; }
        try {
            const r = await fetch("/api-keys", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name, document_ids: docIds }),
            });
            const j = await r.json().catch(() => ({}));
            if (!r.ok) {
                showToast(j.error || "Could not create API key.", { type: "error" });
                return;
            }
            lastCreatedWidgetKey = j.api_key.api_key;
            apiKeyNameInput.value = "";
            apiKeySnippetOutput.value = `<script src="${window.location.origin}/widget.js" data-api-key="${lastCreatedWidgetKey}" data-title="Ask our Docs"><\/script>`;
            apiKeyCreatedBox.hidden = false;
            showToast("Scoped API key created.");
            await refreshApiKeysList();
        } finally {
            if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Generate Key"; }
        }
    });
}
if (apiKeyCopySnippetBtn) {
    apiKeyCopySnippetBtn.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(apiKeySnippetOutput.value);
            showToast("Embed snippet copied.");
        } catch {
            apiKeySnippetOutput.select();
            document.execCommand("copy");
            showToast("Snippet copied.");
        }
    });
}
if (apiKeyPreviewWidgetBtn) {
    apiKeyPreviewWidgetBtn.addEventListener("click", () => {
        if (!lastCreatedWidgetKey) return;
        const existing = document.getElementById("talktopdf-widget-root");
        if (existing) existing.remove();
        const s = document.createElement("script");
        s.src = `${window.location.origin}/widget.js?ts=${Date.now()}`;
        s.setAttribute("data-api-key", lastCreatedWidgetKey);
        s.setAttribute("data-title", "Ask our Docs");
        s.setAttribute("data-theme", document.documentElement.getAttribute("data-theme") || "auto");
        document.body.appendChild(s);
        closeLayer(apiKeysModal);
        showToast("Widget loaded at bottom-right!");
    });
}

// ============================================================================
// Team Workspaces & Shareable Citation Links UI (#36)
// ============================================================================

const workspacesBtn = $("workspaces-btn");
const workspacesModal = $("workspaces-modal");
const closeWorkspacesModalBtn = $("close-workspaces-modal");
const wsCreateForm = $("ws-create-form");
const wsNameInput = $("ws-name-input");
const wsListEl = $("ws-list");
const wsDetailEl = $("ws-detail");

const shareModal = $("share-modal");
const closeShareModalBtn = $("close-share-modal");
const shareTtlSelect = $("share-ttl-select");
const shareCreateBtn = $("share-create-btn");
const shareResultWrap = $("share-result-wrap");
const shareUrlInput = $("share-url-input");
const shareOpenLink = $("share-open-link");
const shareCopyBtn = $("share-copy-btn");
const shareRevokeBtn = $("share-revoke-btn");

let activeWorkspaceId = null;
let sharingConvId = null;

async function refreshWorkspaceList(selectId = null) {
    if (!wsListEl) return;
    try {
        const res = await fetch("/workspaces");
        const data = await res.json();
        const items = data.workspaces || [];
        wsListEl.innerHTML = "";
        if (!items.length) {
            wsListEl.innerHTML = '<p class="ws-empty">No workspaces yet.</p>';
            wsDetailEl.innerHTML = '<p class="ws-empty">Create a workspace to collaborate with your team.</p>';
            return;
        }
        if (selectId) activeWorkspaceId = selectId;
        if (!activeWorkspaceId || !items.some((w) => w.id === activeWorkspaceId)) {
            activeWorkspaceId = items[0].id;
        }
        items.forEach((ws) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = `ws-item${ws.id === activeWorkspaceId ? " active" : ""}`;
            const nameSpan = document.createElement("span");
            nameSpan.textContent = ws.name;
            const rolePill = document.createElement("span");
            rolePill.className = "ws-role-pill";
            rolePill.textContent = ws.role;
            btn.appendChild(nameSpan);
            btn.appendChild(rolePill);
            btn.addEventListener("click", () => {
                activeWorkspaceId = ws.id;
                refreshWorkspaceList(ws.id);
            });
            wsListEl.appendChild(btn);
        });
        await loadWorkspaceDetail(activeWorkspaceId);
    } catch {
        showToast("Failed to load workspaces.", { type: "error" });
    }
}

async function loadWorkspaceDetail(wsId) {
    if (!wsDetailEl || !wsId) return;
    try {
        const res = await fetch(`/workspaces/${encodeURIComponent(wsId)}`);
        const data = await res.json();
        if (!res.ok) {
            wsDetailEl.innerHTML = `<p class="ws-empty">${escapeHtml(data.error || "Unable to load workspace.")}</p>`;
            return;
        }
        const ws = data.workspace;
        const canEdit = ws.role === "owner" || ws.role === "editor";
        const isOwner = ws.role === "owner";

        wsDetailEl.innerHTML = "";
        const head = document.createElement("div");
        head.className = "ws-detail-head";
        const h = document.createElement("strong");
        h.textContent = `${ws.name} (${ws.role})`;
        head.appendChild(h);
        if (isOwner) {
            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.className = "secondary-button ws-danger-btn";
            delBtn.textContent = "Delete";
            delBtn.addEventListener("click", async () => {
                const r = await fetch(`/workspaces/${encodeURIComponent(wsId)}`, { method: "DELETE" });
                if (r.ok) {
                    activeWorkspaceId = null;
                    showToast("Workspace deleted.");
                    await refreshWorkspaceList();
                } else {
                    const err = await r.json().catch(() => ({}));
                    showToast(err.error || "Delete failed.", { type: "error" });
                }
            });
            head.appendChild(delBtn);
        }
        wsDetailEl.appendChild(head);

        const memSec = document.createElement("div");
        memSec.className = "ws-section";
        memSec.innerHTML = "<h4>Members</h4>";
        (data.members || []).forEach((m) => {
            const row = document.createElement("div");
            row.className = "ws-row";
            const label = document.createElement("span");
            label.textContent = `${m.username}${m.email ? ` (${m.email})` : ""}`;
            row.appendChild(label);
            const right = document.createElement("div");
            right.className = "ws-row-actions";
            const pill = document.createElement("span");
            pill.className = "ws-role-pill";
            pill.textContent = m.role;
            right.appendChild(pill);
            if (isOwner) {
                const rm = document.createElement("button");
                rm.type = "button";
                rm.className = "icon-close-btn";
                rm.title = "Remove member";
                rm.textContent = "×";
                rm.addEventListener("click", async () => {
                    const r = await fetch(`/workspaces/${encodeURIComponent(wsId)}/members/${encodeURIComponent(m.user_id)}`, { method: "DELETE" });
                    const j = await r.json().catch(() => ({}));
                    if (!r.ok) showToast(j.error || "Could not remove member.", { type: "error" });
                    else await loadWorkspaceDetail(wsId);
                });
                right.appendChild(rm);
            }
            row.appendChild(right);
            memSec.appendChild(row);
        });
        if (isOwner) {
            const addForm = document.createElement("form");
            addForm.className = "ws-inline-form";
            addForm.innerHTML = `
                <input type="text" class="rename-input" placeholder="Username or email" required>
                <select class="ws-role-select" aria-label="Member role">
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                    <option value="owner">Owner</option>
                </select>
                <button type="submit" class="primary-button">Add</button>
            `;
            addForm.addEventListener("submit", async (e) => {
                e.preventDefault();
                const ident = addForm.querySelector("input").value.trim();
                const role = addForm.querySelector("select").value;
                const payload = ident.includes("@") ? { email: ident, role } : { username: ident, role };
                const r = await fetch(`/workspaces/${encodeURIComponent(wsId)}/members`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload),
                });
                const j = await r.json().catch(() => ({}));
                if (!r.ok) showToast(j.error || "Could not add member.", { type: "error" });
                else {
                    showToast("Member updated.");
                    await loadWorkspaceDetail(wsId);
                }
            });
            memSec.appendChild(addForm);
        }
        wsDetailEl.appendChild(memSec);

        const docSec = document.createElement("div");
        docSec.className = "ws-section";
        docSec.innerHTML = "<h4>Shared Documents</h4>";
        const docs = data.documents || [];
        if (!docs.length) docSec.innerHTML += '<p class="ws-empty">No documents shared yet.</p>';
        docs.forEach((d) => {
            const row = document.createElement("div");
            row.className = "ws-row";
            const openBtn = document.createElement("button");
            openBtn.type = "button";
            openBtn.className = "text-link-btn";
            openBtn.textContent = `${d.filename || d.document_id}${d.page_count ? ` (${d.page_count}p)` : ""}`;
            openBtn.addEventListener("click", () => openWorkspaceDocPreview(wsId, d, openBtn));
            row.appendChild(openBtn);
            if (canEdit) {
                const rm = document.createElement("button");
                rm.type = "button";
                rm.className = "icon-close-btn";
                rm.textContent = "×";
                rm.addEventListener("click", async () => {
                    await fetch(`/workspaces/${encodeURIComponent(wsId)}/documents/${encodeURIComponent(d.document_id)}`, { method: "DELETE" });
                    await loadWorkspaceDetail(wsId);
                });
                row.appendChild(rm);
            }
            docSec.appendChild(row);
        });
        if (canEdit && selectedDocumentIds.size > 0) {
            const shareDocBtn = document.createElement("button");
            shareDocBtn.type = "button";
            shareDocBtn.className = "secondary-button";
            shareDocBtn.textContent = "Share selected PDF";
            shareDocBtn.addEventListener("click", async () => {
                const docId = [...selectedDocumentIds][0];
                const r = await fetch(`/workspaces/${encodeURIComponent(wsId)}/documents`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ document_id: docId }),
                });
                const j = await r.json().catch(() => ({}));
                if (!r.ok) showToast(j.error || "Could not share document.", { type: "error" });
                else {
                    showToast("PDF shared to workspace.");
                    await loadWorkspaceDetail(wsId);
                }
            });
            docSec.appendChild(shareDocBtn);
        }
        wsDetailEl.appendChild(docSec);

        const convSec = document.createElement("div");
        convSec.className = "ws-section";
        convSec.innerHTML = "<h4>Shared Chats</h4>";
        const convs = data.conversations || [];
        if (!convs.length) convSec.innerHTML += '<p class="ws-empty">No chats shared yet.</p>';
        convs.forEach((c) => {
            const row = document.createElement("div");
            row.className = "ws-row";
            const label = document.createElement("span");
            label.textContent = c.title || "Untitled chat";
            row.appendChild(label);
            if (canEdit) {
                const rm = document.createElement("button");
                rm.type = "button";
                rm.className = "icon-close-btn";
                rm.textContent = "×";
                rm.addEventListener("click", async () => {
                    await fetch(`/workspaces/${encodeURIComponent(wsId)}/conversations/${encodeURIComponent(c.id)}`, { method: "DELETE" });
                    await loadWorkspaceDetail(wsId);
                });
                row.appendChild(rm);
            }
            convSec.appendChild(row);
        });
        if (canEdit && activeConversationId) {
            const shareChatBtn = document.createElement("button");
            shareChatBtn.type = "button";
            shareChatBtn.className = "secondary-button";
            shareChatBtn.textContent = "Share current chat";
            shareChatBtn.addEventListener("click", async () => {
                const r = await fetch(`/workspaces/${encodeURIComponent(wsId)}/conversations`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ conversation_id: activeConversationId }),
                });
                const j = await r.json().catch(() => ({}));
                if (!r.ok) showToast(j.error || "Could not share chat.", { type: "error" });
                else {
                    showToast("Chat shared to workspace.");
                    await loadWorkspaceDetail(wsId);
                }
            });
            convSec.appendChild(shareChatBtn);
        }
        wsDetailEl.appendChild(convSec);
    } catch {
        wsDetailEl.innerHTML = '<p class="ws-empty">Error loading workspace details.</p>';
    }
}

if (workspacesBtn && workspacesModal) {
    workspacesBtn.addEventListener("click", async () => {
        workspacesModal.hidden = false;
        openLayer(workspacesModal, { trigger: workspacesBtn, isModal: true, onClose: () => { workspacesModal.hidden = true; } });
        await refreshWorkspaceList();
    });
}
if (closeWorkspacesModalBtn && workspacesModal) {
    closeWorkspacesModalBtn.addEventListener("click", () => closeLayer(workspacesModal));
    workspacesModal.addEventListener("click", (e) => { if (e.target === workspacesModal) closeLayer(workspacesModal); });
}
if (wsCreateForm) {
    wsCreateForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = wsNameInput.value.trim();
        if (!name) return;
        const r = await fetch("/workspaces", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
            showToast(j.error || "Could not create workspace.", { type: "error" });
            return;
        }
        wsNameInput.value = "";
        showToast("Workspace created.");
        await refreshWorkspaceList(j.workspace.id);
    });
}

function openShareModal(conv, triggerBtn = null) {
    if (!shareModal || !conv) return;
    sharingConvId = conv.id;
    shareResultWrap.hidden = true;
    shareUrlInput.value = "";
    shareModal.hidden = false;
    openLayer(shareModal, { trigger: triggerBtn, isModal: true, onClose: () => { shareModal.hidden = true; } });
}
if (closeShareModalBtn && shareModal) {
    closeShareModalBtn.addEventListener("click", () => closeLayer(shareModal));
    shareModal.addEventListener("click", (e) => { if (e.target === shareModal) closeLayer(shareModal); });
}
if (shareCreateBtn) {
    shareCreateBtn.addEventListener("click", async () => {
        if (!sharingConvId) return;
        const rawTtl = shareTtlSelect.value;
        const body = rawTtl ? { ttl_seconds: Number(rawTtl) } : {};
        const r = await fetch(`/conversations/${encodeURIComponent(sharingConvId)}/share`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
            showToast(j.error || "Could not create share link.", { type: "error" });
            return;
        }
        shareUrlInput.value = j.url;
        shareOpenLink.href = j.url;
        shareResultWrap.hidden = false;
        showToast("Share link created.");
    });
}
if (shareCopyBtn) {
    shareCopyBtn.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(shareUrlInput.value);
            showToast("Link copied to clipboard.");
        } catch {
            shareUrlInput.select();
            document.execCommand("copy");
            showToast("Link copied.");
        }
    });
}
if (shareRevokeBtn) {
    shareRevokeBtn.addEventListener("click", async () => {
        if (!sharingConvId) return;
        const r = await fetch(`/conversations/${encodeURIComponent(sharingConvId)}/share`, { method: "DELETE" });
        if (r.ok) {
            shareResultWrap.hidden = true;
            shareUrlInput.value = "";
            showToast("All share links revoked.");
        } else {
            showToast("Could not revoke links.", { type: "error" });
        }
    });
}

const wsPreviewModal = $("ws-preview-modal");
const wsPreviewTitle = $("ws-preview-title");
const wsPreviewPrev = $("ws-preview-prev");
const wsPreviewNext = $("ws-preview-next");
const wsPreviewPageLabel = $("ws-preview-page-label");
const wsPreviewStatus = $("ws-preview-status");
const wsPreviewImg = $("ws-preview-img");
const closeWsPreviewModalBtn = $("close-ws-preview-modal");

let wsPreviewState = { wsId: null, docId: null, page: 1, totalPages: 1 };

function renderWorkspacePreviewPage() {
    if (!wsPreviewModal || !wsPreviewState.wsId || !wsPreviewState.docId) return;
    const { wsId, docId, page, totalPages } = wsPreviewState;
    wsPreviewPageLabel.textContent = `Page ${page} of ${totalPages}`;
    wsPreviewPrev.disabled = page <= 1;
    wsPreviewNext.disabled = page >= totalPages;
    wsPreviewStatus.textContent = "Loading page...";
    wsPreviewStatus.hidden = false;
    wsPreviewImg.hidden = true;
    wsPreviewImg.onload = () => {
        wsPreviewStatus.hidden = true;
        wsPreviewImg.hidden = false;
    };
    wsPreviewImg.onerror = () => {
        wsPreviewStatus.textContent = "Could not load this page preview.";
        wsPreviewStatus.hidden = false;
        wsPreviewImg.hidden = true;
    };
    wsPreviewImg.src = `/workspaces/${encodeURIComponent(wsId)}/documents/${encodeURIComponent(docId)}/page/${page}`;
}

function openWorkspaceDocPreview(wsId, doc, triggerEl = null) {
    if (!wsPreviewModal) return;
    wsPreviewState = {
        wsId,
        docId: doc.document_id,
        page: 1,
        totalPages: Math.max(1, Number(doc.page_count || 1)),
    };
    wsPreviewTitle.textContent = doc.filename || "Document Preview";
    wsPreviewModal.hidden = false;
    openLayer(wsPreviewModal, { trigger: triggerEl, isModal: true, onClose: () => { wsPreviewModal.hidden = true; } });
    renderWorkspacePreviewPage();
}

if (wsPreviewPrev) {
    wsPreviewPrev.addEventListener("click", () => {
        if (wsPreviewState.page > 1) {
            wsPreviewState.page -= 1;
            renderWorkspacePreviewPage();
        }
    });
}
if (wsPreviewNext) {
    wsPreviewNext.addEventListener("click", () => {
        if (wsPreviewState.page < wsPreviewState.totalPages) {
            wsPreviewState.page += 1;
            renderWorkspacePreviewPage();
        }
    });
}
if (closeWsPreviewModalBtn && wsPreviewModal) {
    closeWsPreviewModalBtn.addEventListener("click", () => closeLayer(wsPreviewModal));
    wsPreviewModal.addEventListener("click", (e) => { if (e.target === wsPreviewModal) closeLayer(wsPreviewModal); });
}

// ============================================================================
// Usage Analytics Dashboard UI (#39)
// ============================================================================

const analyticsBtn = $("analytics-btn");
const analyticsModal = $("analytics-modal");
const closeAnalyticsModalBtn = $("close-analytics-modal");
const analyticsDaysSelect = $("analytics-days-select");
const analyticsBody = $("analytics-body");

function buildDailyVolumeChart(daily) {
    const card = document.createElement("div");
    card.className = "analytics-chart-card";
    card.innerHTML = `
        <div class="analytics-chart-head">
            <h4>Daily Query Volume</h4>
            <div class="analytics-legend">
                <span><i class="analytics-dot analytics-dot-accent"></i>Answered</span>
                <span><i class="analytics-dot analytics-dot-warn"></i>Unanswered</span>
            </div>
        </div>
    `;
    if (!daily || !daily.length) {
        const empty = document.createElement("p");
        empty.className = "analytics-muted";
        empty.textContent = "No query activity yet in this period.";
        card.appendChild(empty);
        return card;
    }

    const W = 460;
    const H = 165;
    const padL = 28;
    const padR = 10;
    const padT = 10;
    const padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxY = Math.max(1, ...daily.map((d) => Number(d.queries || 0)));
    const slotW = plotW / daily.length;
    const barW = Math.max(6, Math.min(28, slotW * 0.62));

    let svg = `<svg class="analytics-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily query volume bar chart">`;
    [0, 0.5, 1].forEach((frac) => {
        const y = (padT + plotH * (1 - frac)).toFixed(1);
        const tick = Math.round(maxY * frac);
        svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--color-border)" stroke-dasharray="3 3"/>`;
        svg += `<text x="${padL - 6}" y="${Number(y) + 4}" text-anchor="end" font-size="10" fill="var(--color-text-muted)">${tick}</text>`;
    });

    daily.forEach((d, idx) => {
        const total = Number(d.queries || 0);
        const unans = Math.min(total, Number(d.unanswered || 0));
        const ans = Math.max(0, total - unans);
        const totalH = (total / maxY) * plotH;
        const ansH = (ans / maxY) * plotH;
        const unansH = (unans / maxY) * plotH;
        const x = padL + idx * slotW + (slotW - barW) / 2;
        const yTop = padT + plotH - totalH;

        svg += `<g><title>${escapeHtml(d.date)}: ${total} queries (${unans} unanswered)</title>`;
        if (ansH > 0) {
            svg += `<rect x="${x.toFixed(1)}" y="${(padT + plotH - ansH).toFixed(1)}" width="${barW.toFixed(1)}" height="${ansH.toFixed(1)}" rx="3" fill="var(--color-accent)"/>`;
        }
        if (unansH > 0) {
            svg += `<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${unansH.toFixed(1)}" rx="3" fill="var(--color-warn)"/>`;
        }
        if (daily.length <= 10 || idx === 0 || idx === daily.length - 1 || idx === Math.floor(daily.length / 2)) {
            svg += `<text x="${(x + barW / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" font-size="10" fill="var(--color-text-muted)">${escapeHtml((d.date || "").slice(5))}</text>`;
        }
        svg += `</g>`;
    });
    svg += `</svg>`;
    card.insertAdjacentHTML("beforeend", svg);
    return card;
}

function buildQualityDonutCard(s) {
    const card = document.createElement("div");
    card.className = "analytics-chart-card";
    card.innerHTML = `<div class="analytics-chart-head"><h4>Quality &amp; Cache Efficiency</h4></div>`;

    const total = Number(s.total_queries || 0);
    const ans = Number(s.answered_queries || 0);
    const cached = Number(s.cached_hits || 0);
    const ansPct = total > 0 ? Math.round((ans / total) * 100) : 100;
    const cachePct = total > 0 ? Math.round((cached / total) * 100) : 0;

    const r = 42;
    const circ = 2 * Math.PI * r;
    const ansLen = (ansPct / 100) * circ;

    card.insertAdjacentHTML("beforeend", `
        <div class="analytics-donut-wrap">
            <svg class="analytics-donut-svg" viewBox="0 0 112 112" role="img" aria-label="Answered rate ${ansPct}%">
                <circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-surface-muted)" stroke-width="12"/>
                <circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-accent)" stroke-width="12"
                    stroke-dasharray="${ansLen.toFixed(1)} ${circ.toFixed(1)}" stroke-linecap="round"
                    transform="rotate(-90 56 56)"/>
                <text x="56" y="53" text-anchor="middle" font-size="18" font-weight="700" fill="var(--color-text)">${total > 0 ? ansPct + "%" : "—"}</text>
                <text x="56" y="69" text-anchor="middle" font-size="10" fill="var(--color-text-muted)">Answered</text>
            </svg>
            <div class="analytics-bars-stack">
                <div class="analytics-meter-row">
                    <div class="analytics-meter-top"><span>Answer Rate</span><strong>${ansPct}%</strong></div>
                    <div class="analytics-meter-track"><div class="analytics-meter-fill" style="width:${ansPct}%"></div></div>
                </div>
                <div class="analytics-meter-row">
                    <div class="analytics-meter-top"><span>Cache Hit Rate</span><strong>${cachePct}%</strong></div>
                    <div class="analytics-meter-track"><div class="analytics-meter-fill" style="width:${cachePct}%"></div></div>
                </div>
                <div class="analytics-meter-row">
                    <div class="analytics-meter-top"><span>Unanswered Gaps</span><strong>${s.unanswered_queries ?? 0}</strong></div>
                    <div class="analytics-meter-track"><div class="analytics-meter-fill analytics-meter-fill-warn" style="width:${total > 0 ? (100 - ansPct) : 0}%"></div></div>
                </div>
            </div>
        </div>
    `);
    return card;
}

async function loadAnalyticsDashboard() {
    if (!analyticsBody) return;
    const days = analyticsDaysSelect ? analyticsDaysSelect.value : "30";
    analyticsBody.innerHTML = '<p class="analytics-muted">Loading analytics...</p>';
    try {
        const res = await fetch(`/analytics?days=${encodeURIComponent(days)}`);
        const data = await res.json();
        if (!res.ok) {
            analyticsBody.innerHTML = `<p class="analytics-muted">${escapeHtml(data.error || "Unable to load analytics.")}</p>`;
            return;
        }
        const s = data.summary || {};
        analyticsBody.innerHTML = "";

        const totalQ = Number(s.total_queries ?? 0);
        const totalTokens = Number(s.total_tokens ?? 0);
        const cachedHits = Number(s.cached_hits ?? 0);
        const avgTok = totalQ > 0 ? Math.round(totalTokens / totalQ) : 0;

        const kpis = document.createElement("div");
        kpis.className = "analytics-kpis";
        [
            ["Total Queries", totalQ.toLocaleString(), `${s.answered_queries ?? 0} answered`],
            ["Cache Hits", cachedHits.toLocaleString(), `${totalQ > 0 ? Math.round((cachedHits / totalQ) * 100) : 0}% quota saved`],
            ["Unanswered Gaps", (s.unanswered_queries ?? 0).toLocaleString(), "Needs doc coverage"],
            ["Gemini Tokens", totalTokens.toLocaleString(), `~${avgTok.toLocaleString()} / query`],
            ["Library", `${s.total_documents ?? 0} PDFs`, `${s.total_pages ?? 0} pages · ${s.total_chunks ?? 0} chunks`],
        ].forEach(([label, val, sub]) => {
            const card = document.createElement("div");
            card.className = "analytics-kpi";
            card.innerHTML = `
                <span class="analytics-kpi-label">${escapeHtml(label)}</span>
                <span class="analytics-kpi-value">${escapeHtml(String(val))}</span>
                <span class="analytics-kpi-sub">${escapeHtml(String(sub))}</span>
            `;
            kpis.appendChild(card);
        });
        analyticsBody.appendChild(kpis);

        const chartsGrid = document.createElement("div");
        chartsGrid.className = "analytics-charts-grid";
        chartsGrid.appendChild(buildDailyVolumeChart(data.daily_volume || []));
        chartsGrid.appendChild(buildQualityDonutCard(s));
        analyticsBody.appendChild(chartsGrid);

        const renderListSection = (titleText, items, emptyText, isGap = false) => {
            const sec = document.createElement("div");
            sec.className = "analytics-section";
            const h = document.createElement("h4");
            h.textContent = titleText;
            sec.appendChild(h);
            if (!items || !items.length) {
                const p = document.createElement("p");
                p.className = "analytics-muted";
                p.textContent = emptyText;
                sec.appendChild(p);
                return sec;
            }
            const maxCount = Math.max(1, ...items.map((x) => Number(x.count || 0)));
            const list = document.createElement("div");
            list.className = "analytics-list";
            items.forEach((item) => {
                const row = document.createElement("div");
                row.className = "analytics-row";
                const bar = document.createElement("div");
                bar.className = `analytics-row-bar${isGap ? " analytics-row-bar-warn" : ""}`;
                bar.style.width = `${Math.round((Number(item.count || 0) / maxCount) * 100)}%`;
                const q = document.createElement("span");
                q.className = "analytics-row-q";
                q.textContent = item.question;
                q.title = item.question;
                const badge = document.createElement("span");
                badge.className = `analytics-badge${isGap ? " analytics-badge-warn" : ""}`;
                badge.textContent = `${item.count}×`;
                row.appendChild(bar);
                row.appendChild(q);
                row.appendChild(badge);
                list.appendChild(row);
            });
            sec.appendChild(list);
            return sec;
        };

        const listsGrid = document.createElement("div");
        listsGrid.className = "analytics-lists-grid";
        listsGrid.appendChild(
            renderListSection("Top Questions", data.top_questions, "No questions asked in this period.")
        );
        listsGrid.appendChild(
            renderListSection("Unanswered & Low-Grounding Gaps", data.unanswered_gaps, "No unanswered query gaps found.", true)
        );
        analyticsBody.appendChild(listsGrid);
    } catch {
        analyticsBody.innerHTML = '<p class="analytics-muted">Failed to load analytics.</p>';
    }
}

if (analyticsBtn && analyticsModal) {
    analyticsBtn.addEventListener("click", async () => {
        analyticsModal.hidden = false;
        openLayer(analyticsModal, { trigger: analyticsBtn, isModal: true, onClose: () => { analyticsModal.hidden = true; } });
        await loadAnalyticsDashboard();
    });
}
if (closeAnalyticsModalBtn && analyticsModal) {
    closeAnalyticsModalBtn.addEventListener("click", () => closeLayer(analyticsModal));
    analyticsModal.addEventListener("click", (e) => { if (e.target === analyticsModal) closeLayer(analyticsModal); });
}
if (analyticsDaysSelect) {
    analyticsDaysSelect.addEventListener("change", () => loadAnalyticsDashboard());
}

// ============================================================================
// Init
// ============================================================================
loadDocuments();
loadConversations();
renderEmptyChat();
updateSendButtonState();
checkReadiness();
handleCloudSyncRedirect();
