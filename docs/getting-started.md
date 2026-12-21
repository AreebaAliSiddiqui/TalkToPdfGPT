# Getting started

This guide takes you from a fresh clone to asking your first question. Optional features (accounts, Redis, cloud sync) are covered in [Configuration](configuration.md).

## Prerequisites

- A recent Python 3 installation
- A [Google Gemini API key](https://aistudio.google.com/apikey)
- Git

## Install

```bash
git clone https://github.com/AreebaAliSiddiqui/TalkToPdfGPT.git
cd TalkToPdfGPT
python -m venv .venv
```

Activate the virtual environment:

```powershell
.venv\Scripts\Activate.ps1        # Windows PowerShell
```
```bash
source .venv/bin/activate         # macOS / Linux
```

Install dependencies:

```bash
pip install -r requirements.txt
```

## Configure

Create a `.env` file in the project root:

```env
GEMINI_API_KEY=your_gemini_api_key
```

`GEMINI_API_KEY` is the only required setting. Never commit `.env`.

## Run

```bash
python app.py
```

Open `http://127.0.0.1:5000`. The startup log should show the server listening. `GET /ready` reports the health of the app and its optional dependencies.

## Your first question

1. Drag a PDF (or a ZIP of PDFs) into the upload area. Scanned PDFs are read with OCR.
2. Watch the progress indicator. The document is selected automatically when ingestion finishes.
3. Pick an answer mode: **General**, **Research Analyst**, **Legal Reviewer**, **Study Tutor** or **Structured JSON**.
4. Ask a question. The answer includes page citations; click one to open that page.
5. Ask something the document does not cover. The app should say the information was not found.

## Next steps

- Give every user a private library: [Configuration > Accounts](configuration.md#accounts)
- Sync Google Drive, Dropbox or Notion: [Cloud sync](cloud-sync.md)
- Deploy it: [Deployment](deployment.md)
