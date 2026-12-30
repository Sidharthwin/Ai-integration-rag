import io

from docx import Document


def docx(title: str, *paragraphs: str) -> bytes:
    document = Document()
    document.add_heading(title, 0)
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
