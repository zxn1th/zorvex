"""Targeted Word edits and PDF page operations, preserving the input file."""
import json
from pathlib import Path
import uuid


def office_documents(parameters, **kwargs):
    source = Path(parameters.get('path', '')).expanduser()
    if not source.is_absolute() or not source.is_file():
        raise ValueError('Provide the absolute path of an existing document')
    action = parameters.get('action', 'read')
    if source.suffix.lower() == '.docx':
        from docx import Document
        document = Document(source)
        paragraphs = list(document.paragraphs)
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    paragraphs.extend(cell.paragraphs)
        if action == 'read':
            return json.dumps([{'paragraph': i, 'text': p.text} for i, p in enumerate(paragraphs)], ensure_ascii=False)
        if action != 'replace':
            raise ValueError('Word supports read or replace')
        old, new = parameters.get('old_text', ''), parameters.get('new_text')
        if not old or not isinstance(new, str):
            raise ValueError('Provide old_text and new_text')
        matches = [(p, run) for p in paragraphs for run in p.runs if old in run.text]
        if len(matches) != 1 or matches[0][1].text.count(old) != 1:
            raise ValueError('Text must match exactly once within a single formatting run; cross-format edits require manual review')
        run = matches[0][1]
        run.text = run.text.replace(old, new, 1)
        output = source.with_name(source.stem + '-edited-' + uuid.uuid4().hex[:8] + '.docx')
        document.save(output)
        Document(output)  # reopen before reporting success
    elif source.suffix.lower() == '.pdf':
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(source)
        if reader.is_encrypted:
            raise ValueError('Encrypted PDFs are not supported by this tool')
        if action == 'read':
            page = int(parameters.get('page', 1))
            if not 1 <= page <= len(reader.pages):
                raise ValueError('Page out of range')
            return json.dumps({'page': page, 'pages': len(reader.pages), 'text': reader.pages[page-1].extract_text()}, ensure_ascii=False)
        if action != 'extract_pages':
            raise ValueError('PDF supports read or extract_pages; arbitrary PDF text editing is not supported')
        pages = parameters.get('pages', [])
        if not pages or any(type(p) is not int or not 1 <= p <= len(reader.pages) for p in pages):
            raise ValueError('Provide valid one-based page numbers')
        writer = PdfWriter()
        for page in pages:
            writer.add_page(reader.pages[page-1])
        output = source.with_name(source.stem + '-pages-' + uuid.uuid4().hex[:8] + '.pdf')
        with output.open('xb') as stream:
            writer.write(stream)
        if len(PdfReader(output).pages) != len(pages):
            raise RuntimeError('Output verification failed')
    else:
        raise ValueError('Supported formats: .docx and .pdf')
    return json.dumps({'output': str(output), 'original_preserved': True, 'verification': 'Reopened successfully; visual layout has not been reviewed'})


TOOL = {'name': 'office_documents', 'description': 'Read Word/PDF files, replace a unique passage within a Word formatting run, or extract PDF pages. Writes a new copy, preserving the original. Does not edit arbitrary PDF text or claim layout verification.',
        'parameters': {'type': 'OBJECT', 'properties': {**{k: {'type': 'STRING'} for k in ('path', 'action', 'old_text', 'new_text')}, 'page': {'type': 'INTEGER'}, 'pages': {'type': 'ARRAY', 'items': {'type': 'INTEGER'}}}, 'required': ['path', 'action']}, 'handler': office_documents}
