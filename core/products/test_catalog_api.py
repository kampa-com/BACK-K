"""Каталог: категории, товары, поиск по штрих-коду и права ролей."""
from decimal import Decimal

from django.test import override_settings

from products.models import Category, Product, ProductPackage
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, StockMovement, Warehouse


class CategoryApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.category = Category.objects.create(name='Напитки', company=self.company)
        self.child = Category.objects.create(
            name='Газированные', company=self.company, parent=self.category,
        )
        self.product.category = self.category
        self.product.save(update_fields=['category'])

    def test_manager_creates_category_in_own_company(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/categories/', {'name': 'Снеки'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Category.objects.get(id=response.data['id']).company_id, self.company.id)

    def test_user_without_company_cannot_create_category(self):
        self.manager.company = None
        self.manager.save(update_fields=['company'])
        self.auth(self.manager)

        response = self.client.post('/api/v1/categories/', {'name': 'Ничьи'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_cashier_reads_but_does_not_write(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/categories/').status_code, 200)
        self.assertEqual(
            self.client.post('/api/v1/categories/', {'name': 'Нельзя'}, format='json').status_code, 403
        )

    def test_agent_has_no_access_to_categories(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/categories/').status_code, 403)

    def test_children_action_with_filters(self):
        self.auth(self.manager)

        base = self.client.get(f'/api/v1/categories/{self.category.id}/children/')
        self.assertEqual(base.data['count'], 1)
        self.assertEqual(
            self.client.get(
                f'/api/v1/categories/{self.category.id}/children/?is_active=false'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/categories/{self.category.id}/children/?search=Газ'
            ).data['count'],
            1,
        )

    def test_products_action_hides_archived_by_default(self):
        self.auth(self.manager)

        base = self.client.get(f'/api/v1/categories/{self.category.id}/products/')
        self.assertEqual(base.data['count'], 1)

        self.product.is_active = False
        self.product.save(update_fields=['is_active'])

        archived = self.client.get(f'/api/v1/categories/{self.category.id}/products/')
        self.assertEqual(archived.status_code, 200, archived.data)
        self.assertEqual(archived.data['count'], 0)
        self.assertEqual(
            self.client.get(
                f'/api/v1/categories/{self.category.id}/products/?is_active=false'
            ).data['count'],
            1,
        )

    def test_products_action_filters_by_warehouse(self):
        other_warehouse = Warehouse.objects.create(name='Second', company=self.company)
        self.auth(self.manager)

        self.assertEqual(
            self.client.get(
                f'/api/v1/categories/{self.category.id}/products/?warehouse={self.warehouse.id}'
            ).data['count'],
            1,
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/categories/{self.category.id}/products/?warehouse={other_warehouse.id}'
            ).data['count'],
            0,
        )

    def test_foreign_category_is_invisible(self):
        other_company, _ = self.other_tenant()
        foreign = Category.objects.create(name='Чужая', company=other_company)
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/categories/{foreign.id}/').status_code, 404)


class ProductApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('2.00'),
        )

    def test_manager_creates_product(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/products/', {
            'name': 'Новый товар', 'sku': 'NEW-1', 'unit': 'pcs',
            'warehouse': self.warehouse.id, 'selling_price': '15.00',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_create_rejects_duplicate_name_in_company(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/products/', {
            'name': self.product.name, 'sku': 'DUP-1', 'unit': 'pcs',
            'warehouse': self.warehouse.id, 'selling_price': '15.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_create_rejects_warehouse_of_another_company(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        self.auth(self.manager)

        response = self.client.post('/api/v1/products/', {
            'name': 'Чужой склад', 'sku': 'FW-1', 'unit': 'pcs',
            'warehouse': foreign_warehouse.id, 'selling_price': '15.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_create_requires_warehouse(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/products/', {
            'name': 'Без склада', 'sku': 'NW-1', 'unit': 'pcs', 'selling_price': '15.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_user_without_company_cannot_create_product(self):
        self.manager.company = None
        self.manager.save(update_fields=['company'])
        self.auth(self.manager)

        response = self.client.post('/api/v1/products/', {
            'name': 'Ничей', 'sku': 'X-1', 'unit': 'pcs',
            'warehouse': self.warehouse.id, 'selling_price': '1.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_destroy_archives_product_and_its_packages(self):
        package = ProductPackage.objects.create(
            product=self.product, name='Коробка', units_count=Decimal('6.00'),
        )
        self.auth(self.manager)

        first = self.client.delete(f'/api/v1/products/{self.product.id}/')
        # Архивный товар из выборки уходит, поэтому повторное удаление — уже 404.
        second = self.client.delete(f'/api/v1/products/{self.product.id}/')

        self.assertEqual(first.status_code, 204)
        self.assertEqual(second.status_code, 404)
        self.product.refresh_from_db()
        package.refresh_from_db()
        self.assertFalse(self.product.is_active)
        self.assertFalse(package.is_active)

    def test_low_stock_action(self):
        self.auth(self.manager)

        response = self.client.get('/api/v1/products/low_stock/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [self.product.id])

    def test_low_stock_supports_filters(self):
        other_warehouse = Warehouse.objects.create(name='Second', company=self.company)
        self.auth(self.manager)

        self.assertEqual(
            self.client.get(
                f'/api/v1/products/low_stock/?warehouse={other_warehouse.id}'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get('/api/v1/products/low_stock/?search=Test').data['count'], 1
        )

    def test_low_stock_ignores_products_above_minimum(self):
        self.stock.quantity = Decimal('99.00')
        self.stock.save(update_fields=['quantity'])
        self.auth(self.manager)

        self.assertEqual(self.client.get('/api/v1/products/low_stock/').data['count'], 0)

    def test_agent_reads_but_does_not_write_products(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/products/').status_code, 200)
        self.assertEqual(
            self.client.patch(
                f'/api/v1/products/{self.product.id}/', {'name': 'Правка'}, format='json'
            ).status_code,
            403,
        )

    def test_foreign_product_is_invisible(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        foreign = Product.objects.create(
            name='Чужой', sku='F-2', unit='pcs', company=other_company,
            warehouse=foreign_warehouse, selling_price=Decimal('1.00'),
        )
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/products/{foreign.id}/').status_code, 404)


# Разбор ответов внешних баз проверяется в test_barcode_lookup; здесь важен только
# сам приём товара, а живые HTTP-запросы делали бы тесты медленными и флаки.
@override_settings(BARCODE_LOOKUP_ENABLED=False)
class ProductBarcodeApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('10.00'),
        )
        self.package = ProductPackage.objects.create(
            product=self.product, name='Коробка', barcode='4600000000024',
            units_count=Decimal('6.00'),
        )
        self.auth(self.manager)

    def test_by_barcode_requires_barcode(self):
        response = self.client.get('/api/v1/products/by-barcode/')

        self.assertEqual(response.status_code, 400)
        self.assertIn('barcode', response.data)

    def test_by_barcode_finds_product(self):
        response = self.client.get(f'/api/v1/products/by-barcode/?barcode={self.product.barcode}')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['matched'], 'product')
        self.assertEqual(response.data['id'], self.product.id)
        self.assertEqual(len(response.data['stock_by_warehouse']), 1)

    def test_by_barcode_finds_package(self):
        response = self.client.get(f'/api/v1/products/by-barcode/?barcode={self.package.barcode}')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['matched'], 'package')
        self.assertEqual(response.data['matched_package']['id'], self.package.id)

    def test_by_barcode_narrows_stock_to_one_warehouse(self):
        other_warehouse = Warehouse.objects.create(name='Second', company=self.company)

        response = self.client.get(
            f'/api/v1/products/by-barcode/?barcode={self.product.barcode}'
            f'&warehouse={other_warehouse.id}'
        )

        self.assertEqual(response.data['stock_by_warehouse'], [])

    def test_barcode_receive_adds_stock_to_known_product(self):
        response = self.client.post('/api/v1/products/barcode-receive/', {
            'barcode': self.product.barcode,
            'warehouse': self.warehouse.id,
            'quantity': '5.00',
            'note': 'машина пришла',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data['created'])
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('15.00'))
        movement = StockMovement.objects.get(reference_type='barcode_scan')
        self.assertEqual(movement.movement_type, 'in')
        self.assertIn('машина пришла', movement.note)

    def test_barcode_receive_converts_package_units(self):
        response = self.client.post('/api/v1/products/barcode-receive/', {
            'barcode': self.package.barcode,
            'warehouse': self.warehouse.id,
            'quantity': '2.00',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('22.00'))

    def test_barcode_receive_creates_new_product_card(self):
        response = self.client.post('/api/v1/products/barcode-receive/', {
            'barcode': '4600000000031',
            'warehouse': self.warehouse.id,
            'quantity': '3.00',
            'name': 'Сок мультифрукт',
            'purchase_price': '20.00',
            'selling_price': '35.00',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['created'])
        product = Product.objects.get(barcode='4600000000031')
        self.assertEqual(product.company_id, self.company.id)
        self.assertTrue(product.sku.startswith('EAN-'))
        self.assertEqual(Stock.objects.get(product=product).quantity, Decimal('3.00'))

    def test_barcode_receive_revives_archived_product_with_same_name(self):
        archived = Product.objects.create(
            name='Сок вишнёвый', sku='ARCH-1', unit='pcs', company=self.company,
            warehouse=self.warehouse, selling_price=Decimal('1.00'), is_active=False,
        )

        response = self.client.post('/api/v1/products/barcode-receive/', {
            'barcode': '4600000000048',
            'warehouse': self.warehouse.id,
            'quantity': '1.00',
            'name': 'Сок вишнёвый',
            'purchase_price': '10.00',
            'selling_price': '20.00',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        archived.refresh_from_db()
        self.assertTrue(archived.is_active)
        self.assertEqual(archived.barcode, '4600000000048')
        self.assertEqual(Product.objects.filter(name='Сок вишнёвый').count(), 1)

    def test_barcode_receive_validates_payload(self):
        cases = [
            {'warehouse': self.warehouse.id, 'quantity': '1.00'},
            {'barcode': self.product.barcode, 'quantity': '1.00'},
            {'barcode': self.product.barcode, 'warehouse': self.warehouse.id, 'quantity': '0'},
            {'barcode': '4600000000055', 'warehouse': self.warehouse.id, 'quantity': '1.00'},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                response = self.client.post(
                    '/api/v1/products/barcode-receive/', payload, format='json'
                )
                self.assertEqual(response.status_code, 400)

    def test_sku_generator_avoids_collisions(self):
        Product.objects.create(
            name='Занял SKU', sku='EAN-00000031', unit='pcs', company=self.company,
            warehouse=self.warehouse, selling_price=Decimal('1.00'),
        )

        response = self.client.post('/api/v1/products/barcode-receive/', {
            'barcode': '4600000000031',
            'warehouse': self.warehouse.id,
            'quantity': '1.00',
            'name': 'Второй с тем же хвостом',
            'purchase_price': '1.00',
            'selling_price': '2.00',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Product.objects.get(barcode='4600000000031').sku, 'EAN-00000031-2')
