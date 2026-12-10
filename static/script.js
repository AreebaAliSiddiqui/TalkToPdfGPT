// -------------------------
// State
// -------------------------

const MAX_PDF_BYTES = 10 * 1024 * 1024;
let documents = [];
let selectedDocumentIds = new Set(
    JSON.parse(localStorage.getItem("talktopdf-selected-docs") || "[]")
);
let chatHistory = [];
let conversationLog = [];
let activeConversationId = null;
let conversations = [];
let isStreaming = false;
let pendingDeleteTimers = new Map();

// -------------------------
// Elements
// -------------------------

const uploadForm = document.getElementById("upload-form");
const fileInput = document.getElementById("pdf-file");
const dropzone = document.getElementById("dropzone");
const selectedFileInfo = document.getElementById("selected-file-info");
const selectedFileName = document.getElementById("selected-file-name");
const selectedFileSize = document.getElementById("selected-file-size");
const clearSelectedFileBtn = document.getElementById("clear-selected-file");
const uploadProgressWrap = document.getElementById("upload-progress-wrap");
const uploadProgressBar = document.getElementById("upload-progress-bar");
const uploadProgressLabel = document.getElementById("upload-progress-label");
const uploadButton = document.getElementById("upload-button");
const uploadStatus = document.getElementById("upload-status");

const documentList = document.getElementById("document-list");
const selectedCountBadge = document.getElementById("selected-count-badge");
const libraryActions = document.getElementById("library-actions");
const insightsButton = document.getElementById("insights-button");
const quizButton = document.getElementById("quiz-button");

const insightsBanner = document.getElementById("insights-banner");
const insightsContent = document.getElementById("insights-content");
const closeInsightsBtn = document.getElementById("close-insights");

const activeDocPill = document.getElementById("active-doc-pill");
const activeDocPillText = document.getElementById("active-doc-pill-text");
const activeDocPages = document.getElementById("active-doc-pages");
const chatSubtitle = document.getElementById("chat-subtitle");
const chatMessages = document.getElementById("chat-messages");
const jumpToLatestBtn = document.getElementById("jump-to-latest");
const noDocBanner = document.getElementById("no-doc-banner");
const chooseDocBtn = document.getElementById("choose-doc-btn");

const clearChatButton = document.getElementById("clear-chat");
const exportChatButton = document.getElementById("export-chat");
const personaSelect = document.getElementById("persona-select");
const compareToggleWrap = document.getElementById("compare-toggle-wrap");
const compareModeCheckbox = document.getElementById("compare-mode-checkbox");

const questionForm = document.getElementById("question-form");
const questionInput = document.getElementById("question");
const askButton = document.getElementById("ask-button");
const voiceInputButton = document.getElementById("voice-input-button");

const sourceModal = document.getElementById("source-modal");
const sourceModalTitle = document.getElementById("source-modal-title");
const sourceModalBody = document.getElementById("source-modal-body");
const closeSourceModal = document.getElementById("close-source-modal");

const pagePreviewModal = document.getElementById("page-preview-modal");
const pagePreviewImg = document.getElementById("page-preview-img");
const modalTitle = document.getElementById("modal-title");
const closePreviewModal = document.getElementById("close-preview-modal");

const quizModal = document.getElementById("quiz-modal");
const quizBody = document.getElementById("quiz-body");
const closeQuizModal = document.getElementById("close-quiz-modal");

const confirmModal = document.getElementById("confirm-modal");
const confirmModalMessage = document.getElementById("confirm-modal-message");
const confirmCancelBtn = document.getElementById("confirm-cancel-btn");
const confirmOkBtn = document.getElementById("confirm-ok-btn");
const closeConfirmModal = document.getElementById("close-confirm-modal");

const themeToggle = document.getElementById("theme-toggle");
const sidebar = document.getElementById("sidebar");
const sidebarToggle = document.getElementById("sidebar-toggle");
const closeSidebarBtn = document.getElementById("close-sidebar-btn");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const conversationList = document.getElementById("conversation-list");
const newChatBtn = document.getElementById("new-chat-btn");
const toastContainer = document.getElementById("toast-container");

// -------------------------
// Toasts & Confirm Dialog
// -------------------------

function showToast(message, { type = "info", actionLabel = null, onAction = null, duration = 3500 } = {}) {
    const toast = document.createElement("div");
    toast.classList.add("toast");
    if (type === "error") toast.classList.add("toast-error");

    const textSpan = document.createElement("span");
    textSpan.textContent = message;
    toast.appendChild(textSpan);

    let dismissed = false;
    const dismiss = () => {
        if (dismissed) return;
        dismissed = true;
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

    toastContainer.appendChild(toast);
    setTimeout(dismiss, duration);
    return dismiss;
}

let confirmCallback = null;
function openConfirm(message, onConfirm) {
    confirmModalMessage.textContent = message;
    confirmCallback = onConfirm;
    confirmModal.hidden = false;
    confirmOkBtn.focus();
}

function closeConfirm() {
    confirmModal.hidden = true;
    confirmCallback = null;
}

confirmCancelBtn.addEventListener("click", closeConfirm);
closeConfirmModal.addEventListener("click", closeConfirm);
confirmOkBtn.addEventListener("click", () => {
    const cb = confirmCallback;
    closeConfirm();
    if (cb) cb();
});

// -------------------------
// Theme & Sidebar Controls
// -------------------------

function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("talktopdf-theme", theme);
}

const savedTheme = localStorage.getItem("talktopdf-theme");
if (savedTheme) {
    applyTheme(savedTheme);
} else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
    applyTheme("dark");
}

themeToggle?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
});

function setSidebarCollapsed(collapsed) {
    if (!sidebar) return;
    sidebar.classList.toggle("collapsed", collapsed);
    localStorage.setItem("talktopdf-sidebar-collapsed", collapsed ? "1" : "0");
    if (sidebarBackdrop) {
        const isMobile = window.innerWidth <= 900;
        sidebarBackdrop.hidden = collapsed || !isMobile;
    }
}

if (localStorage.getItem("talktopdf-sidebar-collapsed") === "1") {
    setSidebarCollapsed(true);
}

sidebarToggle?.addEventListener("click", () => {
    setSidebarCollapsed(!sidebar.classList.contains("collapsed"));
});

closeSidebarBtn?.addEventListener("click", () => setSidebarCollapsed(true));
sidebarBackdrop?.addEventListener("click", () => setSidebarCollapsed(true));

[sourceModal, pagePreviewModal, quizModal, confirmModal].forEach((modal) => {
    modal?.addEventListener("click", (event) => {
        if (event.target === modal) {
            modal.hidden = true;
            if (modal === pagePreviewModal) pagePreviewImg.src = "";
        }
    });
});

closeSourceModal?.addEventListener("click", () => { sourceModal.hidden = true; });
closePreviewModal?.addEventListener("click", () => {
    pagePreviewModal.hidden = true;
    pagePreviewImg.src = "";
});
closeQuizModal?.addEventListener("click", () => { quizModal.hidden = true; });

document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        setSidebarCollapsed(!sidebar.classList.contains("collapsed"));
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        startNewChat();
        questionInput.focus();
    } else if (event.key === "Escape") {
        if (!confirmModal.hidden) closeConfirm();
        if (!sourceModal.hidden) sourceModal.hidden = true;
        if (!pagePreviewModal.hidden) {
            pagePreviewModal.hidden = true;
            pagePreviewImg.src = "";
        }
        if (!quizModal.hidden) quizModal.hidden = true;
        if (window.innerWidth <= 900 && !sidebar.classList.contains("collapsed")) {
            setSidebarCollapsed(true);
        }
    }
});

// -------------------------
// Helpers & Scroll Behavior
// -------------------------

function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatShortDate(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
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

function isNearBottom() {
    const threshold = 90;
    return chatMessages.scrollHeight - chatMessages.scrollTop - chatMessages.clientHeight < threshold;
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

function autoResizeTextarea() {
    questionInput.style.height = "auto";
    questionInput.style.height = `${Math.min(questionInput.scrollHeight, 160)}px`;
}

function updateSendButtonState() {
    const hasText = questionInput.value.trim().length > 0;
    askButton.disabled = isStreaming || !hasText;
}

questionInput.addEventListener("input", () => {
    autoResizeTextarea();
    updateSendButtonState();
});

questionInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        if (!askButton.disabled) {
            questionForm.requestSubmit();
        }
    }
});

function setUploadStatus(message, statusType) {
    if (!message) {
        uploadStatus.hidden = true;
        uploadStatus.textContent = "";
        return;
    }
    uploadStatus.hidden = false;
    uploadStatus.textContent = message;
    uploadStatus.classList.remove("status-processing", "status-success", "status-error");
    if (statusType) uploadStatus.classList.add(statusType);
}

function saveSelectedDocsToStorage() {
    localStorage.setItem("talktopdf-selected-docs", JSON.stringify([...selectedDocumentIds]));
}

function updateChatAvailability() {
    const count = selectedDocumentIds.size;
    const hasDocs = count > 0;

    libraryActions.hidden = !hasDocs;
    compareToggleWrap.hidden = count < 2;
    if (count < 2) compareModeCheckbox.checked = false;

    selectedCountBadge.textContent = `${count} selected`;

    if (!hasDocs) {
        activeDocPill.hidden = true;
        chatSubtitle.hidden = false;
        chatSubtitle.textContent = documents.length ? "Select a PDF in the sidebar" : "No document selected";
        noDocBanner.hidden = !(activeConversationId || chatHistory.length > 0);
        questionInput.placeholder = "Ask a question (select a PDF first)...";
    } else {
        noDocBanner.hidden = true;
        chatSubtitle.hidden = true;
        activeDocPill.hidden = false;

        const selectedDocs = documents.filter((d) => selectedDocumentIds.has(d.document_id));
        const totalPages = selectedDocs.reduce((sum, d) => sum + (d.page_count || 0), 0);

        if (count === 1 && selectedDocs[0]) {
            activeDocPillText.textContent = selectedDocs[0].filename;
            activeDocPages.textContent = `${totalPages}p`;
            questionInput.placeholder = `Ask about ${selectedDocs[0].filename}...`;
        } else {
            activeDocPillText.textContent = `${count} PDFs`;
            activeDocPages.textContent = `${totalPages}p`;
            questionInput.placeholder = `Ask across ${count} selected PDFs...`;
        }
    }

    const starterPrompts = document.getElementById("starter-prompts");
    if (starterPrompts) {
        starterPrompts.hidden = !hasDocs;
    }
    updateSendButtonState();
}

chooseDocBtn?.addEventListener("click", () => {
    setSidebarCollapsed(false);
});

function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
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

    const formatInline = (line) =>
        line
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/\*(.+?)\*/g, "<em>$1</em>")
            .replace(/`([^`]+)`/g, "<code>$1</code>")
            .replace(/\[(\d+)(?:,\s*Page\s*\d+)?\]/gi, (_, num) => {
                const src = sources.find((s, idx) => String(s.index || idx + 1) === String(num));
                const preview = src ? escapeHtml(`Page ${src.page_number}: ${src.snippet || ""}`) : `Source ${num}`;
                return `<span class="cite-wrap"><button type="button" class="inline-cite" data-cite="${num}" aria-label="Source ${num}">${num}</button><span class="cite-popover">${preview}</span></span>`;
            });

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
                `<div class="code-block"><div class="code-block-header"><span>${lang}</span></div><pre><code>${codeLines.join("\n")}</code></pre></div>`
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

            const parseRow = (rowStr) =>
                rowStr.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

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
                headers.forEach((_, colIdx) => {
                    tableHtml += `<td>${formatInline(row[colIdx] || "")}</td>`;
                });
                tableHtml += "</tr>";
            });
            tableHtml += "</tbody></table></div>";
            htmlParts.push(tableHtml);
            continue;
        }

        const headingMatch = line.match(/^(#{1,3})\s+(.+)$/);
        if (headingMatch) {
            closeList();
            const level = headingMatch[1].length;
            htmlParts.push(`<h${level}>${formatInline(headingMatch[2])}</h${level}>`);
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

function renderEmptyChat() {
    const hasDocs = selectedDocumentIds.size > 0;
    chatMessages.innerHTML = `
        <div id="empty-chat" class="empty-chat">
            <div class="empty-icon" aria-hidden="true">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
                    <polyline points="14 2 14 8 20 8"/>
                    <line x1="16" y1="13" x2="8" y2="13"/>
                    <line x1="16" y1="17" x2="8" y2="17"/>
                </svg>
            </div>
            <h1 class="empty-chat-title">Ask anything about your PDFs</h1>
            <p class="empty-chat-desc" id="empty-chat-desc">
                ${hasDocs
                    ? "Pick a suggested prompt below or ask your own question."
                    : "Upload or select a document in the sidebar to ask grounded questions with inline citations and page previews."}
            </p>
            <div id="starter-prompts" class="starter-prompts" ${hasDocs ? "" : "hidden"}>
                <button type="button" class="prompt-chip" data-prompt="Summarize this document.">
                    Summarize this document
                </button>
                <button type="button" class="prompt-chip" data-prompt="What are the key takeaways?">
                    Key takeaways
                </button>
                <button type="button" class="prompt-chip" data-prompt="Explain page 1 in plain terms.">
                    Explain page 1
                </button>
            </div>
        </div>
    `;
}

// -------------------------
// Persistent Conversations
// -------------------------

function renderConversationList() {
    if (!conversationList) return;
    if (!conversations.length) {
        conversationList.innerHTML = '<div class="library-empty">No saved chats yet.</div>';
        return;
    }

    conversationList.innerHTML = "";
    const groups = { Today: [], Yesterday: [], Earlier: [] };
    conversations.forEach((conv) => {
        groups[getDateGroup(conv.updated_at)].push(conv);
    });

    ["Today", "Yesterday", "Earlier"].forEach((groupName) => {
        const items = groups[groupName];
        if (!items.length) return;

        const label = document.createElement("div");
        label.classList.add("conv-group-label");
        label.textContent = groupName;
        conversationList.appendChild(label);

        items.forEach((conv) => {
            const item = document.createElement("div");
            item.classList.add("conv-item");
            if (conv.id === activeConversationId) item.classList.add("active");

            const titleEl = document.createElement("div");
            titleEl.classList.add("conv-title");
            titleEl.textContent = conv.title || "Untitled chat";
            titleEl.title = conv.title || "Untitled chat";

            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.classList.add("conv-delete-btn");
            delBtn.textContent = "×";
            delBtn.setAttribute("aria-label", `Delete chat: ${conv.title || "Untitled"}`);
            delBtn.title = "Delete chat";
            delBtn.addEventListener("click", (event) => {
                event.stopPropagation();
                scheduleDeleteConversation(conv);
            });

            item.addEventListener("click", () => loadConversationById(conv.id));
            item.appendChild(titleEl);
            item.appendChild(delBtn);
            conversationList.appendChild(item);
        });
    });
}

async function loadConversations() {
    if (!conversationList) return;
    conversationList.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
    try {
        const resp = await fetch("/conversations");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        conversations = (data.conversations || []).filter((c) => !pendingDeleteTimers.has(c.id));
        renderConversationList();
    } catch {
        conversationList.innerHTML = "";
        const errBox = document.createElement("div");
        errBox.classList.add("state-error-box");
        errBox.innerHTML = '<span>Unable to load chats.</span><button type="button" class="secondary-button">Retry</button>';
        errBox.querySelector("button").addEventListener("click", loadConversations);
        conversationList.appendChild(errBox);
    }
}

async function loadConversationById(convId) {
    try {
        const resp = await fetch(`/conversations/${encodeURIComponent(convId)}`);
        if (!resp.ok) throw new Error("Failed");
        const data = await resp.json();
        const msgs = data.messages || [];

        activeConversationId = convId;
        chatHistory = [];
        conversationLog = [];
        chatMessages.innerHTML = "";

        // Ensure a document stays selected when opening a conversation
        if (selectedDocumentIds.size === 0 && documents.length > 0) {
            selectedDocumentIds.add(documents[0].document_id);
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
                    attachAnswerControls(wrapper, m.content || "", m.groundedness || null, pendingQ);
                    if (srcs.length) {
                        addSources(wrapper, srcs);
                    }
                    chatHistory.push({ role: "assistant", content: m.content });
                    conversationLog.push({
                        question: pendingQ,
                        answer: m.content,
                        sources: srcs,
                    });
                }
            });
            exportChatButton.disabled = conversationLog.length === 0;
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

function startNewChat() {
    questionInput.value = "";
    autoResizeTextarea();
    activeConversationId = null;
    chatHistory = [];
    conversationLog = [];
    exportChatButton.disabled = true;
    renderEmptyChat();
    renderConversationList();
    updateChatAvailability();
}

newChatBtn?.addEventListener("click", startNewChat);

// -------------------------
// Document Library
// -------------------------

function renderDocumentList() {
    if (!documents.length) {
        documentList.innerHTML = '<div class="library-empty">No PDFs uploaded yet.</div>';
        updateChatAvailability();
        return;
    }

    documentList.innerHTML = "";
    documents.forEach((doc) => {
        const isSelected = selectedDocumentIds.has(doc.document_id);

        const item = document.createElement("div");
        item.classList.add("doc-item");
        if (isSelected) item.classList.add("selected");

        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.classList.add("doc-checkbox");
        checkbox.checked = isSelected;
        checkbox.setAttribute("aria-label", `Select ${doc.filename}`);

        const icon = document.createElement("span");
        icon.classList.add("doc-icon");
        icon.setAttribute("aria-hidden", "true");
        icon.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;

        const info = document.createElement("div");
        info.classList.add("doc-info");

        const nameEl = document.createElement("div");
        nameEl.classList.add("doc-name");
        nameEl.textContent = doc.filename;
        nameEl.title = doc.filename;

        const dateStr = formatShortDate(doc.uploaded_at);
        const metaEl = document.createElement("div");
        metaEl.classList.add("doc-meta");
        metaEl.textContent = `${doc.page_count}p${dateStr ? ` · ${dateStr}` : ""}`;

        info.appendChild(nameEl);
        info.appendChild(metaEl);

        const toggleSelection = () => {
            if (selectedDocumentIds.has(doc.document_id)) {
                selectedDocumentIds.delete(doc.document_id);
            } else {
                selectedDocumentIds.add(doc.document_id);
            }
            saveSelectedDocsToStorage();
            renderDocumentList();
        };

        checkbox.addEventListener("change", toggleSelection);
        info.addEventListener("click", toggleSelection);

        const deleteBtn = document.createElement("button");
        deleteBtn.type = "button";
        deleteBtn.classList.add("doc-delete-btn");
        deleteBtn.textContent = "×";
        deleteBtn.title = `Delete ${doc.filename}`;
        deleteBtn.setAttribute("aria-label", `Delete ${doc.filename}`);
        deleteBtn.addEventListener("click", (event) => {
            event.stopPropagation();
            openConfirm(`Delete "${doc.filename}" and its indexed vectors?`, () => {
                deleteDocumentById(doc.document_id);
            });
        });

        item.appendChild(checkbox);
        item.appendChild(icon);
        item.appendChild(info);
        item.appendChild(deleteBtn);
        documentList.appendChild(item);
    });

    updateChatAvailability();
}

async function loadDocuments(selectId = null) {
    documentList.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
    try {
        const response = await fetch("/documents");
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        documents = data.documents || [];

        const validIds = new Set(documents.map((d) => d.document_id));
        selectedDocumentIds = new Set([...selectedDocumentIds].filter((id) => validIds.has(id)));

        if (selectId && validIds.has(selectId)) {
            selectedDocumentIds.add(selectId);
        } else if (selectedDocumentIds.size === 0 && documents.length > 0) {
            selectedDocumentIds.add(documents[0].document_id);
        }
        saveSelectedDocsToStorage();
        renderDocumentList();
    } catch {
        documentList.innerHTML = "";
        const errBox = document.createElement("div");
        errBox.classList.add("state-error-box");
        errBox.innerHTML = '<span>Failed to load library.</span><button type="button" class="secondary-button">Retry</button>';
        errBox.querySelector("button").addEventListener("click", () => loadDocuments(selectId));
        documentList.appendChild(errBox);
        updateChatAvailability();
    }
}

async function deleteDocumentById(documentId) {
    try {
        const response = await fetch(`/documents/${encodeURIComponent(documentId)}`, {
            method: "DELETE",
        });
        if (!response.ok) throw new Error("Delete failed");

        selectedDocumentIds.delete(documentId);
        saveSelectedDocsToStorage();
        await loadDocuments();
        if (selectedDocumentIds.size === 0) {
            insightsBanner.hidden = true;
        }
        showToast("Document deleted");
    } catch {
        showToast("Failed to delete document.", { type: "error" });
    }
}

// -------------------------
// Drag & Drop + Upload with Real Progress
// -------------------------

function resetFileSelection() {
    fileInput.value = "";
    selectedFileInfo.hidden = true;
    uploadButton.hidden = true;
    setUploadStatus("", null);
}

function handleSelectedFile(file) {
    if (!file) {
        resetFileSelection();
        return;
    }

    if (!file.name.toLowerCase().endsWith(".pdf")) {
        setUploadStatus("Only PDF files are allowed.", "status-error");
        resetFileSelection();
        return;
    }

    if (file.size > MAX_PDF_BYTES) {
        setUploadStatus("PDF exceeds the 10 MB size limit.", "status-error");
        resetFileSelection();
        return;
    }

    setUploadStatus("", null);
    selectedFileName.textContent = file.name;
    selectedFileSize.textContent = formatBytes(file.size);
    selectedFileInfo.hidden = false;
    uploadButton.hidden = false;
    uploadButton.disabled = false;
}

fileInput.addEventListener("change", () => handleSelectedFile(fileInput.files[0]));
clearSelectedFileBtn?.addEventListener("click", resetFileSelection);

dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        fileInput.click();
    }
});

["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (event) => {
        event.preventDefault();
        dropzone.classList.add("drag-over");
    });
});

["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, (event) => {
        event.preventDefault();
        dropzone.classList.remove("drag-over");
    });
});

dropzone.addEventListener("drop", (event) => {
    const files = event.dataTransfer?.files;
    if (!files || files.length === 0) return;

    const dt = new DataTransfer();
    dt.items.add(files[0]);
    fileInput.files = dt.files;
    handleSelectedFile(files[0]);
});

uploadForm.addEventListener("submit", (event) => {
    event.preventDefault();

    const file = fileInput.files[0];
    if (!file) {
        setUploadStatus("Please select a PDF first.", "status-error");
        return;
    }

    const formData = new FormData();
    formData.append("file", file);

    uploadButton.disabled = true;
    uploadButton.textContent = "Processing...";
    uploadProgressWrap.hidden = false;
    uploadProgressBar.classList.remove("indeterminate");
    uploadProgressBar.style.width = "0%";
    uploadProgressLabel.textContent = "Uploading PDF...";
    setUploadStatus("", null);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");

    xhr.upload.addEventListener("progress", (e) => {
        if (e.lengthComputable) {
            const pct = Math.round((e.loaded / e.total) * 100);
            uploadProgressBar.style.width = `${pct}%`;
            if (pct >= 100) {
                uploadProgressBar.classList.add("indeterminate");
                uploadProgressLabel.textContent = "Extracting & indexing chunks...";
            } else {
                uploadProgressLabel.textContent = `Uploading (${pct}%)...`;
            }
        }
    });

    xhr.onload = async () => {
        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        uploadButton.textContent = "Upload & Process PDF";

        let result = {};
        try {
            result = JSON.parse(xhr.responseText || "{}");
        } catch {
            // fallback
        }

        if (xhr.status < 200 || xhr.status >= 300) {
            setUploadStatus(result.error || `Upload failed (${xhr.status}).`, "status-error");
            uploadButton.disabled = false;
            return;
        }

        resetFileSelection();
        showToast("PDF indexed and ready!");
        await loadDocuments(result.document_id);
        if (chatHistory.length === 0) renderEmptyChat();
        questionInput.focus();
    };

    xhr.onerror = () => {
        uploadProgressWrap.hidden = true;
        uploadProgressBar.classList.remove("indeterminate");
        uploadButton.disabled = false;
        uploadButton.textContent = "Upload & Process PDF";
        setUploadStatus("Network error while uploading the PDF.", "status-error");
    };

    xhr.send(formData);
});

// -------------------------
// Messages, Citations, Confidence Meter & Actions
// -------------------------

function addMessage(text, className) {
    const currentEmptyChat = document.getElementById("empty-chat");
    if (currentEmptyChat) currentEmptyChat.remove();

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
        avatar.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2L15.09 8.26L22 9.27L17 14.14L18.18 21.02L12 17.77L5.82 21.02L7 14.14L2 9.27L8.91 8.26L12 2Z"/></svg>`;

        const contentCol = document.createElement("div");
        contentCol.classList.add("ai-content-col");

        if (className.includes("loading-message")) {
            message.innerHTML = '<span class="typing-dot"></span><span class="typing-dot"></span><span class="typing-dot"></span>';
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

function openSourceModal(source) {
    const idx = source.index || 1;
    const titlePrefix = source.filename ? `${source.filename} · ` : "";
    sourceModalTitle.textContent = `[${idx}] ${titlePrefix}Page ${source.page_number}`;
    sourceModalBody.innerHTML = "";

    const passage = document.createElement("div");
    passage.classList.add("source-passage-highlight");
    passage.textContent = source.snippet || "No passage text available.";
    sourceModalBody.appendChild(passage);

    if (source.document_id) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.classList.add("primary-button");
        btn.textContent = `View Rendered Page ${source.page_number}`;
        btn.addEventListener("click", () => {
            sourceModal.hidden = true;
            openPagePreview(source.document_id, source.page_number, source.filename);
        });
        sourceModalBody.appendChild(btn);
    }

    sourceModal.hidden = false;
}

function openPagePreview(documentId, pageNumber, filename) {
    if (!documentId) return;
    modalTitle.textContent = `${filename || "PDF"} — Page ${pageNumber}`;
    pagePreviewImg.src = `/documents/${encodeURIComponent(documentId)}/page/${pageNumber}`;
    pagePreviewModal.hidden = false;
}

function attachAnswerControls(wrapper, rawText, groundedness, originalQuestion = "") {
    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    let actionsBar = targetCol.querySelector(".message-actions-bar");
    if (!actionsBar) {
        actionsBar = document.createElement("div");
        actionsBar.classList.add("message-actions-bar");
        targetCol.appendChild(actionsBar);
    }

    let iconsGroup = actionsBar.querySelector(".action-icons-group");
    if (!iconsGroup) {
        iconsGroup = document.createElement("div");
        iconsGroup.classList.add("action-icons-group");
        actionsBar.appendChild(iconsGroup);
    }

    if (!iconsGroup.querySelector(".copy-btn")) {
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.classList.add("msg-action-btn", "copy-btn");
        copyBtn.title = "Copy answer";
        copyBtn.setAttribute("aria-label", "Copy answer");
        copyBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg><span>Copy</span>`;
        copyBtn.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(rawText);
                copyBtn.querySelector("span").textContent = "Copied";
                setTimeout(() => { copyBtn.querySelector("span").textContent = "Copy"; }, 1500);
            } catch {
                showToast("Copy failed", { type: "error" });
            }
        });
        iconsGroup.appendChild(copyBtn);
    }

    if ("speechSynthesis" in window && !iconsGroup.querySelector(".listen-btn")) {
        const listenBtn = document.createElement("button");
        listenBtn.type = "button";
        listenBtn.classList.add("msg-action-btn", "listen-btn");
        listenBtn.title = "Read answer aloud";
        listenBtn.setAttribute("aria-label", "Read answer aloud");
        listenBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg><span>Listen</span>`;
        listenBtn.addEventListener("click", () => {
            if (window.speechSynthesis.speaking) {
                window.speechSynthesis.cancel();
                listenBtn.querySelector("span").textContent = "Listen";
                return;
            }
            const clean = rawText.replace(/\[\d+(?:,\s*Page\s*\d+)?\]/gi, "").replace(/[*`#|]/g, "");
            const utter = new SpeechSynthesisUtterance(clean);
            utter.onend = () => { listenBtn.querySelector("span").textContent = "Listen"; };
            listenBtn.querySelector("span").textContent = "Stop";
            window.speechSynthesis.speak(utter);
        });
        iconsGroup.appendChild(listenBtn);
    }

    if (originalQuestion && !iconsGroup.querySelector(".regen-btn")) {
        const regenBtn = document.createElement("button");
        regenBtn.type = "button";
        regenBtn.classList.add("msg-action-btn", "regen-btn");
        regenBtn.title = "Regenerate answer";
        regenBtn.setAttribute("aria-label", "Regenerate answer");
        regenBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg><span>Regenerate</span>`;
        regenBtn.addEventListener("click", () => {
            if (!isStreaming) submitQuestion(originalQuestion);
        });
        iconsGroup.appendChild(regenBtn);
    }

    if (groundedness && groundedness.level && !actionsBar.querySelector(".confidence-meter")) {
        const lvl = groundedness.level.toLowerCase();
        const meter = document.createElement("span");
        meter.classList.add("confidence-meter", `level-${lvl}`);
        meter.title = "Confidence meter based on vector retrieval similarity and inline citation coverage.";
        meter.innerHTML = `<span class="meter-bars" aria-hidden="true"><span class="meter-bar"></span><span class="meter-bar"></span><span class="meter-bar"></span></span><span>${groundedness.level} confidence</span>`;
        actionsBar.appendChild(meter);

        if (lvl === "low" && !targetCol.querySelector(".low-grounding-hint")) {
            const hint = document.createElement("p");
            hint.classList.add("low-grounding-hint");
            hint.textContent = "Few matching passages found — consider rephrasing or selecting another document.";
            targetCol.appendChild(hint);
        }
    }
}

function addSources(wrapper, sources) {
    if (!sources || sources.length === 0) return;

    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    const existing = targetCol.querySelector(".sources-container");
    if (existing) existing.remove();

    const sourcesContainer = document.createElement("div");
    sourcesContainer.classList.add("sources-container");

    const sourcesTitle = document.createElement("div");
    sourcesTitle.classList.add("sources-title");
    sourcesTitle.textContent = "Sources";
    sourcesContainer.appendChild(sourcesTitle);

    const sourcesList = document.createElement("div");
    sourcesList.classList.add("sources-list");

    const showMultiFile = selectedDocumentIds.size > 1;

    sources.forEach((source, i) => {
        const idx = source.index || i + 1;
        const normalized = { ...source, index: idx };

        const card = document.createElement("button");
        card.type = "button";
        card.classList.add("source-card");
        card.dataset.citeIndex = String(idx);

        const head = document.createElement("div");
        head.classList.add("source-card-head");
        const prefix = showMultiFile && source.filename ? `${source.filename} · ` : "";
        head.innerHTML = `<span>[${idx}] ${escapeHtml(prefix)}Page ${source.page_number}</span><span>↗</span>`;

        const snippet = document.createElement("div");
        snippet.classList.add("source-card-snippet");
        snippet.textContent = source.snippet || "";

        card.appendChild(head);
        card.appendChild(snippet);
        card.addEventListener("click", () => openSourceModal(normalized));
        sourcesList.appendChild(card);
    });

    sourcesContainer.appendChild(sourcesList);
    targetCol.appendChild(sourcesContainer);
    targetCol._sources = sources;
}

function renderMessageErrorWithRetry(loadingMessage, errText, question) {
    loadingMessage.classList.remove("loading-message");
    loadingMessage.innerHTML = "";
    const box = document.createElement("div");
    box.classList.add("error-state-box");
    const msg = document.createElement("span");
    msg.textContent = errText;
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.classList.add("secondary-button");
    retryBtn.textContent = "Retry";
    retryBtn.addEventListener("click", () => {
        loadingMessage.closest(".message-wrapper")?.remove();
        submitQuestion(question);
    });
    box.appendChild(msg);
    box.appendChild(retryBtn);
    loadingMessage.appendChild(box);
}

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

    isStreaming = true;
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

    try {
        const response = await fetch("/ask/stream", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                question,
                document_ids: [...selectedDocumentIds],
                history: chatHistory,
                conversation_id: activeConversationId,
                persona: personaSelect.value,
                compare_mode: compareModeCheckbox.checked,
            }),
        });

        if (!response.ok) {
            let errText = `Request failed (${response.status}).`;
            try {
                const errJson = await response.json();
                if (errJson.error) errText = errJson.error;
            } catch {
                // fallback
            }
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
                } else if (payload.type === "token") {
                    if (!accumulatedAnswer) {
                        loadingMessage.classList.remove("loading-message");
                    }
                    accumulatedAnswer += payload.text;
                    loadingMessage.innerHTML = renderMarkdownSafe(accumulatedAnswer, pendingSources);
                    scrollToBottomIfFollowing();
                } else if (payload.type === "done") {
                    groundedness = payload.groundedness || null;
                    if (payload.conversation_id) {
                        activeConversationId = payload.conversation_id;
                    }
                } else if (payload.type === "error") {
                    renderMessageErrorWithRetry(loadingMessage, payload.error || "Generation failed.", question);
                    return;
                }
            }
        }

        if (accumulatedAnswer) {
            attachAnswerControls(wrapper, accumulatedAnswer, groundedness, question);
            chatHistory.push({ role: "user", content: question });
            chatHistory.push({ role: "assistant", content: accumulatedAnswer });
            conversationLog.push({
                question,
                answer: accumulatedAnswer,
                sources: pendingSources,
            });
            exportChatButton.disabled = false;
            loadConversations();
        }

        if (pendingSources.length > 0) {
            addSources(wrapper, pendingSources);
        }

        scrollToBottomIfFollowing();
    } catch {
        renderMessageErrorWithRetry(loadingMessage, "Network error while asking the question.", question);
    } finally {
        isStreaming = false;
        updateSendButtonState();
    }
}

// -------------------------
// Insights & Quiz
// -------------------------

insightsButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;

    insightsBanner.hidden = false;
    insightsContent.innerHTML = '<div class="skeleton-row"></div>';

    try {
        const resp = await fetch(`/documents/${encodeURIComponent(docId)}/insights`, {
            method: "POST",
        });
        const data = await resp.json();
        if (!resp.ok) {
            insightsContent.textContent = data.error || "Unable to generate brief.";
            return;
        }

        let html = "<ul>";
        (data.summary || []).forEach((item) => { html += `<li>${escapeHtml(item)}</li>`; });
        html += "</ul>";

        if (data.suggested_questions && data.suggested_questions.length) {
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

insightsContent.addEventListener("click", (event) => {
    const chip = event.target.closest(".prompt-chip");
    if (!chip) return;
    const prompt = chip.getAttribute("data-prompt");
    if (prompt) submitQuestion(prompt);
});

closeInsightsBtn.addEventListener("click", () => { insightsBanner.hidden = true; });

quizButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;

    quizModal.hidden = false;
    quizBody.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';

    try {
        const resp = await fetch(`/documents/${encodeURIComponent(docId)}/quiz`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ num_questions: 4 }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            quizBody.textContent = data.error || "Unable to generate quiz.";
            return;
        }

        const questions = data.questions || [];
        if (!questions.length) {
            quizBody.textContent = "No quiz questions could be generated.";
            return;
        }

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
                    if (optIdx === q.correct_index) {
                        btn.classList.add("correct");
                    } else {
                        btn.classList.add("wrong");
                        const correctBtn = opts.querySelectorAll("button")[q.correct_index];
                        if (correctBtn) correctBtn.classList.add("correct");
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

// -------------------------
// Table Export, Citation Clicks, Chat Export & Voice
// -------------------------

chatMessages.addEventListener("click", async (event) => {
    const chip = event.target.closest(".prompt-chip");
    if (chip) {
        const prompt = chip.getAttribute("data-prompt");
        if (prompt) submitQuestion(prompt);
        return;
    }

    const citeBtn = event.target.closest(".inline-cite");
    if (citeBtn) {
        const citeIdx = citeBtn.getAttribute("data-cite");
        const contentCol = citeBtn.closest(".ai-content-col");
        const sources = contentCol?._sources || [];
        const found = sources.find((s, i) => String(s.index || i + 1) === String(citeIdx));
        if (found) {
            openSourceModal({ ...found, index: citeIdx });
        }
        return;
    }

    const exportBtn = event.target.closest(".table-export-btn");
    if (exportBtn) {
        const table = exportBtn.closest(".table-wrap")?.querySelector("table");
        if (!table) return;
        const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent.trim());
        const rows = [...table.querySelectorAll("tbody tr")].map((tr) =>
            [...tr.querySelectorAll("td")].map((td) => td.textContent.trim())
        );

        if (exportBtn.dataset.export === "csv") {
            const csvLines = [headers, ...rows].map((r) =>
                r.map((cell) => `"${cell.replace(/"/g, '""')}"`).join(",")
            );
            const blob = new Blob([csvLines.join("\n")], { type: "text/csv;charset=utf-8" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = "extracted-table.csv";
            a.click();
            URL.revokeObjectURL(url);
        } else {
            const jsonRows = rows.map((r) =>
                Object.fromEntries(headers.map((h, i) => [h, r[i] ?? ""]))
            );
            await navigator.clipboard.writeText(JSON.stringify(jsonRows, null, 2));
            exportBtn.textContent = "Copied!";
            setTimeout(() => { exportBtn.textContent = "Copy JSON"; }, 1500);
        }
    }
});

exportChatButton.addEventListener("click", () => {
    if (!conversationLog.length) return;
    const mdParts = ["# Talk to PDF Conversation\n"];
    conversationLog.forEach((turn, idx) => {
        mdParts.push(`## Q${idx + 1}: ${turn.question}\n`);
        mdParts.push(`${turn.answer}\n`);
        if (turn.sources.length) {
            const refs = turn.sources.map((s) => `${s.filename || "PDF"} (Page ${s.page_number})`).join(", ");
            mdParts.push(`*Sources: ${refs}*\n`);
        }
    });
    const blob = new Blob([mdParts.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "talk-to-pdf-chat.md";
    a.click();
    URL.revokeObjectURL(url);
});

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SpeechRecognition) {
    voiceInputButton.title = "Voice input not supported in this browser";
} else {
    const recognition = new SpeechRecognition();
    recognition.lang = "en-US";
    recognition.interimResults = false;

    voiceInputButton.addEventListener("click", () => {
        voiceInputButton.classList.add("recording");
        recognition.start();
    });

    recognition.onresult = (event) => {
        const transcript = event.results?.[0]?.[0]?.transcript || "";
        if (transcript) {
            questionInput.value = transcript;
            autoResizeTextarea();
            updateSendButtonState();
            questionInput.focus();
        }
    };

    recognition.onend = () => {
        voiceInputButton.classList.remove("recording");
    };
}

questionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await submitQuestion(questionInput.value.trim());
});

clearChatButton.addEventListener("click", () => {
    if (!chatHistory.length && !conversationLog.length) {
        startNewChat();
        return;
    }
    openConfirm("Clear the current conversation view? (Saved chats remain in Recent chats unless deleted.)", () => {
        startNewChat();
        showToast("Conversation cleared");
    });
});

// Initialize
loadDocuments();
loadConversations();
updateSendButtonState();
