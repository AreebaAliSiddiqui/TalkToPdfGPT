import os

import gradio as gr

from config import MAX_PDF_SIZE_BYTES
from generation.generator import (
    detect_query_language,
    generate_answer_stream,
    is_cross_lingual_query,
    rewrite_query_with_history,
)
from pipeline.ingest import ingest_pdf
from retrieval.retriever import retrieve
from security import is_valid_pdf_file
from vectorstore.chroma_store import get_document_chunks

MAX_PDF_SIZE = MAX_PDF_SIZE_BYTES


def process_pdf(file_path):
    if not file_path:
        return "Please upload a PDF first.", None, []

    if not file_path.lower().endswith(".pdf"):
        return "Only PDF files are supported.", None, []

    if os.path.getsize(file_path) > MAX_PDF_SIZE:
        return "PDF exceeds the 10 MB size limit.", None, []

    if not is_valid_pdf_file(file_path):
        return "Invalid PDF file content.", None, []

    try:
        document_id = ingest_pdf(
            file_path,
            filename=os.path.basename(file_path),
        )
        return (
            "PDF processed successfully! You can now ask questions.",
            document_id,
            [],
        )
    except ValueError as exc:
        return str(exc), None, []
    except RuntimeError as exc:
        return str(exc), None, []
    except Exception:
        return (
            "Something went wrong while processing the PDF. "
            "Check the Space logs for details.",
            None,
            [],
        )


def answer_question(question, document_id, history):
    history = history or []

    if not document_id:
        yield "Please upload and process a PDF first.", "", history
        return

    if not question or not question.strip():
        yield "Please enter a question.", "", history
        return

    clean_question = question.strip()
    doc_language = None
    try:
        sample_chunks = get_document_chunks(document_id, limit=2)
        sample_text = " ".join(c.get("text", "") for c in (sample_chunks or []) if isinstance(c, dict))
        doc_language = detect_query_language(sample_text)
    except Exception:
        doc_language = None

    if doc_language and doc_language != "English":
        search_query = rewrite_query_with_history(clean_question, history, target_language=doc_language)
    elif history or is_cross_lingual_query(clean_question):
        search_query = rewrite_query_with_history(clean_question, history)
    else:
        search_query = clean_question

    try:
        chunks = retrieve(search_query, document_id)

        if not chunks:
            yield (
                "Your question doesn't seem to be answered by the active PDF.",
                "",
                history,
            )
            return

        source_lines = [
            f"- Page {chunk['page_number']}, chunk {chunk['chunk_number']}"
            for chunk in chunks
        ]
        sources = "\n".join(source_lines)

        accumulated = ""
        for token in generate_answer_stream(clean_question, chunks, history=history):
            accumulated += token
            yield accumulated, sources, history

        updated_history = [
            *history,
            {"role": "user", "content": clean_question},
            {"role": "assistant", "content": accumulated},
        ]
        yield accumulated, sources, updated_history

    except RuntimeError as exc:
        yield f"Unable to process your question: {exc}", "", history
    except Exception:
        yield (
            "Something went wrong while answering. "
            "Check the Space logs for details.",
            "",
            history,
        )


with gr.Blocks(title="TalktoPdfGPT") as demo:
    gr.Markdown(
        """
        # TalktoPdfGPT
        Upload a PDF and ask multi-turn questions about its contents.
        Answers are streamed and grounded in retrieved PDF passages.
        """
    )

    document_state = gr.State(value=None)
    history_state = gr.State(value=[])

    pdf_file = gr.File(
        label="Upload your PDF",
        file_types=[".pdf"],
        type="filepath",
    )

    process_button = gr.Button("Process PDF", variant="primary")
    upload_status = gr.Textbox(label="Document status", interactive=False)

    process_button.click(
        fn=process_pdf,
        inputs=[pdf_file],
        outputs=[upload_status, document_state, history_state],
    )

    question = gr.Textbox(
        label="Your question",
        placeholder="Ask something about your PDF...",
    )

    ask_button = gr.Button("Ask", variant="primary")
    answer = gr.Markdown(label="Answer")
    sources = gr.Markdown(label="Retrieved sources")

    ask_button.click(
        fn=answer_question,
        inputs=[question, document_state, history_state],
        outputs=[answer, sources, history_state],
    )

    question.submit(
        fn=answer_question,
        inputs=[question, document_state, history_state],
        outputs=[answer, sources, history_state],
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    demo.launch(server_name="0.0.0.0", server_port=port)
