import io
import math
import tempfile
import unittest
from pathlib import Path
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject, DictionaryObject
from smarth_xerox.layout import imposed_pdf, preview_png, validate_layout, render_document
from smarth_xerox.pricing import quote_order

class LayoutTests(unittest.TestCase):
    def test_modes_ranges_orientation_and_duplex(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.pdf'
            for count in (1, 3, 5, 100):
                writer = PdfWriter()
                for i in range(count):
                    page = writer.add_blank_page(842 if i % 2 else 595, 595 if i % 2 else 842)
                    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
                    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
                    stream = DecodedStreamObject(); stream.set_data(f'BT /F1 20 Tf 50 50 Td (Page{i+1}) Tj ET'.encode())
                    page[NameObject('/Contents')] = stream
                writer.write(source)
                for n in (1, 2, 4):
                    for orientation in ('auto', 'portrait', 'landscape'):
                        for selection in ('all', f'1-{min(count,3)}'):
                            selected = count if selection == 'all' else min(count,3)
                            settings = dict(pages_per_sheet=n, orientation=orientation, color='color', paper_size='A4', page_selection=selection)
                            pdf, sides = imposed_pdf(source, settings)
                            reader = PdfReader(io.BytesIO(pdf))
                            self.assertEqual(sides, math.ceil(selected/n))
                            self.assertEqual(' '.join(p.extract_text() for p in reader.pages).split(), ['Page1'] * n if selected == 1 else [f'Page{i+1}' for i in range(selected)])
                            first = reader.pages[0]
                            self.assertEqual(float(first.mediabox.width) > float(first.mediabox.height), orientation == 'landscape' or (orientation == 'auto' and n == 2))
                            for duplex in ('single', 'double'):
                                settings.update(sides=duplex, copies=3)
                                rates = {'A4': {'color_simplex_per_side': 1000, 'color_duplex_per_sheet': 1500}}
                                item = quote_order({'rates': rates}, [{'settings': settings, 'page_count': count}])['items'][0]
                                sheets = math.ceil(sides/2) if duplex == 'double' else sides
                                self.assertEqual(item['physical_sheets'], sheets * 3)
                                self.assertEqual(item['print_paise'], sheets * 3 * (1500 if duplex == 'double' else 1000))
            settings.update(color='bw', page_selection='1', pages_per_sheet=1)
            pdf, _ = imposed_pdf(source, settings)
            self.assertTrue(preview_png(pdf,1).startswith(b'\x89PNG'))

    def test_bounded_worker_preview_matches_print_sides(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sixteen.pdf"
            writer = PdfWriter()
            for i in range(16):
                writer.add_blank_page(595, 842)
            writer.write(source)
            settings = dict(pages_per_sheet=4, orientation="auto", color="bw", paper_size="A4",
                            page_selection="all", copies=1, sides="double")
            preview, count = render_document(source, settings, 16, 4)
            self.assertTrue(preview.startswith(b"\x89PNG"))
            self.assertEqual(count, 4)
            pdf, sides = render_document(source, settings, 16)
            self.assertEqual(len(PdfReader(io.BytesIO(pdf)).pages), 4)
            self.assertEqual(sides, count)
            with self.assertRaises(ValueError):
                render_document(source, settings, 15)
            with self.assertRaises(ValueError):
                render_document(source, settings, 16, 5)

    def test_duplex_copy_padding_and_transparency(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "study.pdf"
            writer = PdfWriter()
            for _ in range(5): writer.add_blank_page(595,842)
            writer.write(path)
            settings = dict(pages_per_sheet=2, orientation="auto", color="bw", paper_size="A4",
                            page_selection="all", copies=3, sides="double")
            output, sides = render_document(path, settings, 5)
            self.assertEqual(sides, 3)
            self.assertEqual(len(PdfReader(io.BytesIO(output)).pages), 4)  # final blank back
            rates = {"A4": {"bw_duplex_per_sheet": 100}}
            line = quote_order({"rates": rates}, [{"settings": settings, "page_count": 5}])["items"][0]
            self.assertEqual(line["physical_sheets"], 6)
            self.assertEqual(line["total_paise"], 600)
            png = Path(directory) / "transparent.png"
            img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
            for y in range(75,125):
                for x in range(75,125): img.putpixel((x,y),(255,0,0,255))
            img.save(png)
            settings.update(pages_per_sheet=1, copies=1, sides="single", color="color")
            preview, _ = render_document(png, settings, 1, 1)
            result = Image.open(io.BytesIO(preview)).convert("RGB")
            center = result.getpixel((result.width//2, result.height//2))
            self.assertGreater(center[0], 200)
            self.assertLess(center[1], 40)
            # Within the placed image but outside the colored center, alpha
            # must be white rather than the previous black matte.
            edge = result.getpixel((result.width//2, result.height//3))
            self.assertTrue(all(channel > 240 for channel in edge), edge)
            settings["color"] = "bw"
            gray, _ = render_document(png, settings, 1, 1)
            center = Image.open(io.BytesIO(gray)).convert("RGB").getpixel((result.width//2,result.height//2))
            self.assertTrue(max(center) - min(center) <= 2, center)
            self.assertTrue(0 < center[0] < 255, center)

    def test_short_files_repeat_one_page_and_mark_other_empty_places(self):
        from PIL import Image

        def quarters(png):
            image = Image.open(io.BytesIO(png)).convert("L")
            w, h = image.width // 2, image.height // 2
            return [image.crop((x, y, x + w, y + h)).getextrema()[0] for y in (0, h) for x in (0, w)]

        with tempfile.TemporaryDirectory() as directory:
            photo = Path(directory) / "photo.png"
            Image.new("RGB", (595, 842), "black").save(photo)
            settings = dict(pages_per_sheet=4, orientation="auto", color="color", paper_size="A4", page_selection="all")
            preview, sides = render_document(photo, settings, 1, 1)
            self.assertEqual(sides, 1)
            self.assertTrue(all(darkest < 50 for darkest in quarters(preview)), quarters(preview))
            printed = preview_png(render_document(photo, settings, 1)[0], 1)
            self.assertTrue(all(darkest < 50 for darkest in quarters(printed)), quarters(printed))
            three = Path(directory) / "three.pdf"
            writer = PdfWriter()
            for _ in range(3): writer.add_blank_page(595, 842)
            writer.write(three)
            marked = quarters(render_document(three, settings, 3, 1)[0])
            self.assertEqual(marked[:3], [255, 255, 255])
            self.assertLess(marked[3], 200)
            printed = Image.open(io.BytesIO(preview_png(render_document(three, settings, 3)[0], 1))).convert("L")
            self.assertEqual(printed.getextrema(), (255, 255))

    def test_invalid_settings(self):
        for settings in ({'pages_per_sheet': True}, {'pages_per_sheet': 3}, {'margin_mm': -1}, {'gap_mm': float('nan')}, {'orientation': 'sideways'}):
            with self.assertRaises(ValueError): validate_layout(settings)

    def test_30_mib_upload_boundary(self):
        from unittest.mock import patch
        from smarth_xerox.documents import validate_document
        from smarth_xerox.accounts import DEFAULT_SETTINGS
        limit = 30 * 1024 * 1024
        data = b'%PDF-1.4\n' + b' ' * (limit - 14) + b'%%EOF'
        self.assertEqual(len(data), limit)
        with patch('smarth_xerox.documents._page_count', return_value=1):
            self.assertEqual(validate_document(data, 'large.pdf', DEFAULT_SETTINGS)[3], 1)
            with self.assertRaisesRegex(ValueError, 'upload limit'):
                validate_document(data + b'\n', 'large.pdf', DEFAULT_SETTINGS)
