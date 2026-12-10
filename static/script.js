// -------------------------
// State
// -------------------------

const MAX_PDF_BYTES = 10 * 1024 * 1024;
let documents = [];
let selectedDocumentIds = new Set();
let chatHistory = [];
let conversationLog = [];
let activeConversationId = null;
let conversations = [];

// -------------------------
// Elements
// -------------------------

const uploadForm = document.getElementById("upload-form");
const fileInput = document.getElementById("pdf-file");
const dropzone = document.getElementById("dropzone");
const selectedFileInfo = document.getElementById("selected-file-info");
const selectedFileName = document.getElementById("selected-file-name");
const selectedFileSize = document.getElementById("selected-file-size");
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

const chatSubtitle = document.getElementById("chat-subtitle");
const chatMessages = document.getElementById("chat-messages");
const clearChatButton = document.getElementById("clear-chat");
const exportChatButton = document.getElementById("export-chat");
const personaSelect = document.getElementById("persona-select");
const compareToggleWrap = document.getElementById("compare-toggle-wrap");
const compareModeCheckbox = document.getElementById("compare-mode-checkbox");

const questionForm = document.getElementById("question-form");
const questionInput = document.getElementById("question");
const askButton = document.getElementById("ask-button");
const voiceInputButton = document.getElementById("voice-input-button");

const pagePreviewModal = document.getElementById("page-preview-modal");
const pagePreviewImg = document.getElementById("page-preview-img");
const modalTitle = document.getElementById("modal-title");
const closePreviewModal = document.getElementById("close-preview-modal");

const quizModal = document.getElementById("quiz-modal");
const quizBody = document.getElementById("quiz-body");
const closeQuizModal = document.getElementById("close-quiz-modal");
const themeToggle = document.getElementById("theme-toggle");
const sidebar = document.getElementById("sidebar");
const sidebarToggle = document.getElementById("sidebar-toggle");
const closeSidebarBtn = document.getElementById("close-sidebar-btn");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const conversationList = document.getElementById("conversation-list");
const newChatBtn = document.getElementById("new-chat-btn");

// -------------------------
// Sidebar Toggle (Desktop & Mobile)
// -------------------------

function setSidebarCollapsed(collapsed) {
    if (!sidebar) return;
    sidebar.classList.toggle("collapsed", collapsed);
    localStorage.setItem("talktopdf-sidebar-collapsed", collapsed ? "1" : "0");
    if (sidebarBackdrop) {
        const isMobile = window.innerWidth <= 860;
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

document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        setSidebarCollapsed(!sidebar.classList.contains("collapsed"));
    }
});

// -------------------------
// Theme Management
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

if (themeToggle) {
    themeToggle.addEventListener("click", () => {
        const current = document.documentElement.getAttribute("data-theme");
        applyTheme(current === "dark" ? "light" : "dark");
    });
}

// Close modals on backdrop click or Escape
[pagePreviewModal, quizModal].forEach((modal) => {
    modal?.addEventListener("click", (event) => {
        if (event.target === modal) {
            modal.hidden = true;
            if (modal === pagePreviewModal) pagePreviewImg.src = "";
        }
    });
});

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        if (!pagePreviewModal.hidden) {
            pagePreviewModal.hidden = true;
            pagePreviewImg.src = "";
        }
        if (!quizModal.hidden) {
            quizModal.hidden = true;
        }
    }
});

// -------------------------
// Helpers
// -------------------------

function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function setUploadStatus(message, statusType) {
    uploadStatus.textContent = message;
    uploadStatus.classList.remove("status-processing", "status-success", "status-error");
    if (statusType) {
        uploadStatus.classList.add(statusType);
    }
}

function updateChatAvailability() {
    const count = selectedDocumentIds.size;
    const enabled = count > 0;

    questionInput.disabled = !enabled;
    askButton.disabled = !enabled;
    voiceInputButton.disabled = !enabled;
    libraryActions.hidden = !enabled;
    compareToggleWrap.hidden = count < 2;
    if (count < 2) {
        compareModeCheckbox.checked = false;
    }

    selectedCountBadge.textContent = `${count} selected`;

    if (!enabled) {
        questionInput.placeholder = "Select a PDF first to ask a question...";
        chatSubtitle.textContent = "Upload or select a PDF to begin";
    } else if (count === 1) {
        const docId = [...selectedDocumentIds][0];
        const doc = documents.find((d) => d.document_id === docId);
        const name = doc ? doc.filename : "Active PDF";
        questionInput.placeholder = "Ask something about your PDF...";
        chatSubtitle.textContent = `Chatting with: ${name}`;
    } else {
        questionInput.placeholder = `Ask across ${count} selected PDFs...`;
        chatSubtitle.textContent = `Chatting across ${count} PDFs`;
    }

    const starterPrompts = document.getElementById("starter-prompts");
    if (starterPrompts) {
        starterPrompts.hidden = !enabled;
    }
}

function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
}

function renderMarkdownSafe(rawText) {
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
            .replace(/\[(\d+)\]/g, '<button type="button" class="inline-cite" data-cite="$1">[$1]</button>');

    while (i < lines.length) {
        const line = lines[i];

        // Fenced code blocks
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

        // Markdown table detection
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
            headers.forEach((h) => {
                tableHtml += `<th>${formatInline(h)}</th>`;
            });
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

        // Headings
        const headingMatch = line.match(/^(#{1,3})\s+(.+)$/);
        if (headingMatch) {
            closeList();
            const level = headingMatch[1].length;
            htmlParts.push(`<h${level}>${formatInline(headingMatch[2])}</h${level}>`);
            i++;
            continue;
        }

        // Blockquote
        const quoteMatch = line.match(/^&gt;\s*(.+)$/);
        if (quoteMatch) {
            closeList();
            htmlParts.push(`<blockquote>${formatInline(quoteMatch[1])}</blockquote>`);
            i++;
            continue;
        }

        // Bullet list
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

        // Numbered list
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
    const enabled = selectedDocumentIds.size > 0;
    chatMessages.innerHTML = `
        <div id="empty-chat" class="empty-chat">
            <div class="empty-icon" aria-hidden="true">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
                </svg>
            </div>
            <p class="empty-chat-title">Start a grounded conversation</p>
            <p class="empty-chat-desc">
                ${enabled
                    ? "Ask a question below or pick a starter prompt."
                    : "Upload or select one or more PDFs on the left to ask questions with inline citations and visual page previews."}
            </p>
            <div id="starter-prompts" class="starter-prompts" ${enabled ? "" : "hidden"}>
                <button type="button" class="prompt-chip" data-prompt="Summarize the selected document(s).">
                    Summarize document(s)
                </button>
                <button type="button" class="prompt-chip" data-prompt="What are the key takeaways?">
                    What are the key takeaways?
                </button>
                <button type="button" class="prompt-chip" data-prompt="Extract any key metrics or items as a table.">
                    Extract key data as table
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
        conversationList.innerHTML = '<p class="library-empty">No saved chats yet.</p>';
        return;
    }

    conversationList.innerHTML = "";
    conversations.forEach((conv) => {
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
        delBtn.title = "Delete conversation";
        delBtn.addEventListener("click", async (event) => {
            event.stopPropagation();
            await deleteConversationById(conv.id);
        });

        item.addEventListener("click", () => loadConversationById(conv.id));
        item.appendChild(titleEl);
        item.appendChild(delBtn);
        conversationList.appendChild(item);
    });
}

async function loadConversations() {
    try {
        const resp = await fetch("/conversations");
        if (!resp.ok) return;
        const data = await resp.json();
        conversations = data.conversations || [];
        renderConversationList();
    } catch (err) {
        console.error("Failed to load conversations:", err);
    }
}

async function loadConversationById(convId) {
    try {
        const resp = await fetch(`/conversations/${encodeURIComponent(convId)}`);
        if (!resp.ok) return;
        const data = await resp.json();
        const msgs = data.messages || [];

        activeConversationId = convId;
        chatHistory = [];
        conversationLog = [];
        chatMessages.innerHTML = "";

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
                    aiMsg.innerHTML = renderMarkdownSafe(m.content || "");
                    const wrapper = aiMsg.closest(".message-wrapper");
                    attachAnswerControls(wrapper, m.content || "", m.groundedness || null);
                    if (m.sources && m.sources.length) {
                        addSources(wrapper, m.sources);
                    }
                    chatHistory.push({ role: "assistant", content: m.content });
                    conversationLog.push({
                        question: pendingQ,
                        answer: m.content,
                        sources: m.sources || [],
                    });
                }
            });
            exportChatButton.disabled = conversationLog.length === 0;
        }

        renderConversationList();
        chatMessages.scrollTop = chatMessages.scrollHeight;
    } catch (err) {
        console.error("Failed to load conversation:", err);
    }
}

async function deleteConversationById(convId) {
    try {
        const resp = await fetch(`/conversations/${encodeURIComponent(convId)}`, {
            method: "DELETE",
        });
        if (!resp.ok) return;
        if (activeConversationId === convId) {
            startNewChat();
        }
        await loadConversations();
    } catch (err) {
        console.error("Failed to delete conversation:", err);
    }
}

function startNewChat() {
    questionInput.value = "";
    activeConversationId = null;
    chatHistory = [];
    conversationLog = [];
    exportChatButton.disabled = true;
    renderEmptyChat();
    renderConversationList();
}

newChatBtn?.addEventListener("click", startNewChat);

// -------------------------
// Document Library
// -------------------------

function renderDocumentList() {
    if (!documents.length) {
        documentList.innerHTML = '<p class="library-empty">No PDFs uploaded yet.</p>';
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

        const info = document.createElement("div");
        info.classList.add("doc-info");

        const nameEl = document.createElement("div");
        nameEl.classList.add("doc-name");
        nameEl.textContent = doc.filename;
        nameEl.title = doc.filename;

        const metaEl = document.createElement("div");
        metaEl.classList.add("doc-meta");
        metaEl.textContent = `${doc.page_count} page${doc.page_count === 1 ? "" : "s"} · ${doc.chunk_count} chunks`;

        info.appendChild(nameEl);
        info.appendChild(metaEl);

        const toggleSelection = () => {
            if (selectedDocumentIds.has(doc.document_id)) {
                selectedDocumentIds.delete(doc.document_id);
            } else {
                selectedDocumentIds.add(doc.document_id);
            }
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
        deleteBtn.addEventListener("click", async (event) => {
            event.stopPropagation();
            await deleteDocumentById(doc.document_id);
        });

        item.appendChild(checkbox);
        item.appendChild(info);
        item.appendChild(deleteBtn);
        documentList.appendChild(item);
    });

    updateChatAvailability();
}

async function loadDocuments(selectId = null) {
    try {
        const response = await fetch("/documents");
        if (!response.ok) return;
        const data = await response.json();
        documents = data.documents || [];

        const validIds = new Set(documents.map((d) => d.document_id));
        selectedDocumentIds = new Set([...selectedDocumentIds].filter((id) => validIds.has(id)));

        if (selectId && validIds.has(selectId)) {
            selectedDocumentIds.add(selectId);
        }

        renderDocumentList();
    } catch (error) {
        console.error("Failed to load documents:", error);
    }
}

async function deleteDocumentById(documentId) {
    try {
        const response = await fetch(`/documents/${encodeURIComponent(documentId)}`, {
            method: "DELETE",
        });
        if (!response.ok) return;

        selectedDocumentIds.delete(documentId);
        await loadDocuments();
        if (selectedDocumentIds.size === 0) {
            chatHistory = [];
            conversationLog = [];
            exportChatButton.disabled = true;
            insightsBanner.hidden = true;
            renderEmptyChat();
        }
    } catch (error) {
        console.error("Failed to delete document:", error);
    }
}

// -------------------------
// Drag & Drop + File Input
// -------------------------

function handleSelectedFile(file) {
    if (!file) {
        selectedFileInfo.hidden = true;
        uploadButton.disabled = true;
        return;
    }

    if (!file.name.toLowerCase().endsWith(".pdf")) {
        setUploadStatus("Only PDF files are allowed.", "status-error");
        selectedFileInfo.hidden = true;
        uploadButton.disabled = true;
        fileInput.value = "";
        return;
    }

    if (file.size > MAX_PDF_BYTES) {
        setUploadStatus("PDF exceeds the 10 MB size limit.", "status-error");
        selectedFileInfo.hidden = true;
        uploadButton.disabled = true;
        fileInput.value = "";
        return;
    }

    setUploadStatus("", null);
    selectedFileName.textContent = file.name;
    selectedFileSize.textContent = formatBytes(file.size);
    selectedFileInfo.hidden = false;
    uploadButton.disabled = false;
}

fileInput.addEventListener("change", () => {
    handleSelectedFile(fileInput.files[0]);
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

// -------------------------
// PDF Upload
// -------------------------

uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const file = fileInput.files[0];
    if (!file) {
        setUploadStatus("Please select a PDF first.", "status-error");
        return;
    }

    setUploadStatus("Uploading and processing PDF...", "status-processing");

    const formData = new FormData();
    formData.append("file", file);

    try {
        uploadButton.disabled = true;
        uploadButton.textContent = "Processing...";

        const response = await fetch("/upload", {
            method: "POST",
            body: formData,
        });

        let result = {};
        try {
            result = await response.json();
        } catch {
            // Non-JSON response fallback
        }

        if (!response.ok) {
            setUploadStatus(result.error || `Upload failed (${response.status}).`, "status-error");
            return;
        }

        fileInput.value = "";
        selectedFileInfo.hidden = true;
        setUploadStatus("PDF ready! You can ask questions now.", "status-success");

        await loadDocuments(result.document_id);
        if (chatHistory.length === 0) {
            renderEmptyChat();
        }
        questionInput.focus();
    } catch (error) {
        setUploadStatus("Network error while uploading the PDF.", "status-error");
        console.error(error);
    } finally {
        uploadButton.disabled = !fileInput.files[0];
        uploadButton.textContent = "Upload & Process PDF";
    }
});

// -------------------------
// Chat, Streaming, Citations & Voice
// -------------------------

function addMessage(text, className) {
    const currentEmptyChat = document.getElementById("empty-chat");
    if (currentEmptyChat) {
        currentEmptyChat.remove();
    }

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
        avatar.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2L15.09 8.26L22 9.27L17 14.14L18.18 21.02L12 17.77L5.82 21.02L7 14.14L2 9.27L8.91 8.26L12 2Z"/></svg>`;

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
    chatMessages.scrollTop = chatMessages.scrollHeight;

    return message;
}

function attachAnswerControls(wrapper, rawText, groundedness) {
    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    let actionsBar = targetCol.querySelector(".message-actions-bar");
    if (!actionsBar) {
        actionsBar = document.createElement("div");
        actionsBar.classList.add("message-actions-bar");
        targetCol.appendChild(actionsBar);
    }

    if (!actionsBar.querySelector(".copy-button")) {
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.classList.add("copy-button");
        copyBtn.textContent = "Copy";
        copyBtn.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(rawText);
                copyBtn.textContent = "Copied!";
                setTimeout(() => { copyBtn.textContent = "Copy"; }, 1500);
            } catch {
                copyBtn.textContent = "Failed";
            }
        });
        actionsBar.appendChild(copyBtn);
    }

    if ("speechSynthesis" in window && !actionsBar.querySelector(".listen-button")) {
        const listenBtn = document.createElement("button");
        listenBtn.type = "button";
        listenBtn.classList.add("copy-button", "listen-button");
        listenBtn.textContent = "Listen";
        listenBtn.addEventListener("click", () => {
            if (window.speechSynthesis.speaking) {
                window.speechSynthesis.cancel();
                listenBtn.textContent = "Listen";
                return;
            }
            const clean = rawText.replace(/\[\d+\]/g, "").replace(/[*`#|]/g, "");
            const utter = new SpeechSynthesisUtterance(clean);
            utter.onend = () => { listenBtn.textContent = "Listen"; };
            listenBtn.textContent = "Stop";
            window.speechSynthesis.speak(utter);
        });
        actionsBar.appendChild(listenBtn);
    }

    if (groundedness && groundedness.level && !actionsBar.querySelector(".groundedness-badge")) {
        const badge = document.createElement("span");
        const lvl = groundedness.level.toLowerCase();
        badge.classList.add("groundedness-badge", `grounded-${lvl}`);
        badge.textContent = `${groundedness.level} Grounding (${groundedness.score}%)`;
        actionsBar.appendChild(badge);
    }
}

function openPagePreview(documentId, pageNumber, filename) {
    if (!documentId) return;
    modalTitle.textContent = `${filename || "PDF"} — Page ${pageNumber}`;
    pagePreviewImg.src = `/documents/${encodeURIComponent(documentId)}/page/${pageNumber}`;
    pagePreviewModal.hidden = false;
}

closePreviewModal.addEventListener("click", () => {
    pagePreviewModal.hidden = true;
    pagePreviewImg.src = "";
});

function addSources(wrapper, sources) {
    if (!sources || sources.length === 0) return;

    const existing = wrapper.querySelector(".sources-container");
    if (existing) existing.remove();

    const sourcesContainer = document.createElement("div");
    sourcesContainer.classList.add("sources-container");

    const sourcesTitle = document.createElement("div");
    sourcesTitle.classList.add("sources-title");
    sourcesTitle.textContent = "Sources (click to inspect)";
    sourcesContainer.appendChild(sourcesTitle);

    const sourcesList = document.createElement("div");
    sourcesList.classList.add("sources-list");

    const snippetBox = document.createElement("div");
    snippetBox.classList.add("source-snippet-box");
    snippetBox.hidden = true;

    const showMultiFile = selectedDocumentIds.size > 1;

    sources.forEach((source, i) => {
        const idx = source.index || i + 1;
        const sourceCard = document.createElement("button");
        sourceCard.type = "button";
        sourceCard.classList.add("source-card");
        sourceCard.dataset.citeIndex = String(idx);
        const prefix = showMultiFile && source.filename ? `${source.filename} · ` : "";
        sourceCard.textContent = `[${idx}] ${prefix}Page ${source.page_number}`;

        sourceCard.addEventListener("click", () => {
            const isActive = sourceCard.classList.contains("active");
            sourcesList.querySelectorAll(".source-card").forEach((c) => c.classList.remove("active"));

            if (isActive) {
                snippetBox.hidden = true;
                return;
            }

            sourceCard.classList.add("active");
            snippetBox.innerHTML = "";
            const textSpan = document.createElement("span");
            textSpan.textContent = source.snippet || "No preview text available.";
            snippetBox.appendChild(textSpan);

            if (source.document_id) {
                const previewBtn = document.createElement("button");
                previewBtn.type = "button";
                previewBtn.classList.add("preview-page-btn");
                previewBtn.textContent = `View Page ${source.page_number}`;
                previewBtn.addEventListener("click", () => {
                    openPagePreview(source.document_id, source.page_number, source.filename);
                });
                snippetBox.appendChild(previewBtn);
            }

            snippetBox.hidden = false;
            chatMessages.scrollTop = chatMessages.scrollHeight;
        });

        sourcesList.appendChild(sourceCard);
    });

    sourcesContainer.appendChild(sourcesList);
    sourcesContainer.appendChild(snippetBox);
    const targetCol = wrapper.querySelector(".ai-content-col") || wrapper;
    targetCol.appendChild(sourcesContainer);
}

function setMessageError(messageElement, text) {
    messageElement.textContent = text;
    messageElement.classList.remove("ai-message", "loading-message");
    messageElement.classList.add("error-message");
}

async function submitQuestion(question) {
    if (selectedDocumentIds.size === 0) {
        addMessage("Please upload or select a PDF first.", "ai-message");
        return;
    }

    if (!question) return;

    addMessage(question, "user-message");
    questionInput.value = "";

    const loadingMessage = addMessage("Thinking", "ai-message loading-message");
    const wrapper = loadingMessage.closest(".message-wrapper");
    const askLabel = askButton.querySelector("span");
    let accumulatedAnswer = "";
    let pendingSources = null;
    let groundedness = null;

    try {
        askButton.disabled = true;
        if (askLabel) askLabel.textContent = "Thinking...";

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
                // Non-JSON fallback
            }
            setMessageError(loadingMessage, errText);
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
                    pendingSources = payload.sources;
                } else if (payload.type === "token") {
                    if (!accumulatedAnswer) {
                        loadingMessage.classList.remove("loading-message");
                    }
                    accumulatedAnswer += payload.text;
                    loadingMessage.innerHTML = renderMarkdownSafe(accumulatedAnswer);
                    chatMessages.scrollTop = chatMessages.scrollHeight;
                } else if (payload.type === "done") {
                    groundedness = payload.groundedness || null;
                    if (payload.conversation_id) {
                        activeConversationId = payload.conversation_id;
                    }
                } else if (payload.type === "error") {
                    setMessageError(loadingMessage, payload.error || "Generation failed.");
                    return;
                }
            }
        }

        if (accumulatedAnswer) {
            attachAnswerControls(wrapper, accumulatedAnswer, groundedness);
            chatHistory.push({ role: "user", content: question });
            chatHistory.push({ role: "assistant", content: accumulatedAnswer });
            conversationLog.push({
                question,
                answer: accumulatedAnswer,
                sources: pendingSources || [],
            });
            exportChatButton.disabled = false;
            loadConversations();
        }

        if (pendingSources && pendingSources.length > 0) {
            addSources(wrapper, pendingSources);
        }

        chatMessages.scrollTop = chatMessages.scrollHeight;
    } catch (error) {
        setMessageError(loadingMessage, "Something went wrong while asking the question.");
        console.error(error);
    } finally {
        askButton.disabled = selectedDocumentIds.size === 0;
        if (askLabel) askLabel.textContent = "Ask";
    }
}

// -------------------------
// Insights & Quiz
// -------------------------

insightsButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;

    insightsBanner.hidden = false;
    insightsContent.textContent = "Generating Executive Brief...";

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
        (data.summary || []).forEach((item) => {
            html += `<li>${escapeHtml(item)}</li>`;
        });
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

closeInsightsBtn.addEventListener("click", () => {
    insightsBanner.hidden = true;
});

quizButton.addEventListener("click", async () => {
    const docId = [...selectedDocumentIds][0];
    if (!docId) return;

    quizModal.hidden = false;
    quizBody.innerHTML = "<p>Generating grounded quiz questions...</p>";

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

closeQuizModal.addEventListener("click", () => {
    quizModal.hidden = true;
});

// -------------------------
// Table CSV/JSON Export, Inline Cite Click, Markdown Chat Export & Voice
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
        const wrapper = citeBtn.closest(".message-wrapper");
        const sourceCard = wrapper?.querySelector(`.source-card[data-cite-index="${citeIdx}"]`);
        if (sourceCard) sourceCard.click();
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
    const mdParts = ["# TalktoPdfGPT Conversation\n"];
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
    a.download = "talktopdfgpt-chat.md";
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

clearChatButton.addEventListener("click", startNewChat);

// Initialize library & saved conversations on page load
loadDocuments();
loadConversations();
