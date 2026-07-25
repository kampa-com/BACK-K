from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Supplier
from products.barcode_lookup import BarcodeInfo, _og_image
from products.models import BarcodeCache, Product, ProductPackage
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleItem
from warehouses.models import Stock, StockMovement, Warehouse
from utils.testing import assign_company


class OgImageTests(SimpleTestCase):
    """Извлечение фото товара из og:image с отсевом заглушек."""

    def _page(self, url):
        return f'<meta property="og:image" content="{url}">'

    def test_real_raster_photo_is_taken(self):
        self.assertEqual(
            _og_image(self._page('https://cdn.example/photo/cola.jpg')),
            'https://cdn.example/photo/cola.jpg',
        )

    def test_nofoto_placeholder_is_rejected(self):
        self.assertEqual(_og_image(self._page('https://ean13.info/img/nofoto.svg')), '')

    def test_svg_and_named_placeholders_are_rejected(self):
        for url in [
            'https://site/img/icon.svg',
            'https://site/no-photo.png',
            'https://site/assets/placeholder.jpg',
            '/relative/path.jpg',
            'data:image/gif;base64,AAAA',
        ]:
            self.assertEqual(_og_image(self._page(url)), '', url)

    def test_missing_meta_returns_empty(self):
        self.assertEqual(_og_image('<html><body>no meta</body></html>'), '')


class LookupExternalMergeTests(SimpleTestCase):
    """Имя берётся у первой базы, фото добирается у следующей, если у первой нет."""

    class _FakeProvider:
        enabled = True

        def __init__(self, name, info):
            self.name = name
            self._info = info

        def lookup(self, barcode):
            return self._info

    def _run(self, providers):
        from products import barcode_lookup

        with patch.object(barcode_lookup, 'PROVIDERS', providers):
            return barcode_lookup.lookup_external('4600000000000')

    def test_photo_backfilled_from_later_provider(self):
        first = self._FakeProvider('names.ru', BarcodeInfo(barcode='x', name='Салфетки Ак Ак'))
        second = self._FakeProvider(
            'photos.com',
            BarcodeInfo(barcode='x', name='Napkins', image_url='https://img/np.jpg'),
        )
        result = self._run([first, second])
        # Имя — от первой базы, фото — от второй.
        self.assertEqual(result.name, 'Салфетки Ак Ак')
        self.assertEqual(result.image_url, 'https://img/np.jpg')

    def test_first_provider_with_photo_wins_and_stops(self):
        first = self._FakeProvider(
            'photos.com',
            BarcodeInfo(barcode='x', name='Coca Cola', image_url='https://img/cola.jpg'),
        )
        second = self._FakeProvider('names.ru', BarcodeInfo(barcode='x', name='Другое имя'))
        result = self._run([first, second])
        self.assertEqual(result.name, 'Coca Cola')
        self.assertEqual(result.image_url, 'https://img/cola.jpg')

    def test_no_provider_matches_returns_none(self):
        result = self._run([self._FakeProvider('a', None), self._FakeProvider('b', None)])
        self.assertIsNone(result)


class ProductPackageApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='products-manager@example.com',
            password='testpass123',
            first_name='Products',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Products',
            legal_name='Kampa Products LLC',
            inn='121212121',
            address='Bishkek',
            phone='+996555101010',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.warehouse = Warehouse.objects.create(
            name='Products Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.manager)
        self.supplier = Supplier.objects.create(
            name='Products Supplier',
            company=self.company,
            phone='+996555303030',
            created_by=self.manager,
        )

    def test_product_can_be_created_with_packages(self):
        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Boxed Product',
                'sku': 'BOX-1',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '10.00',
                'selling_price': '15.00',
                'packages': [
                    {
                        'name': 'РљРѕСЂРѕР±РєР°',
                        'code': 'box',
                        'units_count': '12.00',
                        'purchase_price': '100.00',
                        'selling_price': '150.00',
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data['packages']), 1)
        self.assertEqual(response.data['packages'][0]['name'], 'РљРѕСЂРѕР±РєР°')
        self.assertEqual(Decimal(response.data['packages'][0]['units_count']), Decimal('12.00'))

    def test_duplicate_name_is_rejected_with_400_not_500(self):
        payload = {
            'name': 'Уникальный товар',
            'sku': 'UNQ-1',
            'warehouse': self.warehouse.id,
            'unit': 'pcs',
            'purchase_price': '10.00',
            'selling_price': '15.00',
        }
        first = self.client.post('/api/v1/products/', payload, format='json')
        self.assertEqual(first.status_code, 201)

        # Второй товар с тем же названием в той же компании — понятная ошибка формы,
        # а не 500 IntegrityError с HTML-страницей.
        second = self.client.post(
            '/api/v1/products/', {**payload, 'sku': 'UNQ-2'}, format='json'
        )
        self.assertEqual(second.status_code, 400)
        self.assertIn('name', second.data)
        self.assertEqual(Product.objects.filter(name='Уникальный товар').count(), 1)

    def test_creating_with_archived_name_revives_it(self):
        archived = Product.objects.create(
            name='Архивный товар',
            sku='ARCH-1',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('1.00'),
            selling_price=Decimal('2.00'),
            created_by=self.manager,
            is_active=False,
        )

        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Архивный товар',
                'sku': 'ARCH-NEW',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '10.00',
                'selling_price': '20.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        archived.refresh_from_db()
        # Тот же товар возрождён, а не создан дубль.
        self.assertEqual(response.data['id'], archived.id)
        self.assertTrue(archived.is_active)
        self.assertEqual(archived.selling_price, Decimal('20.00'))
        self.assertEqual(Product.objects.filter(name='Архивный товар').count(), 1)

    def test_initial_quantity_sets_stock_and_movement(self):
        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Товар с остатком',
                'sku': 'INIT-1',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '10.00',
                'selling_price': '15.00',
                'initial_quantity': '25',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        product = Product.objects.get(id=response.data['id'])
        stock = Stock.objects.get(product=product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('25.00'))

        movement = StockMovement.objects.get(product=product, reference_type='initial_stock')
        self.assertEqual(movement.movement_type, 'in')
        self.assertEqual(movement.quantity, Decimal('25.00'))

    def test_product_creation_creates_stock_row_for_selected_warehouse(self):
        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Warehouse Bound Product',
                'sku': 'WH-1',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '11.00',
                'selling_price': '17.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        product = Product.objects.get(id=response.data['id'])
        stock = Stock.objects.get(product=product, warehouse=self.warehouse)

        self.assertEqual(product.warehouse_id, self.warehouse.id)
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertEqual(stock.reserved, Decimal('0.00'))

    def test_product_update_keeps_existing_package_record(self):
        product = Product.objects.create(
            name='Editable Product',
            sku='EDIT-1',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('11.00'),
            selling_price=Decimal('17.00'),
            created_by=self.manager,
        )
        package = ProductPackage.objects.create(
            product=product,
            name='Box',
            code='box',
            units_count=Decimal('12.00'),
            purchase_price=Decimal('100.00'),
            selling_price=Decimal('150.00'),
        )

        response = self.client.patch(
            f'/api/v1/products/{product.id}/',
            {
                'name': 'Editable Product Renamed',
                'packages': [
                    {
                        'id': package.id,
                        'name': 'Big Box',
                        'code': 'box',
                        'units_count': '12.00',
                        'purchase_price': '100.00',
                        'selling_price': '150.00',
                        'is_active': True,
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        product.refresh_from_db()
        package.refresh_from_db()
        self.assertEqual(product.name, 'Editable Product Renamed')
        self.assertEqual(package.name, 'Big Box')
        self.assertEqual(product.packages.count(), 1)

    def test_product_update_without_package_id_updates_existing_package_by_name(self):
        product = Product.objects.create(
            name='Editable Product Without Package Id',
            sku='EDIT-2',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('11.00'),
            selling_price=Decimal('17.00'),
            created_by=self.manager,
        )
        package = ProductPackage.objects.create(
            product=product,
            name='Box',
            code='box',
            units_count=Decimal('12.00'),
            purchase_price=Decimal('100.00'),
            selling_price=Decimal('150.00'),
        )

        response = self.client.patch(
            f'/api/v1/products/{product.id}/',
            {
                'packages': [
                    {
                        'name': 'Box',
                        'code': 'new-box-code',
                        'units_count': '12.00',
                        'purchase_price': '110.00',
                        'selling_price': '160.00',
                        'is_active': True,
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        package.refresh_from_db()
        self.assertEqual(package.id, product.packages.get().id)
        self.assertEqual(package.code, 'new-box-code')
        self.assertEqual(package.purchase_price, Decimal('110.00'))
        self.assertEqual(product.packages.count(), 1)

    def test_product_delete_deactivates_product_when_it_is_used_in_documents(self):
        product = Product.objects.create(
            name='Busy Product',
            sku='BUSY-1',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('11.00'),
            selling_price=Decimal('17.00'),
            created_by=self.manager,
        )
        package = ProductPackage.objects.create(
            product=product,
            name='Busy Box',
            code='busy-box',
            units_count=Decimal('12.00'),
            purchase_price=Decimal('100.00'),
            selling_price=Decimal('150.00'),
        )
        sale = Sale.objects.create(
            number='S-PROD-001',
            date='2026-06-13',
            company=self.company,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        SaleItem.objects.create(
            sale=sale,
            product=product,
            quantity=Decimal('1.00'),
            price=Decimal('17.00'),
        )
        purchase = Purchase.objects.create(
            number='P-PROD-001',
            date='2026-06-13',
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        PurchaseItem.objects.create(
            purchase=purchase,
            product=product,
            quantity=Decimal('1.00'),
            price=Decimal('11.00'),
        )

        response = self.client.delete(f'/api/v1/products/{product.id}/')

        self.assertEqual(response.status_code, 204)
        product.refresh_from_db()
        package.refresh_from_db()
        self.assertFalse(product.is_active)
        self.assertFalse(package.is_active)

    def test_products_list_hides_inactive_by_default(self):
        active_product = Product.objects.create(
            name='Active Product',
            sku='ACTIVE-1',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('11.00'),
            selling_price=Decimal('17.00'),
            created_by=self.manager,
            is_active=True,
        )
        Product.objects.create(
            name='Inactive Product',
            sku='INACTIVE-1',
            warehouse=self.warehouse,
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('11.00'),
            selling_price=Decimal('17.00'),
            created_by=self.manager,
            is_active=False,
        )

        response = self.client.get('/api/v1/products/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], active_product.id)


class BarcodeLookupApiTests(APITestCase):
    """Scanning flow: catalog -> local cache -> external barcode databases.

    The external databases are patched out, so the tests never touch the network.
    """

    BARCODE = '5449000000996'

    def setUp(self):
        self.manager = User.objects.create_user(
            email='barcode-manager@example.com',
            password='testpass123',
            first_name='Barcode',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Barcode',
            legal_name='Kampa Barcode LLC',
            inn='131313131',
            address='Bishkek',
            phone='+996555111111',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.warehouse = Warehouse.objects.create(
            name='Barcode Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.manager)

    def _product(self, barcode=None):
        return Product.objects.create(
            name='Кока-Кола 0.33',
            sku='DRK-1',
            barcode=barcode or self.BARCODE,
            company=self.company,
            purchase_price=Decimal('45'),
            selling_price=Decimal('65'),
            created_by=self.manager,
        )

    def test_known_barcode_does_not_hit_external_databases(self):
        self._product()

        with patch('products.views.lookup_with_cache') as external:
            response = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.BARCODE})
            external.assert_not_called()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['matched'], 'product')

    @patch('products.barcode_lookup.lookup_external')
    def test_unknown_barcode_returns_external_name_and_caches_it(self, external):
        external.return_value = BarcodeInfo(
            barcode=self.BARCODE,
            name='Напиток Кока-Кола 0.33л',
            source='ean13.info',
        )

        response = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.BARCODE})

        # The 404 contract is preserved, the external hint is extra.
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['external']['name'], 'Напиток Кока-Кола 0.33л')
        self.assertEqual(response.data['external']['source'], 'ean13.info')
        self.assertFalse(response.data['external']['cached'])
        self.assertTrue(BarcodeCache.objects.filter(barcode=self.BARCODE).exists())

        # The second scan is served from the cache — the network is hit only once.
        again = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.BARCODE})
        self.assertTrue(again.data['external']['cached'])
        self.assertEqual(external.call_count, 1)

    @patch('products.barcode_lookup.lookup_external', return_value=None)
    def test_external_outage_keeps_the_old_404(self, external):
        response = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.BARCODE})

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.data['external'])
        self.assertIn('detail', response.data)

    def test_receiving_known_barcode_only_needs_quantity(self):
        product = self._product()

        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {'barcode': self.BARCODE, 'warehouse': self.warehouse.id, 'quantity': '12'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['created'])

        stock = Stock.objects.get(product=product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('12.00'))

        movement = StockMovement.objects.get(product=product, reference_type='barcode_scan')
        self.assertEqual(movement.movement_type, 'in')
        self.assertEqual(movement.quantity, Decimal('12.00'))

    @patch('products.barcode_lookup.lookup_external')
    def test_receiving_new_barcode_creates_product_from_external_name(self, external):
        external.return_value = BarcodeInfo(
            barcode=self.BARCODE,
            name='Напиток Кока-Кола 0.33л',
            source='ean-search.org',
        )

        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {
                'barcode': self.BARCODE,
                'warehouse': self.warehouse.id,
                'quantity': '6',
                'purchase_price': '45',
                'selling_price': '65',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['created'])

        product = Product.objects.get(barcode=self.BARCODE)
        self.assertEqual(product.name, 'Напиток Кока-Кола 0.33л')
        self.assertEqual(product.sku, 'EAN-00000996')

        stock = Stock.objects.get(product=product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('6.00'))

    @patch('products.barcode_lookup.lookup_external')
    def test_external_photo_is_exposed_and_saved(self, external):
        """Фото из внешней базы попадает в подсказку скана и на карточку товара."""
        external.return_value = BarcodeInfo(
            barcode=self.BARCODE,
            name='Напиток Кока-Кола 0.33л',
            image_url='https://img.example/cola.jpg',
            source='ean13.info',
        )

        # by-barcode отдаёт ссылку на фото в external, чтобы фронт показал превью.
        preview = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.BARCODE})
        self.assertEqual(preview.status_code, 404)
        self.assertEqual(preview.data['external']['image_url'], 'https://img.example/cola.jpg')

        # Приёмка нового товара сохраняет это фото на карточке.
        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {
                'barcode': self.BARCODE,
                'warehouse': self.warehouse.id,
                'quantity': '6',
                'purchase_price': '45',
                'selling_price': '65',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201)
        product = Product.objects.get(barcode=self.BARCODE)
        self.assertEqual(product.image_url, 'https://img.example/cola.jpg')
        self.assertEqual(response.data['product']['image_url'], 'https://img.example/cola.jpg')

    @patch('products.barcode_lookup.lookup_external')
    def test_receiving_revives_archived_product_by_name(self, external):
        """Скан штрих-кода товара, ранее удалённого, возрождает его, а не падает 500."""
        archived = Product.objects.create(
            name='Архивный напиток',
            sku='ARCH-DRK',
            barcode='0000000000000',
            company=self.company,
            purchase_price=Decimal('1.00'),
            selling_price=Decimal('2.00'),
            created_by=self.manager,
            is_active=False,
        )
        external.return_value = BarcodeInfo(
            barcode=self.BARCODE, name='Архивный напиток', source='ean13.info'
        )

        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {
                'barcode': self.BARCODE,
                'warehouse': self.warehouse.id,
                'quantity': '5',
                'purchase_price': '45',
                'selling_price': '65',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        archived.refresh_from_db()
        self.assertTrue(archived.is_active)
        self.assertEqual(archived.barcode, self.BARCODE)
        self.assertEqual(Product.objects.filter(name='Архивный напиток').count(), 1)

    @patch('products.barcode_lookup.lookup_external', return_value=None)
    def test_new_product_without_prices_is_rejected(self, external):
        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {
                'barcode': '1111111111111',
                'warehouse': self.warehouse.id,
                'quantity': '3',
                'name': 'Товар вручную',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Product.objects.filter(barcode='1111111111111').count(), 0)

    def test_package_barcode_receives_base_units(self):
        product = self._product(barcode='0000000000001')
        ProductPackage.objects.create(
            product=product,
            name='Коробка 12 шт',
            barcode=self.BARCODE,
            units_count=Decimal('12'),
        )

        response = self.client.post(
            '/api/v1/products/barcode-receive/',
            {'barcode': self.BARCODE, 'warehouse': self.warehouse.id, 'quantity': '2'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        stock = Stock.objects.get(product=product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('24.00'))  # 2 коробки x 12
