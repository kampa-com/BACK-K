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


STOCK_HEADER = [
    'Название товара', 'Категория', 'Подкатегория', 'Штрихкод', 'Доп. штрихкоды', 'Кол-во', 'Ед. изм',
    'Продажная цена', 'Сумма по продаваемой', 'Закупочная цена', 'Сумма по закупочной',
]


def stock_row(name, barcode, quantity, selling=200, purchase=100, category='Футболки'):
    return [name, category, None, barcode, None, quantity, 'шт', selling, selling * quantity, purchase, purchase * quantity]


class WarehouseStockExportTests(XlsxMixin, TenantApiTestCase):
    """Выгрузка остатков склада UMAG: другие названия колонок и количество."""

    def import_stock(self, rows, **kwargs):
        parsed, errors = read_rows(self.write_xlsx(rows, header=STOCK_HEADER))
        return import_products(parsed, company=self.company, warehouse=self.warehouse, read_errors=errors, **kwargs)

    def test_umag_stock_headers_are_recognized(self):
        rows, errors = read_rows(self.write_xlsx([stock_row('Футболка', '2110000000001', 5, 1450, 780)], header=STOCK_HEADER))

        self.assertEqual(errors, [])
        row = rows[0]
        self.assertEqual((row.selling_price, row.purchase_price, row.quantity), (Decimal('1450.00'), Decimal('780.00'), Decimal('5.00')))
        self.assertEqual(row.category, 'Футболки')

    def test_quantity_becomes_stock_and_incoming_movement(self):
        from warehouses.models import StockMovement

        report = self.import_stock([stock_row('Куртка', '2110000000002', 7)], created_by=self.manager)

        self.assertEqual((report.created, report.products_with_stock, report.stock_total), (1, 1, Decimal('7.00')))
        product = Product.objects.get(barcode='2110000000002')
        self.assertEqual(Stock.objects.get(product=product, warehouse=self.warehouse).quantity, Decimal('7.00'))
        movement = StockMovement.objects.get(product=product)
        self.assertEqual((movement.movement_type, movement.quantity, movement.created_by_id), ('in', Decimal('7.00'), self.manager.id))

    def test_zero_quantity_makes_empty_stock_row_without_movement(self):
        from warehouses.models import StockMovement

        self.import_stock([stock_row('Шапка', '2110000000003', 0)])

        product = Product.objects.get(barcode='2110000000003')
        self.assertEqual(Stock.objects.get(product=product).quantity, 0)
        self.assertFalse(StockMovement.objects.filter(product=product).exists())

    def test_fractional_quantity_is_kept(self):
        self.import_stock([stock_row('Ткань', '2110000000004', Decimal('2.5'))])

        self.assertEqual(Stock.objects.get(product__barcode='2110000000004').quantity, Decimal('2.50'))

    def test_garbage_quantity_is_row_error_not_fatal(self):
        report = self.import_stock([
            stock_row('Хорошая', '1', 3),
            ['Мусор', None, None, '3', None, 'abc', 'шт', 100, 0, 50, 0],
            ['NaN', None, None, '4', None, 'NaN', 'шт', 100, 0, 50, 0],
            ['Огромное', None, None, '5', None, 10 ** 15, 'шт', 100, 0, 50, 0],
        ])

        self.assertEqual(report.created, 1)
        self.assertEqual(len(report.errors), 3)
        self.assertFalse(Product.objects.filter(barcode__in=['3', '4', '5']).exists())

    def test_negative_quantity_is_loaded_as_negative_stock_like_in_excel(self):
        from warehouses.models import StockMovement

        report = self.import_stock(
            [stock_row('Кепка', '2110000000752', -1), stock_row('Штаны', '2110000000103', -2)],
            created_by=self.manager,
        )

        self.assertEqual((report.created, report.negative_stock, report.stock_total), (2, 2, Decimal('-3.00')))
        self.assertEqual(report.errors, [])
        stock = Stock.objects.get(product__barcode='2110000000752')
        self.assertEqual(stock.quantity, Decimal('-1.00'))
        movement = StockMovement.objects.get(product__barcode='2110000000752')
        self.assertEqual((movement.movement_type, movement.quantity), ('adjustment', Decimal('1.00')))
        self.assertIn('Стало: qty=-1.00', movement.note)

    def test_negative_stock_history_can_be_parsed_back(self):
        from warehouses.history import parse_adjustment_note
        from warehouses.models import StockMovement

        self.import_stock([stock_row('Кепка', '2110000000752', -4)])

        parsed = parse_adjustment_note(StockMovement.objects.get().note)
        self.assertEqual((parsed['old_qty'], parsed['new_qty']), (Decimal('0.00'), Decimal('-4.00')))

    def test_mixed_positive_and_negative_net_total(self):
        report = self.import_stock([stock_row('А', '1', 10), stock_row('Б', '2', -3)])

        self.assertEqual((report.products_with_stock, report.negative_stock, report.stock_total), (2, 1, Decimal('7.00')))

    def test_existing_product_stock_is_not_doubled_on_rerun(self):
        self.import_stock([stock_row('Куртка', '2110000000005', 4)])

        again = self.import_stock([stock_row('Куртка', '2110000000005', 4)])

        self.assertEqual((again.created, again.skipped_existing), (0, 1))
        self.assertEqual(Stock.objects.get(product__barcode='2110000000005').quantity, Decimal('4.00'))

    def test_placeholder_with_quantity_is_not_skipped(self):
        report = self.import_stock([stock_row('Новый продукт', '9', 2, selling=0, purchase=0)])

        self.assertEqual((report.created, len(report.skipped_placeholders)), (1, 0))

    def test_dry_run_reports_stock_but_writes_nothing(self):
        report = self.import_stock([stock_row('Куртка', '6', 9)], dry_run=True)

        self.assertEqual((report.products_with_stock, report.stock_total), (1, Decimal('9.00')))
        self.assertFalse(Product.objects.filter(barcode='6').exists())
        self.assertFalse(Stock.objects.filter(product__barcode='6').exists())

    def test_export_roundtrip_keeps_quantities_for_new_company(self):
        # Файл из «Экспорта» (колонка «Остаток») можно загрузить в другой склад — с остатками.
        self.import_stock([stock_row('Куртка', '2110000000007', 6)])
        from products.importers import export_products_xlsx

        path = self.write_xlsx([])
        with open(path, 'wb') as handle:
            handle.write(export_products_xlsx(Product.objects.filter(barcode='2110000000007')))
        other = Company.objects.create(name='Вторая компания')
        other_wh = Warehouse.objects.create(name='Склад 2', company=other, created_by=self.manager)

        rows, errors = read_rows(path)
        report = import_products(rows, company=other, warehouse=other_wh, read_errors=errors)

        self.assertEqual((report.created, report.stock_total), (1, Decimal('6.00')))
        self.assertEqual(Stock.objects.get(product__company=other).quantity, Decimal('6.00'))
