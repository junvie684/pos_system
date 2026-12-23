"""The product import's spreadsheet files: read an upload into rows of text,
write the template and the rows-to-fix sheet. No database."""
import csv
import io
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

logger = logging.getLogger(__name__)

COLUMNS = [
    ('name', 'Name'),
    ('category', 'Category'),
    ('price', 'Price'),
    ('cost', 'Cost'),
    ('stock', 'Stock'),
    ('unit', 'Unit'),
    ('barcode', 'Barcode'),
    ('reorder_level', 'Reorder level'),
    ('reorder_quantity', 'Reorder quantity'),
    ('track_expiry', 'Track expiry'),
    ('expiry_date', 'Expiry date'),
    ('batch_number', 'Batch no.'),
    ('pack_name', 'Pack name'),
    ('pack_size', 'Pack size'),
    ('pack_price', 'Pack price'),
    ('pack_barcode', 'Pack barcode'),
]
MAX_ROWS = 2000
MAX_BYTES = 5 * 1024 * 1024
# This many empty rows in a row means the data has ended. Formatting can run
# far down a real sheet, and a crafted file can claim millions of rows.
_MAX_EMPTY_RUN = 2000

XLS_MESSAGE = 'Save the file as .xlsx (Excel Workbook) or .csv and upload it again.'
TOO_BIG_MESSAGE = ('Up to 2,000 products and 5 MB per file. '
                   'Split the sheet and upload each part.')
UNREADABLE_MESSAGE = ("This file couldn't be read. Open it in Excel, save it as "
                      ".xlsx, and try again.")
MISSING_COLUMN_MESSAGE = 'The file needs a Name column and a Price column.'

_TEXT_COLUMNS = ('barcode', 'pack_barcode')


class ImportFileError(Exception):
    """The file as a whole can't be imported; str() is shown to the user."""


@dataclass
class SheetRow:
    number: int             # sheet row number, the heading being row 1
    values: dict[str, str]  # every COLUMNS key; '' when blank


def read_sheet(upload):
    extension = os.path.splitext(upload.name)[1].lower()
    if extension == '.xls':
        raise ImportFileError(XLS_MESSAGE)
    readers = {'.xlsx': _xlsx_lines, '.csv': _csv_lines}
    if extension not in readers:
        raise ImportFileError(UNREADABLE_MESSAGE)
    if upload.size > MAX_BYTES:
        raise ImportFileError(TOO_BIG_MESSAGE)
    upload.seek(0)
    data = upload.read()
    try:
        return _rows(readers[extension](data))
    except ImportFileError:
        raise
    except Exception as exc:
        # A damaged or disguised file can fail in many ways inside the readers.
        logger.exception('Product import file could not be read')
        raise ImportFileError(UNREADABLE_MESSAGE) from exc


def _xlsx_lines(data):
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        # Some programs save a wrong sheet size, which would cut off rows.
        sheet.reset_dimensions()
        yield from sheet.iter_rows(values_only=True)
    finally:
        workbook.close()


def _csv_lines(data):
    # strict: an unclosed quote would otherwise swallow the rows after it.
    yield from csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''),
                          strict=True)


def _rows(lines):
    """Lines of cells, heading line first, into SheetRows."""
    headings = [_normalise(_text(cell)) for cell in next(lines, ())]
    positions = {key: headings.index(_normalise(heading))
                 for key, heading in COLUMNS if _normalise(heading) in headings}
    if 'name' not in positions or 'price' not in positions:
        raise ImportFileError(MISSING_COLUMN_MESSAGE)

    rows = []
    empty_run = 0
    for number, line in enumerate(lines, start=2):
        cells = [_text(cell) for cell in line]
        if not any(cells):
            empty_run += 1
            if empty_run == _MAX_EMPTY_RUN:
                break
            continue
        empty_run = 0
        if len(rows) == MAX_ROWS:
            raise ImportFileError(TOO_BIG_MESSAGE)
        rows.append(SheetRow(number, {
            key: cells[positions[key]]
            if positions.get(key, len(cells)) < len(cells) else ''
            for key, _ in COLUMNS
        }))
    return rows


def _normalise(heading):
    return ' '.join(heading.strip().rstrip('*').split()).lower()


def _text(value):
    if value is None:
        return ''
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        # Six places drops formula noise such as 12.100000000000001;
        # adding 0.0 turns -0.0 into 0.0.
        return f'{round(value, 6) + 0.0:.6f}'.rstrip('0').rstrip('.')
    return str(value).strip()


def template_xlsx():
    examples = [
        {'name': 'Lucky Me Pancit Canton 60g', 'category': 'Noodles',
         'price': 18.00, 'cost': 14.50, 'stock': 120, 'unit': 'piece',
         'barcode': '4807770270017', 'reorder_level': 24, 'track_expiry': 'yes',
         'expiry_date': date(2027, 6, 30), 'pack_name': 'case',
         'pack_size': 72, 'pack_price': 1250.00},
        {'name': 'Tide Powder 70g', 'category': 'Detergent', 'price': 12.00,
         'cost': 9.75, 'stock': 80, 'unit': 'sachet', 'reorder_level': 20,
         'track_expiry': 'no'},
    ]
    workbook, sheet = _new_sheet([heading for _, heading in COLUMNS])
    for row, example in enumerate(examples, start=2):
        for column, (key, _) in enumerate(COLUMNS, start=1):
            cell = sheet.cell(row, column, example.get(key))
            if key in _TEXT_COLUMNS:
                cell.number_format = '@'
            elif key in ('price', 'cost', 'pack_price'):
                cell.number_format = '0.00'
            elif key == 'expiry_date':
                cell.number_format = 'yyyy-mm-dd'
    return _save(workbook)


def rows_xlsx(rows):
    """(number, values, problem) lines, for "Download rows to fix"."""
    headings = [heading for _, heading in COLUMNS] + ['Problem']
    workbook, sheet = _new_sheet(headings)
    for row, (_, values, problem) in enumerate(rows, start=2):
        line = [values.get(key, '') for key, _ in COLUMNS] + [problem]
        for column, value in enumerate(line, start=1):
            value = ILLEGAL_CHARACTERS_RE.sub('', value)
            if not value:
                continue
            cell = sheet.cell(row, column, value)
            # Uploaded text stays text: "=..." must not become a formula.
            cell.data_type = 's'
            if column <= len(COLUMNS) and COLUMNS[column - 1][0] in _TEXT_COLUMNS:
                cell.number_format = '@'
    sheet.column_dimensions[get_column_letter(len(headings))].width = 60
    return _save(workbook)


def _new_sheet(headings):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Products'
    sheet.append(headings)
    for column, cell in enumerate(sheet[1], start=1):
        cell.font = Font(bold=True)
        dimension = sheet.column_dimensions[get_column_letter(column)]
        dimension.width = max(len(cell.value) + 4, 12)
    for key, width in (('name', 34), ('category', 18),
                       ('barcode', 18), ('pack_barcode', 18)):
        column = [k for k, _ in COLUMNS].index(key) + 1
        dimension = sheet.column_dimensions[get_column_letter(column)]
        dimension.width = width
        if key in _TEXT_COLUMNS:
            # Also covers the rows typed later, so long barcodes stay digits.
            dimension.number_format = '@'
    return workbook, sheet


def _save(workbook):
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()
