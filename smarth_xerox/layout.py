"""One imposed PDF source for customer previews and printer downloads."""
import io
import math
import subprocess
import tempfile
import os
import sys
import json
import signal
import threading
from pathlib import Path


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
    if not isinstance(settings.get('paper_size', 'A4'), str) or settings.get('paper_size', 'A4').upper() not in PAPERS:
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
    # Two upright pages fit best on a sideways sheet. One or four fit best upright.
    return settings.get('orientation') == 'landscape' or (settings.get('orientation', 'auto') == 'auto' and settings.get('pages_per_sheet', 1) == 2)


def sheet_places(settings):
    """The sheet's size, then the left, top, width and height of each page place on it, in points."""
    w, h = PAPERS[settings.get('paper_size', 'A4').upper()]
    if landscape(settings):
        w, h = h, w
    n = settings.get('pages_per_sheet', 1)
    cols, rows = (1, 1) if n == 1 else (2, n // 2)
    margin, gap = settings.get('margin_mm', 6) * 72 / 25.4, settings.get('gap_mm', 4) * 72 / 25.4
    cw, ch = (w - 2 * margin - (cols - 1) * gap) / cols, (h - 2 * margin - (rows - 1) * gap) / rows
    return w, h, [(margin + (slot % cols) * (cw + gap), margin + (slot // cols) * (ch + gap), cw, ch) for slot in range(n)]


def side_count(pages, settings):
    n = settings.get("pages_per_sheet", 1)
    if type(n) is not int or n not in (1, 2, 4):
        raise ValueError("Choose 1, 2 or 4 pages per sheet.")
    return (pages + n - 1) // n


def artifact_page_count(sides, settings):
    # Add an intentionally blank back to each odd duplex copy so a driver
    # cannot put the start of copy 2 on the back of copy 1's last sheet.
    return sides + int(settings.get("sides") == "double" and settings.get("copies", 1) > 1 and sides % 2 == 1)


def imposed_pdf(path, settings, preview_side=None, expected_pages=None):
    from PIL import Image, ImageOps
    from pypdf import PdfReader, PdfWriter, Transformation
    validate_layout(settings)
    try:
        if path.suffix.lower() == '.pdf':
            reader = PdfReader(path)
            if reader.is_encrypted:
                raise ValueError('Upload a PDF without password protection.')
        else:
            with Image.open(path) as image:
                if (not 0 < image.width <= 16384 or not 0 < image.height <= 16384
                        or image.width * image.height > 64_000_000):
                    raise ValueError("Image dimensions exceed the supported print limit.")
                image = ImageOps.exif_transpose(image).convert('RGBA')
                # Transparent logos and study diagrams should print on white,
                # not turn transparent regions into solid black ink.
                background = Image.new('RGBA', image.size, (255, 255, 255, 255))
                background.alpha_composite(image)
                image = background.convert('RGB')
                data = io.BytesIO()
                image.save(data, format='PDF')
                reader = PdfReader(data)
        if not 1 <= len(reader.pages) <= 5000:
            raise ValueError('Choose a document with 1 to 5000 pages.')
        if expected_pages is not None and len(reader.pages) != expected_pages:
            raise ValueError('The verified page count differs from the PDF. Contact the shop before printing.')
        indices = page_numbers(settings.get('page_selection', 'all'), len(reader.pages))
        if not indices:
            raise ValueError('Select at least one page.')
        w, h, places = sheet_places(settings)
        n = settings.get('pages_per_sheet', 1)
        total = side_count(len(indices), settings)
        if preview_side is not None:
            if not 1 <= preview_side <= total:
                raise ValueError('Preview side is outside this document.')
            indices = indices[(preview_side - 1) * n:preview_side * n]
        # A single page (a photo or an ID card) fills every place on the sheet.
        if len(indices) == 1:
            indices = indices * n
        writer, turned = PdfWriter(), PdfWriter()
        for offset in range(0, len(indices), n):
            sheet = writer.add_blank_page(w, h)
            for slot, index in enumerate(indices[offset:offset + n]):
                page = reader.pages[index]
                # The print artifact must not carry document-level actions or
                # interactive annotations (links, forms, launches, embedded files).
                page.pop('/Annots', None)
                page.pop('/AA', None)
                if page.rotation:  # Only a page inside a writer can have its content turned.
                    page = turned.add_page(page)
                    page.transfer_rotation_to_content()
                box = page.cropbox
                if not all(math.isfinite(float(v)) and 0 < float(v) <= 200000 for v in (box.width, box.height)):
                    raise ValueError('Invalid PDF page dimensions.')
                left, top, cw, ch = places[slot]
                scale = min(cw / float(box.width), ch / float(box.height))
                x = left + (cw - float(box.width) * scale) / 2
                y = h - top - ch + (ch - float(box.height) * scale) / 2
                transform = Transformation().translate(-float(box.left), -float(box.bottom)).scale(scale).translate(x, y)
                sheet.merge_transformed_page(page, transform)
        if preview_side is None and artifact_page_count(total, settings) > total:
            writer.add_blank_page(w, h)
        output = io.BytesIO()
        writer.write(output)
        pdf = output.getvalue()
        if settings.get('color', 'bw') == 'bw' and preview_side is None:  # A preview is drawn in gray instead.
            with tempfile.TemporaryDirectory(prefix='copera-gray-') as tmp:
                source, target = Path(tmp) / 'in.pdf', Path(tmp) / 'out.pdf'
                source.write_bytes(pdf)
                subprocess.run(['gs', '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-sDEVICE=pdfwrite', '-sColorConversionStrategy=Gray', '-dProcessColorModel=/DeviceGray', '-sOutputFile=' + str(target), str(source)], check=True, capture_output=True, timeout=90)
                pdf = target.read_bytes()
        return pdf, total
    except (ValueError,):
        raise
    except Exception as error:
        raise ValueError('Unable to prepare this document. Export a new PDF and upload it again.') from error


def preview_png(pdf, page, gray=False):
    with tempfile.TemporaryDirectory(prefix='copera-preview-') as tmp:
        source = Path(tmp) / 'layout.pdf'
        source.write_bytes(pdf)
        target = Path(tmp) / 'page'
        try:
            subprocess.run(['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile', '-scale-to', '1400', '-png', *(['-gray'] if gray else []), str(source), str(target)], check=True, capture_output=True, timeout=45)
            return target.with_suffix('.png').read_bytes()
        except Exception as error:
            raise ValueError('Preview could not be rendered. Please retry.') from error


def mark_empty_places(png, settings, used):
    """Outline unused places in the preview, so a short file does not look broken. Never printed."""
    from PIL import Image, ImageDraw, ImageFont
    w, _, places = sheet_places(settings)
    if used >= len(places):
        return png
    image = Image.open(io.BytesIO(png)).convert('RGB')
    draw, zoom = ImageDraw.Draw(image), image.width / w
    dash, line, color = round(9 * zoom), max(1, round(zoom)), '#8a9bb0'
    font = ImageFont.load_default(round(32 * zoom))
    for place in places[used:]:
        x, y, cw, ch = (round(value * zoom) for value in place)
        for start in range(x, x + cw, dash * 2):
            for edge in (y, y + ch):
                draw.line((start, edge, min(start + dash, x + cw), edge), fill=color, width=line)
        for start in range(y, y + ch, dash * 2):
            for edge in (x, x + cw):
                draw.line((edge, start, edge, min(start + dash, y + ch)), fill=color, width=line)
        draw.text((x + cw / 2, y + ch / 2), 'Empty', fill=color, font=font, anchor='mm')
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def png_to_webp(png: bytes, quality: int = 84) -> bytes:
    """Convert rendered PNG preview bytes to lossless-alpha WebP for supported clients."""
    from PIL import Image
    with Image.open(io.BytesIO(png)) as image:
        out = io.BytesIO()
        image.save(out, format='WEBP', quality=max(50, min(95, quality)), method=4)
        return out.getvalue()


def _render_cache_key(path, settings, expected_pages, preview_side) -> str | None:
    import hashlib
    if hasattr(path, "shop_id") and hasattr(path, "name"):
        identity = f"db:{path.shop_id}:{path.name}"
    elif hasattr(path, "stat") and path.is_file():
        st = path.stat()
        identity = f"fs:{path.resolve()}:{st.st_size}:{st.st_mtime_ns}"
    else:
        return None
    spec = json.dumps(
        {"id": identity, "settings": settings, "expected": expected_pages, "side": preview_side},
        sort_keys=True, separators=(",", ":"),
    )
    digest = hashlib.sha256(spec.encode("utf-8")).hexdigest()[:24]
    return f"layout:v1:{'prev' if preview_side is not None else 'pdf'}:{digest}"


# Each request runs in a fresh bounded process, sharing no application secrets
# in its environment. This is resource isolation, not a complete malware sandbox.
# Read here, not through config, which would load .env into the isolated process.
_SLOTS = threading.BoundedSemaphore(int(os.environ.get("SMX_LAYOUT_WORKERS") or 2))
_WAIT_SECONDS = 8
_MAX_OUTPUT = 50 * 1024 * 1024


class LayoutBusy(ValueError):
    """Every layout worker is in use. Asking again shortly is safe."""


def render_document(path, settings, expected_pages, preview_side=None):
    import struct
    from .cache import CACHE
    validate_layout(settings)
    if not isinstance(expected_pages, int) or expected_pages < 1:
        raise ValueError('The shop must verify the page count before preparing a print layout.')
    if preview_side is not None:
        selected = len(page_numbers(settings.get("page_selection", "all"), expected_pages))
        if not isinstance(preview_side, int) or not 1 <= preview_side <= side_count(selected, settings):
            raise ValueError("Preview side is outside this document.")
    cache_key = _render_cache_key(path, settings, expected_pages, preview_side)
    if cache_key is not None:
        cached = CACHE.get_bytes(cache_key)
        if cached is not None and len(cached) >= 8:
            count = struct.unpack(">Q", cached[:8])[0]
            return cached[8:], count
    if not _SLOTS.acquire(timeout=_WAIT_SECONDS):
        raise LayoutBusy('Print layout preparation is busy. Try again shortly.')
    try:
        from .documents import on_disk
        with on_disk(path) as path, tempfile.TemporaryDirectory(prefix='copera-layout-') as tmp:
            root = Path(tmp)
            payload = json.dumps({'settings': settings, 'expected_pages': expected_pages, 'preview_side': preview_side})
            env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'LANG', 'LC_ALL') if k in os.environ}
            env.update({'HOME': tmp, 'TMPDIR': tmp, 'PYTHONDONTWRITEBYTECODE': '1'})
            proc = subprocess.Popen([sys.executable, '-m', 'smarth_xerox.layout', str(path), tmp],
                cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                proc.communicate(payload.encode(), timeout=15 if preview_side is not None else 90)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise ValueError('Print layout preparation timed out. Try a smaller PDF.')
            output = root / 'result'
            count = root / 'count'
            if proc.returncode or not output.is_file() or not count.is_file():
                raise ValueError('Unable to prepare this print layout. Export a new PDF or contact the shop.')
            if output.stat().st_size > _MAX_OUTPUT:
                raise ValueError('The prepared document exceeds the print layout limit.')
            raw_bytes, total_count = output.read_bytes(), int(count.read_text())
            if cache_key is not None and len(raw_bytes) <= 8 * 1024 * 1024:
                CACHE.set_bytes(cache_key, struct.pack(">Q", total_count) + raw_bytes, ttl_seconds=600)
            return raw_bytes, total_count
    finally:
        _SLOTS.release()


if __name__ == '__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 ** 2, 512 * 1024 ** 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_OUTPUT, _MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 65))
    payload = json.load(sys.stdin)
    path, root = Path(sys.argv[1]), Path(sys.argv[2])
    pdf, count = imposed_pdf(path, payload['settings'], payload['preview_side'], payload['expected_pages'])
    if payload['preview_side'] is not None:
        shown = payload['settings']
        n = shown.get('pages_per_sheet', 1)
        selected = len(page_numbers(shown.get('page_selection', 'all'), payload['expected_pages']))
        pdf = mark_empty_places(preview_png(pdf, 1, shown.get('color', 'bw') == 'bw'), shown, n if selected == 1 else min(n, selected - (payload['preview_side'] - 1) * n))
    (root / 'result').write_bytes(pdf)
    (root / 'count').write_text(str(count))
