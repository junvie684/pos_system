import io
from datetime import datetime

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook, load_workbook

from products.import_file import (
    COLUMNS, MAX_BYTES, ImportFileError, read_sheet, rows_xlsx, template_xlsx,
)

TOO_BIG = 'Up to 2,000 products and 5 MB per file. Split the sheet and upload each part.'
UNREADABLE = ("This file couldn't be read. Open it in Excel, save it as .xlsx, "
              "and try again.")
MISSING = 'The file needs a Name column and a Price column.'
XLS = 'Save the file as .xlsx (Excel Workbook) or .csv and upload it again.'
HEADINGS = [heading for _, heading in COLUMNS]


def xlsx(*rows, name='p.xlsx'):
    wb = Workbook()
    for row in rows:
        wb.active.append(list(row))
    out = io.BytesIO()
    wb.save(out)
    return SimpleUploadedFile(name, out.getvalue())


def csv_file(text, encoding='utf-8'):
    return SimpleUploadedFile('p.csv', text.encode(encoding))


class ReadSheetTests(SimpleTestCase):

    def assertRefused(self, upload, message):
        with self.assertRaises(ImportFileError) as caught:
            read_sheet(upload)
        self.assertEqual(str(caught.exception), message)

    def assertUnreadable(self, upload):
        """Refused because a reader failed, which is also logged."""
        with self.assertLogs('products.import_file', 'ERROR') as logs:
            self.assertRefused(upload, UNREADABLE)
        return logs.output[0]

    def test_template_round_trips(self):
        data = template_xlsx()
        rows = read_sheet(SimpleUploadedFile('t.xlsx', data))
        self.assertEqual([r.number for r in rows], [2, 3])
        first, second = (r.values for r in rows)
        self.assertEqual(first, {
            'name': 'Lucky Me Pancit Canton 60g', 'category': 'Noodles',
            'price': '18', 'cost': '14.5', 'stock': '120', 'unit': 'piece',
            'barcode': '4807770270017', 'reorder_level': '24',
            'reorder_quantity': '', 'track_expiry': 'yes',
            'expiry_date': '2027-06-30', 'batch_number': '', 'pack_name': 'case',
            'pack_size': '72', 'pack_price': '1250', 'pack_barcode': '',
        })
        self.assertEqual(second['name'], 'Tide Powder 70g')
        self.assertEqual(second['category'], 'Detergent')
        self.assertEqual((second['price'], second['cost']), ('12', '9.75'))
        self.assertEqual((second['stock'], second['unit']), ('80', 'sachet'))
        self.assertEqual((second['barcode'], second['reorder_level']), ('', '20'))
        self.assertEqual((second['track_expiry'], second['pack_name']), ('no', ''))

    def test_template_layout(self):
        ws = load_workbook(io.BytesIO(template_xlsx())).worksheets[0]
        self.assertEqual(ws.title, 'Products')
        self.assertEqual([c.value for c in ws[1]], HEADINGS)
        self.assertTrue(all(c.font.bold for c in ws[1]))
        for heading in ('Barcode', 'Pack barcode'):
            column = ws.cell(1, HEADINGS.index(heading) + 1).column_letter
            self.assertEqual(ws[f'{column}2'].number_format, '@')
            # Rows the owner types later are text too.
            self.assertEqual(ws.column_dimensions[column].number_format, '@')
            self.assertGreaterEqual(ws.column_dimensions[column].width, 15)

    def test_headings_any_order_and_case(self):
        rows = read_sheet(xlsx(
            ['PRICE*', ' name ', 'Unknown', 'track  expiry'],
            [50, '  Soap  ', 'x', 'yes'],
        ))
        values = rows[0].values
        self.assertEqual(values['price'], '50')
        self.assertEqual(values['name'], 'Soap')
        self.assertEqual(values['track_expiry'], 'yes')
        self.assertEqual(list(values), [key for key, _ in COLUMNS])
        self.assertNotIn('x', values.values())

    def test_missing_name_or_price_column(self):
        self.assertRefused(xlsx(['Name', 'Cost'], ['Soap', 1]), MISSING)
        self.assertRefused(xlsx(['Price'], [1]), MISSING)
        self.assertRefused(csv_file(''), MISSING)

    def test_numeric_cells_read_as_text_digits(self):
        rows = read_sheet(xlsx(
            ['Name', 'Price', 'Barcode', 'Stock'],
            ['Soap', 14.5, 4807770270017, 120.0],
        ))
        values = rows[0].values
        self.assertEqual(values['barcode'], '4807770270017')
        self.assertEqual(values['stock'], '120')
        self.assertEqual(values['price'], '14.5')

    def test_float_noise_rounded_to_six_places(self):
        rows = read_sheet(xlsx(
            ['Name', 'Price', 'Cost', 'Stock', 'Barcode'],
            ['Soap', 12.100000000000001, 9.333333333, 120.0, 4807770270017],
            ['Salt', 0.1 + 0.2, 0.000001, -0.0000001, 7],
        ))
        first, second = (r.values for r in rows)
        self.assertEqual(
            (first['price'], first['cost'], first['stock'], first['barcode']),
            ('12.1', '9.333333', '120', '4807770270017'))
        self.assertEqual(
            (second['price'], second['cost'], second['stock'], second['barcode']),
            ('0.3', '0.000001', '0', '7'))

    def test_date_cell_becomes_iso(self):
        rows = read_sheet(xlsx(
            ['Name', 'Price', 'Expiry date'], ['Soap', 1, datetime(2027, 6, 30)],
        ))
        self.assertEqual(rows[0].values['expiry_date'], '2027-06-30')

    def test_empty_rows_ignored(self):
        rows = read_sheet(xlsx(
            ['Name', 'Price'], ['Soap', 1], [], ['  ', None], ['Salt', 2], [],
        ))
        self.assertEqual([(r.number, r.values['name']) for r in rows],
                         [(2, 'Soap'), (5, 'Salt')])

    def test_csv_with_bom(self):
        rows = read_sheet(csv_file('\ufeffName,Price\nSoap,50\n'))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].number, rows[0].values['name'],
                          rows[0].values['price']), (2, 'Soap', '50'))

    def test_csv_not_utf8_refused(self):
        self.assertUnreadable(csv_file('Name,Price\nJalapeño,5\n', 'cp1252'))

    def test_csv_unclosed_quote_refused(self):
        self.assertUnreadable(
            csv_file('Name,Price\nSoap,5\n"Salt,2\nRice,3\nOil,4\n'))

    def test_reading_stops_after_a_long_empty_run(self):
        wb = Workbook()
        for row in (['Name', 'Price'], ['Soap', 1], ['Salt', 2]):
            wb.active.append(row)
        wb.active.cell(row=20002, column=1, value='stray')
        out = io.BytesIO()
        wb.save(out)
        rows = read_sheet(SimpleUploadedFile('p.xlsx', out.getvalue()))
        self.assertEqual([r.values['name'] for r in rows], ['Soap', 'Salt'])

    def test_empty_run_counter_resets_on_a_product(self):
        lines = ['Name,Price', 'Soap,1'] + [''] * 1999 + ['Salt,2']
        lines += [''] * 1999 + ['Rice,3']
        rows = read_sheet(csv_file('\n'.join(lines)))
        self.assertEqual([r.number for r in rows], [2, 2002, 4002])

    def test_formatting_far_down_is_not_an_error(self):
        wb = Workbook()
        for row in (['Name', 'Price'], ['Soap', 1], ['Salt', 2]):
            wb.active.append(row)
        for number in range(4, 30001):
            cell = wb.active.cell(row=number, column=1, value='' if number % 2 else None)
            cell.number_format = '@'
        out = io.BytesIO()
        wb.save(out)
        rows = read_sheet(SimpleUploadedFile('p.xlsx', out.getvalue()))
        self.assertEqual([r.number for r in rows], [2, 3])

    def test_xls_refused(self):
        self.assertRefused(SimpleUploadedFile('p.XLS', b'old'), XLS)

    def test_other_extension_refused(self):
        self.assertRefused(SimpleUploadedFile('p.pdf', b'%PDF'), UNREADABLE)

    def test_garbage_xlsx_refused(self):
        log = self.assertUnreadable(SimpleUploadedFile('p.xlsx', b'not a zip'))
        self.assertIn('BadZipFile', log)

    def test_too_big(self):
        class Huge:
            name = 'p.xlsx'
            size = MAX_BYTES + 1

            def read(self, *args):
                raise AssertionError('read before the size check')

        self.assertRefused(Huge(), TOO_BIG)

    def test_too_many_rows(self):
        rows = [['Name', 'Price']] + [[f'P{i}', 1] for i in range(2001)]
        self.assertRefused(xlsx(*rows), TOO_BIG)

    def test_row_limit_does_not_count_empty_rows(self):
        rows = [['Name', 'Price']]
        for i in range(2000):
            rows += [[f'P{i}', 1], []]
        self.assertEqual(len(read_sheet(xlsx(*rows))), 2000)


class RowsXlsxTests(SimpleTestCase):

    def test_rows_xlsx_has_problem_column(self):
        values = dict.fromkeys((key for key, _ in COLUMNS), '')
        values.update(name='Soap', price='abc', barcode='0012345')
        ws = load_workbook(io.BytesIO(
            rows_xlsx([(7, values, 'Price: Enter a number.')]))).worksheets[0]
        self.assertEqual([c.value for c in ws[1]], HEADINGS + ['Problem'])
        self.assertEqual(ws.max_row, 2)
        line = {h: c.value for h, c in zip([c.value for c in ws[1]], ws[2])}
        self.assertEqual(line['Name'], 'Soap')
        self.assertEqual(line['Price'], 'abc')
        self.assertEqual(line['Barcode'], '0012345')
        self.assertIsNone(line['Cost'])
        self.assertEqual(line['Problem'], 'Price: Enter a number.')

    def test_values_are_never_formulas(self):
        values = dict.fromkeys((key for key, _ in COLUMNS), '')
        values.update(name='=HYPERLINK("http://x")', category='a\x0bb')
        ws = load_workbook(io.BytesIO(rows_xlsx([(2, values, '')]))).worksheets[0]
        self.assertEqual(ws['A2'].data_type, 's')
        self.assertEqual(ws['A2'].value, '=HYPERLINK("http://x")')
        self.assertEqual(ws['B2'].value, 'ab')
