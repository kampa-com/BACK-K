"""Импорт/экспорт каталога через API: права, изоляция компаний, круговой обмен файлом."""
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile

from companies.models import Company
from products.models import Product
from products.test_import_xlsx import XlsxMixin, make_row
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, Warehouse

IMPORT = '/api/v1/products/import/'
EXPORT = '/api/v1/products/export/'
TEMPLATE = '/api/v1/products/import-template/'


class ImportExportApiTests(XlsxMixin, TenantApiTestCase):
    def upload(self, rows=None, path=None, **fields):
        with open(path or self.write_xlsx(rows or []), 'rb') as handle:
            payload = {'file': SimpleUploadedFile('p.xlsx', handle.read()), **fields}
        return self.client.post(IMPORT, payload, format='multipart')

    def open_xlsx(self, response):
        sheet = openpyxl.load_workbook(BytesIO(response.content)).worksheets[0]
        return list(sheet.iter_rows(values_only=True))

    def save_bytes(self, content):
        path = self.write_xlsx([])
        with open(path, 'wb') as handle:
            handle.write(content)
        return path

    # ---- импорт
    def test_manager_imports_file(self):
        self.auth(self.manager)

        response = self.upload([make_row('Футболка', '2110000000851', 780, 1450, category='Футболки')])

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data['created'], response.data['dry_run']), (1, False))
        self.assertEqual(response.data['categories_created'], ['Футболки'])
        product = Product.objects.get(barcode='2110000000851')
        self.assertEqual(product.company_id, self.company.id)
        self.assertEqual(product.created_by_id, self.manager.id)

    def test_dry_run_flag_writes_nothing(self):
        self.auth(self.manager)

        response = self.upload([make_row('Худи', '5')], dry_run='true')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data['created'], response.data['dry_run']), (1, True))
        self.assertFalse(Product.objects.filter(barcode='5').exists())

    def test_update_existing_flag(self):
        self.auth(self.manager)
        self.upload([make_row('Куртка', '7', 100, 200)])

        response = self.upload([make_row('Куртка', '7', 100, 999)], update_existing='true')

        self.assertEqual(response.data['updated'], 1)
        self.assertEqual(Product.objects.get(barcode='7').selling_price, Decimal('999'))

    def test_report_lists_duplicates_and_placeholders(self):
        self.auth(self.manager)

        response = self.upload([
            make_row('Новый продукт', '1', 0, 0), make_row('Кепка', '2'), make_row('Кепка', '3'),
        ])

        self.assertEqual(response.data['skipped_placeholders'], 1)
        self.assertEqual(response.data['renamed_duplicates'][0]['new'], 'Кепка (3)')

    def test_requires_file_xlsx_extension_and_size(self):
        self.auth(self.manager)

        self.assertEqual(self.client.post(IMPORT, {}, format='multipart').status_code, 400)
        csv_file = SimpleUploadedFile('a.csv', b'x')
        self.assertEqual(self.client.post(IMPORT, {'file': csv_file}, format='multipart').status_code, 400)
        big = SimpleUploadedFile('big.xlsx', b'0' * (5 * 1024 * 1024 + 1))
        self.assertEqual(self.client.post(IMPORT, {'file': big}, format='multipart').status_code, 400)

    def test_corrupted_xlsx_is_400_not_500(self):
        self.auth(self.manager)

        response = self.client.post(
            IMPORT, {'file': SimpleUploadedFile('a.xlsx', b'not a zip')}, format='multipart',
        )

        self.assertEqual(response.status_code, 400)

    def test_wrong_columns_is_400(self):
        self.auth(self.manager)

        response = self.upload(path=self.write_xlsx([['a', 'b']], header=['Что-то', 'Ещё']))

        self.assertEqual(response.status_code, 400)

    def test_warehouse_selection_rules(self):
        self.auth(self.manager)
        self.assertEqual(self.upload([make_row('А', '1')]).status_code, 200)  # склад один — берётся сам

        second = Warehouse.objects.create(name='Второй', company=self.company, created_by=self.manager)
        self.assertEqual(self.upload([make_row('Б', '2')]).status_code, 400)  # теперь неоднозначно
        self.assertEqual(self.upload([make_row('Б', '2')], warehouse=str(second.id)).status_code, 200)
        self.assertEqual(Product.objects.get(barcode='2').warehouse_id, second.id)

    def test_foreign_or_garbage_warehouse_rejected(self):
        other = Company.objects.create(name='Чужая')
        foreign = Warehouse.objects.create(name='Чужой', company=other, created_by=self.manager)
        self.auth(self.manager)

        for value in (str(foreign.id), 'abc', '-1', '999999', '1e5'):
            response = self.upload([make_row('А', '1')], warehouse=value)
            self.assertEqual(response.status_code, 400, value)
        self.assertFalse(Product.objects.filter(barcode='1').exists())

    def test_import_always_goes_to_own_company(self):
        other = Company.objects.create(name='Чужая')
        self.auth(self.manager)

        self.upload([make_row('А', '1')], company=str(other.id))

        self.assertEqual(Product.objects.get(barcode='1').company_id, self.company.id)

    def test_user_without_company_gets_400(self):
        self.manager.company = None
        self.manager.save(update_fields=['company'])
        self.auth(self.manager)

        self.assertEqual(self.upload([make_row('А', '1')]).status_code, 400)

    def test_other_roles_and_anonymous_are_blocked(self):
        for user in (self.cashier, self.agent, self.warehouse_worker, self.driver, self.employee):
            self.auth(user)
            self.assertEqual(self.upload([make_row('А', '1')]).status_code, 403, user.role)
            self.assertEqual(self.client.get(EXPORT).status_code, 403, user.role)
            self.assertEqual(self.client.get(TEMPLATE).status_code, 403, user.role)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(EXPORT).status_code, 401)
        self.assertFalse(Product.objects.filter(barcode='1').exists())

    # ---- экспорт и шаблон
    def test_export_contains_only_own_active_products_with_stock(self):
        other = Company.objects.create(name='Чужая')
        other_wh = Warehouse.objects.create(name='W', company=other, created_by=self.manager)
        Product.objects.create(name='ЧУЖОЙ ТОВАР', company=other, warehouse=other_wh, created_by=self.manager)
        hidden = Product.objects.create(
            name='Удалённый', company=self.company, warehouse=self.warehouse, is_active=False,
            created_by=self.manager,
        )
        Stock.objects.update_or_create(product=self.product, warehouse=self.warehouse, defaults={'quantity': 7})
        self.auth(self.manager)

        response = self.client.get(EXPORT)

        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])
        self.assertIn('attachment', response['Content-Disposition'])
        rows = self.open_xlsx(response)
        self.assertEqual(list(rows[0]), [
            'Название товара', 'Штрихкод', 'Артикул', 'Закуп. цена', 'Прод. цена', 'Ед. изм', 'Категория', 'Остаток',
        ])
        names = [row[0] for row in rows[1:]]
        self.assertIn(self.product.name, names)
        self.assertNotIn('ЧУЖОЙ ТОВАР', names)
        self.assertNotIn(hidden.name, names)
        self.assertEqual([row[7] for row in rows[1:] if row[0] == self.product.name], [7])

    def test_export_neutralizes_spreadsheet_formulas(self):
        Product.objects.create(
            name='=HYPERLINK("http://evil","x")', company=self.company, warehouse=self.warehouse,
            created_by=self.manager,
        )
        self.auth(self.manager)

        rows = self.open_xlsx(self.client.get(EXPORT))

        evil = [row[0] for row in rows[1:] if 'HYPERLINK' in row[0]][0]
        self.assertTrue(evil.startswith("'"))

    def test_export_then_import_is_a_noop(self):
        self.auth(self.manager)
        self.upload([make_row('Куртка', '2110000001735', 1500, 2500, category='Куртки')])
        before = Product.objects.count()
        path = self.save_bytes(self.client.get(EXPORT).content)

        response = self.upload(path=path)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['created'], 0)
        self.assertEqual(Product.objects.count(), before)

    def test_template_is_importable(self):
        self.auth(self.manager)
        path = self.save_bytes(self.client.get(TEMPLATE).content)

        response = self.upload(path=path)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['created'], 1)

    def test_super_admin_without_company_exports_everything(self):
        self.auth(self.super_admin)

        rows = self.open_xlsx(self.client.get(EXPORT))

        self.assertIn(self.product.name, [row[0] for row in rows[1:]])
