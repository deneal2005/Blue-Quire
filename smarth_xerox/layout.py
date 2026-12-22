"""One imposed PDF source for customer previews and printer downloads."""
import io
import math
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter, Transformation

PAPERS = {'A4': (595.276, 841.89), 'A3': (841.89, 1190.551), 'A5': (419.528, 595.276), 'LETTER': (612, 792), 'LEGAL': (612, 1008)}


def validate_layout(settings):
    n = settings.get('pages_per_sheet', 1)
    if type(n) is not int or n not in (1, 2, 4):
        raise ValueError('Choose 1, 2 or 4 pages per sheet.')
    for key, default in (('margin_mm', 6), ('gap_mm', 4)):
        v = settings.get(key, default)
        if type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 20:
            raise ValueError('Margins and spacing must be between 0 and 20 mm.')
    if settings.get('orientation', 'auto') not in ('auto', 'portrait', 'landscape'):
        raise ValueError('Choose auto, portrait or landscape orientation.')
    if settings.get('paper_size', 'A4').upper() not in PAPERS:
        raise ValueError('This paper size is not supported for print layout.')


def page_numbers(selection, total):
    from .pricing import selected_page_count
    selected_page_count(selection, total)
    if not selection or selection.strip().lower() == 'all':
        return list(range(total))
    pages = set()
    for part in selection.replace(' ', '').split(','):
        ends = list(map(int, part.split('-')))
        pages.update(range(ends[0] - 1, ends[-1]))
    return sorted(pages)


def landscape(settings):
    return settings.get('orientation') == 'landscape' or (settings.get('orientation', 'auto') == 'auto' and settings.get('pages_per_sheet', 1) > 1)


def imposed_pdf(path, settings):
    validate_layout(settings)
    try:
        if path.suffix.lower() == '.pdf':
            reader = PdfReader(path)
            if reader.is_encrypted:
                raise ValueError('Upload a PDF without password protection.')
        else:
            with Image.open(path) as image:
                image = ImageOps.exif_transpose(image).convert('RGB')
                data = io.BytesIO()
                image.save(data, format='PDF')
                reader = PdfReader(data)
        indices = page_numbers(settings.get('page_selection', 'all'), len(reader.pages))
        if not indices or len(reader.pages) > 1000:
            raise ValueError('Choose between 1 and 1000 pages.')
        w, h = PAPERS[settings.get('paper_size', 'A4').upper()]
        if landscape(settings):
            w, h = h, w
        n = settings.get('pages_per_sheet', 1)
        cols, rows = (1, 1) if n == 1 else (2, n // 2)
        margin, gap = settings.get('margin_mm', 6) * 72 / 25.4, settings.get('gap_mm', 4) * 72 / 25.4
        cw, ch = (w - 2 * margin - (cols - 1) * gap) / cols, (h - 2 * margin - (rows - 1) * gap) / rows
        writer = PdfWriter()
        for offset in range(0, len(indices), n):
            sheet = writer.add_blank_page(w, h)
            for slot, index in enumerate(indices[offset:offset + n]):
                page = reader.pages[index]
                page.transfer_rotation_to_content()
                box = page.cropbox
                scale = min(cw / float(box.width), ch / float(box.height))
                x = margin + (slot % cols) * (cw + gap) + (cw - float(box.width) * scale) / 2
                y = h - margin - (slot // cols + 1) * ch - (slot // cols) * gap + (ch - float(box.height) * scale) / 2
                transform = Transformation().translate(-float(box.left), -float(box.bottom)).scale(scale).translate(x, y)
                sheet.merge_transformed_page(page, transform)
        output = io.BytesIO()
        writer.write(output)
        pdf = output.getvalue()
        if settings.get('color', 'bw') == 'bw':
            with tempfile.TemporaryDirectory(prefix='copera-gray-') as tmp:
                source, target = Path(tmp) / 'in.pdf', Path(tmp) / 'out.pdf'
                source.write_bytes(pdf)
                subprocess.run(['gs', '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-sDEVICE=pdfwrite', '-sColorConversionStrategy=Gray', '-dProcessColorModel=/DeviceGray', '-sOutputFile=' + str(target), str(source)], check=True, capture_output=True, timeout=90)
                pdf = target.read_bytes()
        return pdf, len(writer.pages)
    except (ValueError,):
        raise
    except Exception as error:
        raise ValueError('Unable to prepare this document. Export a new PDF and upload it again.') from error


def preview_png(pdf, page):
    with tempfile.TemporaryDirectory(prefix='copera-preview-') as tmp:
        source = Path(tmp) / 'layout.pdf'
        source.write_bytes(pdf)
        target = Path(tmp) / 'page'
        try:
            subprocess.run(['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile', '-scale-to', '1400', '-png', str(source), str(target)], check=True, capture_output=True, timeout=45)
            return target.with_suffix('.png').read_bytes()
        except Exception as error:
            raise ValueError('Preview could not be rendered. Please retry.') from error
