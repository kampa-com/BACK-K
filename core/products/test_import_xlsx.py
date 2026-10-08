"""Импорт каталога из Excel-выгрузки: правила пропуска, дублей, категорий и отката."""
import os
import tempfile
from decimal import Decimal
from io import StringIO

import openpyxl
from django.core.management import call_command
from django.core.management.base import CommandError

from companies.models import Company
from products.importers import ImportFileError, import_products, read_rows
from products.models import Category, Product
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, Warehouse

HEADER = [
    'Название товара', 'Штрихкод', 'Артикул', 'Доп. код', 'Закуп. цена', 'Прод. цена', 'Ед. изм',
    'Наценка', 'Маржа', 'Номер на весах', 'Дата изм.', 'Поставщик', 'Оптовая цена', 'Категория',
    'Подкатегория',
]


def make_row(name, barcode, purchase=100, selling=200, unit='шт', category='Незаданные'):
    row = [None] * len(HEADER)
    row[0], row[1], row[4], row[5], row[6], row[13] = name, barcode, purchase, selling, unit, category
    return row


class XlsxMixin:
    def write_xlsx(self, rows, header=HEADER):
        handle = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        workbook.save(handle.name)
        return handle.name

    def run_import(self, rows, **kwargs):
        parsed, errors = read_rows(self.write_xlsx(rows))
        return import_products(
            parsed, company=self.company, warehouse=self.warehouse, read_errors=errors, **kwargs,
        )


class ReadRowsTests(XlsxMixin, TenantApiTestCase):
    def test_reads_columns_by_header_in_any_order(self):
        path = self.write_xlsx(
            [['Футболка', '2110000000001', 150, 300]],
            header=['Название товара', 'Штрихкод', 'Закуп. цена', 'Прод. цена'],
        )

        rows, errors = read_rows(path)

        self.assertEqual(errors, [])
        self.assertEqual((rows[0].name, rows[0].barcode), ('Футболка', '2110000000001'))
        self.assertEqual((rows[0].purchase_price, rows[0].selling_price), (Decimal('150.00'), Decimal('300.00')))

    def test_numeric_barcode_cell_is_not_turned_into_float_text(self):
        rows, _ = read_rows(self.write_xlsx([make_row('Худи', 2110000001780.0)]))

        self.assertEqual(rows[0].barcode, '2110000001780')

    def test_missing_required_columns_is_rejected(self):
        path = self.write_xlsx([['x', 'y']], header=['Что-то', 'Другое'])

        with self.assertRaises(ImportFileError):
            read_rows(path)

    def test_not_an_excel_file_is_rejected(self):
        handle = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        handle.write(b'not a zip at all')
        handle.close()
        self.addCleanup(os.unlink, handle.name)

        with self.assertRaises(ImportFileError):
            read_rows(handle.name)

    def test_bad_and_negative_prices_are_reported_not_fatal(self):
        rows, errors = read_rows(self.write_xlsx([
            make_row('Хорошая', '1', 100, 200),
            make_row('Плохая цена', '2', 100, 'abc'),
            make_row('Минус', '3', -5, 200),
            make_row('NaN', '4', 'NaN', 200),
            make_row('Огромная', '5', 100, 10 ** 15),
        ]))

        self.assertEqual([r.name for r in rows], ['Хорошая'])
        self.assertEqual(len(errors), 4)

    def test_comma_decimal_and_spaces_in_price(self):
        rows, errors = read_rows(self.write_xlsx([make_row('Кепка', '1', '1 200,50', '2 500,5')]))

        self.assertEqual(errors, [])
        self.assertEqual(rows[0].selling_price, Decimal('2500.50'))

    def test_blank_rows_are_skipped_and_nameless_row_is_error(self):
        rows, errors = read_rows(self.write_xlsx([
            [None] * 15,
            make_row('', '777'),
            make_row('Куртка', '8'),
        ]))

        self.assertEqual([r.name for r in rows], ['Куртка'])
        self.assertEqual(len(errors), 1)


class ImportProductsTests(XlsxMixin, TenantApiTestCase):
    def test_creates_products_with_stock_row_and_prices(self):
        report = self.run_import([make_row('Джинсы богнер 3250', '2110000001810', 1650, 2650)])

        self.assertEqual(report.created, 1)
        product = Product.objects.get(barcode='2110000001810')
        self.assertEqual(product.company_id, self.company.id)
        self.assertEqual(product.warehouse_id, self.warehouse.id)
        self.assertEqual((product.purchase_price, product.selling_price), (Decimal('1650'), Decimal('2650')))
        self.assertEqual((product.vip_price, product.regional_price), (Decimal('2650'), Decimal('2650')))
        self.assertEqual(Stock.objects.get(product=product).quantity, 0)

    def test_placeholders_are_skipped_but_can_be_forced(self):
        rows = [make_row('Новый продукт', '1', 0, 0), make_row('Худи', '2')]

        report = self.run_import(rows)
        self.assertEqual((report.created, len(report.skipped_placeholders)), (1, 1))

        forced = self.run_import(rows, include_placeholders=True)
        self.assertEqual(forced.created, 1)  # «Худи» уже есть, заготовка загрузилась

    def test_unset_category_means_no_category_and_real_ones_are_created_once(self):
        report = self.run_import([
            make_row('А', '1', category='Незаданные'),
            make_row('Б', '2', category='Футболки'),
            make_row('В', '3', category='Футболки'),
        ])

        self.assertEqual(report.categories_created, ['Футболки'])
        self.assertEqual(Category.objects.filter(company=self.company, name='Футболки').count(), 1)
        self.assertFalse(Category.objects.filter(name='Незаданные').exists())
        self.assertIsNone(Product.objects.get(barcode='1').category)
        self.assertEqual(Product.objects.get(barcode='3').category.name, 'Футболки')

    def test_duplicate_names_get_barcode_tail(self):
        report = self.run_import([
            make_row('Кепка 750', '2110000000011'),
            make_row('Кепка 750', '2110000000028'),
        ])

        self.assertEqual(report.created, 2)
        self.assertEqual(len(report.renamed_duplicates), 1)
        names = set(Product.objects.filter(barcode__startswith='2110').values_list('name', flat=True))
        self.assertEqual(names, {'Кепка 750', 'Кепка 750 (0028)'})

    def test_name_clash_with_existing_catalog_product_is_renamed(self):
        existing = self.product.name

        report = self.run_import([make_row(existing, '2110000000099')])

        self.assertEqual(report.created, 1)
        self.assertTrue(Product.objects.filter(barcode='2110000000099', name=f'{existing} (0099)').exists())

    def test_rerun_is_idempotent(self):
        rows = [make_row('Куртка 5200', '2110000001735'), make_row('Куртка 5500', '2110000001728')]
        self.run_import(rows)
        before = Product.objects.count()

        again = self.run_import(rows)

        self.assertEqual((again.created, again.skipped_existing), (0, 2))
        self.assertEqual(Product.objects.count(), before)

    def test_update_existing_changes_prices_only_when_asked(self):
        self.run_import([make_row('Куртка', '555', 100, 200)])

        self.run_import([make_row('Куртка', '555', 150, 300)])
        self.assertEqual(Product.objects.get(barcode='555').selling_price, Decimal('200'))

        report = self.run_import([make_row('Куртка', '555', 150, 300)], update_existing=True)
        self.assertEqual(report.updated, 1)
        self.assertEqual(Product.objects.get(barcode='555').selling_price, Decimal('300'))

    def test_same_barcode_twice_in_file_is_an_error_for_second_row(self):
        report = self.run_import([make_row('А', '9'), make_row('Б', '9')])

        self.assertEqual(report.created, 1)
        self.assertEqual(len(report.errors), 1)

    def test_zero_price_product_is_loaded_and_reported(self):
        report = self.run_import([make_row('Подарок', '10', 0, 0)])

        self.assertEqual(report.created, 1)
        self.assertEqual(len(report.zero_price), 1)

    def test_dry_run_writes_nothing_but_reports_the_same(self):
        rows = [make_row('А', '1', category='Обувь'), make_row('Б', '2')]

        report = self.run_import(rows, dry_run=True)

        self.assertEqual(report.created, 2)
        self.assertFalse(Product.objects.filter(barcode__in=['1', '2']).exists())
        self.assertFalse(Category.objects.filter(name='Обувь').exists())

    def test_foreign_company_warehouse_is_rejected(self):
        other = Company.objects.create(name='Чужая')
        foreign = Warehouse.objects.create(name='Чужой', company=other, created_by=self.manager)

        with self.assertRaises(ImportFileError):
            import_products([], company=self.company, warehouse=foreign)

    def test_unit_mapping_and_unknown_unit_falls_back_to_pieces(self):
        self.run_import([make_row('Кг', '1', unit='кг'), make_row('Что-то', '2', unit='коробка')])

        self.assertEqual(Product.objects.get(barcode='1').unit, 'kg')
        self.assertEqual(Product.objects.get(barcode='2').unit, 'pcs')

    def test_import_is_atomic(self):
        long_barcode_rows = [make_row('Нормальный', '1'), make_row('Плохой', 'x' * 101)]
        parsed, errors = read_rows(self.write_xlsx(long_barcode_rows))

        report = import_products(
            parsed, company=self.company, warehouse=self.warehouse, read_errors=errors,
        )

        self.assertEqual(report.created, 1)
        self.assertEqual(len(report.errors), 1)


class ImportCommandTests(XlsxMixin, TenantApiTestCase):
    def call(self, rows, *args, **kwargs):
        out = StringIO()
        call_command(
            'import_products_xlsx', self.write_xlsx(rows),
            '--company-id', str(self.company.id), '--warehouse-id', str(self.warehouse.id),
            *args, stdout=out, **kwargs,
        )
        return out.getvalue()

    def test_command_loads_products_and_prints_summary(self):
        output = self.call([make_row('Футболка 1450', '2110000000851', 780, 1450)])

        self.assertIn('ЗАГРУЖЕНО', output)
        self.assertIn('создано товаров:           1', output)
        self.assertTrue(Product.objects.filter(barcode='2110000000851').exists())

    def test_command_dry_run_does_not_write(self):
        output = self.call([make_row('Футболка', '1')], '--dry-run')

        self.assertIn('ПРОВЕРКА', output)
        self.assertFalse(Product.objects.filter(barcode='1').exists())

    def test_command_requires_company_when_ambiguous(self):
        Company.objects.create(name='Вторая')

        with self.assertRaises(CommandError):
            call_command('import_products_xlsx', self.write_xlsx([]), stdout=StringIO())

    def test_command_rejects_unknown_company_and_warehouse(self):
        path = self.write_xlsx([make_row('А', '1')])

        with self.assertRaises(CommandError):
            call_command('import_products_xlsx', path, '--company-id', '99999', stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command(
                'import_products_xlsx', path, '--company-id', str(self.company.id),
                '--warehouse-id', '99999', stdout=StringIO(),
            )

    def test_command_reports_broken_file_as_command_error(self):
        path = self.write_xlsx([['a']], header=['Не те', 'колонки'])

        with self.assertRaises(CommandError):
            call_command(
                'import_products_xlsx', path, '--company-id', str(self.company.id),
                '--warehouse-id', str(self.warehouse.id), stdout=StringIO(),
            )
