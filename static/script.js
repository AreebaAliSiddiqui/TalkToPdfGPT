// -------------------------
// State
// -------------------------

const MAX_PDF_BYTES = 10 * 1024 * 1024;
let documents = [];
let selectedDocumentIds = new Set();
let chatHistory = [];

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

const chatSubtitle = document.getElementById("chat-subtitle");
const chatMessages = document.getElementById("chat-messages");
const clearChatButton = document.getElementById("clear-chat");
const questionForm = document.getElementById("question-form");
const questionInput = document.getElementById("question");
const askButton = document.getElementById("ask-button");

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
    let inList = false;

    const formatInline = (line) =>
        line
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/`([^`]+)`/g, "<code>$1</code>");

    for (const line of lines) {
        const bulletMatch = line.match(/^\s*[-*]\s+(.+)$/);
        if (bulletMatch) {
            if (!inList) {
                htmlParts.push("<ul>");
                inList = true;
            }
            htmlParts.push(`<li>${formatInline(bulletMatch[1])}</li>`);
        } else {
            if (inList) {
                htmlParts.push("</ul>");
                inList = false;
            }
            if (line.trim() === "") {
                continue;
            }
            htmlParts.push(`<p>${formatInline(line)}</p>`);
        }
    }

    if (inList) {
        htmlParts.push("</ul>");
    }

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
                    : "Upload or select one or more PDFs on the left to ask questions with page-level citations."}
            </p>
            <div id="starter-prompts" class="starter-prompts" ${enabled ? "" : "hidden"}>
                <button type="button" class="prompt-chip" data-prompt="Summarize the selected document(s).">
                    Summarize document(s)
                </button>
                <button type="button" class="prompt-chip" data-prompt="What are the key takeaways?">
                    What are the key takeaways?
                </button>
                <button type="button" class="prompt-chip" data-prompt="List the main topics covered.">
                    List the main topics covered
                </button>
            </div>
        </div>
    `;
}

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

        // Drop any selected IDs that no longer exist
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
// Chat, Streaming & Sources
// -------------------------

function addMessage(text, className) {
    const currentEmptyChat = document.getElementById("empty-chat");
    if (currentEmptyChat) {
        currentEmptyChat.remove();
    }

    const wrapper = document.createElement("div");
    wrapper.classList.add("message-wrapper");

    const metaRow = document.createElement("div");
    metaRow.classList.add("message-meta-row");

    const label = document.createElement("div");
    label.classList.add("message-label");

    const message = document.createElement("div");
    message.classList.add("message", ...className.split(" "));

    if (className === "user-message") {
        wrapper.classList.add("user");
        label.textContent = "You";
        message.textContent = text;
    } else {
        wrapper.classList.add("ai");
        label.textContent = "TalktoPdfGPT";
        message.textContent = text;
    }

    metaRow.appendChild(label);
    wrapper.appendChild(metaRow);
    wrapper.appendChild(message);
    chatMessages.appendChild(wrapper);
    chatMessages.scrollTop = chatMessages.scrollHeight;

    return message;
}

function attachCopyButton(wrapper, rawText) {
    const metaRow = wrapper.querySelector(".message-meta-row");
    if (!metaRow || metaRow.querySelector(".copy-button")) return;

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.classList.add("copy-button");
    copyBtn.textContent = "Copy";

    copyBtn.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(rawText);
            copyBtn.textContent = "Copied!";
            setTimeout(() => {
                copyBtn.textContent = "Copy";
            }, 1500);
        } catch {
            copyBtn.textContent = "Failed";
        }
    });

    metaRow.appendChild(copyBtn);
}

function addSources(wrapper, sources) {
    if (!sources || sources.length === 0) return;

    const existing = wrapper.querySelector(".sources-container");
    if (existing) existing.remove();

    const sourcesContainer = document.createElement("div");
    sourcesContainer.classList.add("sources-container");

    const sourcesTitle = document.createElement("div");
    sourcesTitle.classList.add("sources-title");
    sourcesTitle.textContent = "Sources (click to preview)";
    sourcesContainer.appendChild(sourcesTitle);

    const sourcesList = document.createElement("div");
    sourcesList.classList.add("sources-list");

    const snippetBox = document.createElement("div");
    snippetBox.classList.add("source-snippet-box");
    snippetBox.hidden = true;

    const showMultiFile = selectedDocumentIds.size > 1;
    const seen = new Set();

    sources.forEach((source) => {
        const key = `${source.filename || ""}_${source.page_number}_${source.chunk_number}`;
        if (seen.has(key)) return;
        seen.add(key);

        const sourceCard = document.createElement("button");
        sourceCard.type = "button";
        sourceCard.classList.add("source-card");
        const prefix = showMultiFile && source.filename ? `${source.filename} · ` : "";
        sourceCard.textContent = `${prefix}Page ${source.page_number}`;

        sourceCard.addEventListener("click", () => {
            const isActive = sourceCard.classList.contains("active");
            sourcesList.querySelectorAll(".source-card").forEach((c) => c.classList.remove("active"));

            if (isActive || !source.snippet) {
                snippetBox.hidden = true;
                return;
            }

            sourceCard.classList.add("active");
            snippetBox.textContent = source.snippet;
            snippetBox.hidden = false;
            chatMessages.scrollTop = chatMessages.scrollHeight;
        });

        sourcesList.appendChild(sourceCard);
    });

    sourcesContainer.appendChild(sourcesList);
    sourcesContainer.appendChild(snippetBox);
    wrapper.appendChild(sourcesContainer);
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
    const wrapper = loadingMessage.parentElement;
    let accumulatedAnswer = "";
    let pendingSources = null;

    const askLabel = askButton.querySelector("span");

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
                } else if (payload.type === "error") {
                    setMessageError(loadingMessage, payload.error || "Generation failed.");
                    return;
                }
            }
        }

        if (accumulatedAnswer) {
            attachCopyButton(wrapper, accumulatedAnswer);
            chatHistory.push({ role: "user", content: question });
            chatHistory.push({ role: "assistant", content: accumulatedAnswer });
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

questionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await submitQuestion(questionInput.value.trim());
});

chatMessages.addEventListener("click", (event) => {
    const chip = event.target.closest(".prompt-chip");
    if (!chip) return;
    const prompt = chip.getAttribute("data-prompt");
    if (prompt) {
        submitQuestion(prompt);
    }
});

clearChatButton.addEventListener("click", () => {
    questionInput.value = "";
    chatHistory = [];
    renderEmptyChat();
});

// Initialize library on page load
loadDocuments();
