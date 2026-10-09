"""Внутренние штрихкоды: генерация для товаров без своего кода и уникальность штрихкода."""
from unittest import mock

from companies.models import Company
from products.barcodes import (
    INTERNAL_PREFIX,
    ean13_check_digit,
    is_valid_ean13,
    next_internal_barcode,
)
from products.models import Product, ProductPackage
from utils.testing import TenantApiTestCase
from warehouses.models import Warehouse

GENERATE = '/api/v1/products/generate-barcode/'
PRODUCTS = '/api/v1/products/'


class Ean13Tests(TenantApiTestCase):
    def test_check_digit_known_values(self):
        self.assertEqual(ean13_check_digit('400638133393'), '1')
        self.assertEqual(ean13_check_digit('590123412345'), '7')
        # Коды из выгрузки UMAG — эталон формата.
        self.assertEqual(ean13_check_digit('211000000136'), '0')
        self.assertEqual(ean13_check_digit('211000000181'), '0')

    def test_check_digit_requires_twelve_digits(self):
        for bad in ('', '123', '1234567890123', 'abcdefghijkl'):
            with self.assertRaises(ValueError):
                ean13_check_digit(bad)

    def test_is_valid_ean13(self):
        self.assertTrue(is_valid_ean13('2110000001360'))
        self.assertFalse(is_valid_ean13('2110000001361'))
        for bad in ('', None, '123', 'abcdefghijklm', '21100000013600'):
            self.assertFalse(is_valid_ean13(bad))


class NextBarcodeTests(TenantApiTestCase):
    def make(self, barcode, name=None, **extra):
        return Product.objects.create(
            name=name or f'Товар {barcode}', barcode=barcode, company=self.company,
            warehouse=self.warehouse, created_by=self.manager, **extra,
        )

    def test_first_code_for_empty_company(self):
        code = next_internal_barcode(self.company)

        self.assertTrue(code.startswith(INTERNAL_PREFIX))
        self.assertTrue(is_valid_ean13(code))
        self.assertEqual(code, '2110000000011')

    def test_continues_after_the_largest_existing_code(self):
        self.make('2110000001810')
        self.make('2110000000615')

        code = next_internal_barcode(self.company)

        self.assertEqual(int(code[3:12]), 182)
        self.assertTrue(is_valid_ean13(code))

    def test_same_code_until_it_is_used(self):
        first = next_internal_barcode(self.company)
        self.assertEqual(next_internal_barcode(self.company), first)

        self.make(first)

        self.assertNotEqual(next_internal_barcode(self.company), first)

    def test_package_barcodes_are_taken_into_account(self):
        product = self.make('')
        ProductPackage.objects.create(
            product=product, name='Коробка', barcode='2110000000027', units_count=10,
        )

        self.assertEqual(int(next_internal_barcode(self.company)[3:12]), 3)

    def test_foreign_company_codes_are_ignored(self):
        other = Company.objects.create(name='Чужая')
        foreign_wh = Warehouse.objects.create(name='W', company=other, created_by=self.manager)
        Product.objects.create(
            name='Чужой', barcode='2119999999990', company=other, warehouse=foreign_wh,
            created_by=self.manager,
        )

        self.assertEqual(int(next_internal_barcode(self.company)[3:12]), 1)

    def test_garbage_codes_do_not_break_numbering(self):
        for index, code in enumerate(('211abc', '2110000000x00', '21100', '2119999999999999')):
            self.make(code, name=f'Мусор {index}')

        self.assertTrue(is_valid_ean13(next_internal_barcode(self.company)))

    def test_does_not_clash_with_weight_labels(self):
        code = next_internal_barcode(self.company)

        self.assertNotEqual(code[:2], '22')
        self.assertIsNone(Product.parse_weight_barcode(code, company=self.company)[0])

    def test_sequence_exhaustion_raises(self):
        self.make('2119999999994')

        with self.assertRaises(OverflowError):
            next_internal_barcode(self.company)


class GenerateBarcodeApiTests(TenantApiTestCase):
    def test_manager_gets_valid_code(self):
        self.auth(self.manager)

        response = self.client.post(GENERATE)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(is_valid_ean13(response.data['barcode']))

    def test_repeated_calls_return_the_same_code_until_used(self):
        self.auth(self.manager)
        first = self.client.post(GENERATE).data['barcode']

        self.assertEqual(self.client.post(GENERATE).data['barcode'], first)

        created = self.client.post(PRODUCTS, {
            'name': 'Футболка', 'warehouse': self.warehouse.id, 'selling_price': '1200',
            'barcode': first,
        }, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        self.assertNotEqual(self.client.post(GENERATE).data['barcode'], first)

    def test_generated_code_finds_the_product_on_the_cash_desk(self):
        self.auth(self.manager)
        code = self.client.post(GENERATE).data['barcode']
        self.client.post(PRODUCTS, {
            'name': 'Платье', 'warehouse': self.warehouse.id, 'selling_price': '3000', 'barcode': code,
        }, format='json')

        found = self.client.get('/api/v1/products/by-barcode/', {'barcode': code})

        self.assertEqual(found.status_code, 200, found.data)
        self.assertEqual(found.data['name'], 'Платье')

    def test_other_roles_and_anonymous_are_blocked(self):
        for user in (self.cashier, self.agent, self.warehouse_worker, self.driver, self.employee):
            self.auth(user)
            self.assertEqual(self.client.post(GENERATE).status_code, 403, user.role)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(GENERATE).status_code, 401)

    def test_get_is_not_allowed(self):
        self.auth(self.manager)

        self.assertEqual(self.client.get(GENERATE).status_code, 405)

    def test_user_without_company_gets_400(self):
        self.manager.company = None
        self.manager.save(update_fields=['company'])
        self.auth(self.manager)

        self.assertEqual(self.client.post(GENERATE).status_code, 400)

    def test_exhausted_sequence_is_400_not_500(self):
        self.auth(self.manager)

        with mock.patch('products.views.next_internal_barcode', side_effect=OverflowError('Закончились')):
            response = self.client.post(GENERATE)

        self.assertEqual(response.status_code, 400)

    def test_companies_have_independent_numbering(self):
        other = Company.objects.create(name='Другая')
        from accounts.models import User
        outsider = User.objects.create_user(
            email='o@example.com', password='x12345678', role='manager', company=other,
            first_name='O', last_name='O',
        )
        self.auth(self.manager)
        mine = self.client.post(GENERATE).data['barcode']
        self.client.force_authenticate(outsider)

        theirs = self.client.post(GENERATE).data['barcode']

        self.assertEqual(mine, theirs)  # у каждой компании нумерация с начала


class BarcodeUniquenessTests(TenantApiTestCase):
    def payload(self, **extra):
        data = {'name': 'Товар A', 'warehouse': self.warehouse.id, 'selling_price': '100'}
        data.update(extra)
        return data

    def test_duplicate_barcode_is_rejected_with_owner_name(self):
        self.auth(self.manager)
        self.client.post(PRODUCTS, self.payload(name='Первый', barcode='2110000000018'), format='json')

        response = self.client.post(PRODUCTS, self.payload(name='Второй', barcode='2110000000018'), format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('Первый', str(response.data))
        self.assertFalse(Product.objects.filter(name='Второй').exists())

    def test_barcode_is_trimmed_before_check(self):
        self.auth(self.manager)
        self.client.post(PRODUCTS, self.payload(name='Первый', barcode='4600000000099'), format='json')

        response = self.client.post(PRODUCTS, self.payload(name='Второй', barcode='  4600000000099 '), format='json')

        self.assertEqual(response.status_code, 400, response.data)

    def test_empty_barcode_can_repeat(self):
        self.auth(self.manager)

        first = self.client.post(PRODUCTS, self.payload(name='Без кода 1', barcode=''), format='json')
        second = self.client.post(PRODUCTS, self.payload(name='Без кода 2', barcode=''), format='json')

        self.assertEqual((first.status_code, second.status_code), (201, 201))

    def test_same_barcode_in_another_company_is_allowed(self):
        other = Company.objects.create(name='Другая')
        foreign_wh = Warehouse.objects.create(name='W', company=other, created_by=self.manager)
        Product.objects.create(
            name='Чужой', barcode='4600000000123', company=other, warehouse=foreign_wh,
            created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.post(PRODUCTS, self.payload(barcode='4600000000123'), format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_archived_product_barcode_can_be_reused(self):
        Product.objects.create(
            name='Старый', barcode='4600000000555', company=self.company, warehouse=self.warehouse,
            created_by=self.manager, is_active=False,
        )
        self.auth(self.manager)

        response = self.client.post(PRODUCTS, self.payload(barcode='4600000000555'), format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_changing_barcode_to_someone_elses_is_rejected(self):
        self.auth(self.manager)
        self.client.post(PRODUCTS, self.payload(name='Один', barcode='4600000000777'), format='json')
        two = self.client.post(PRODUCTS, self.payload(name='Два', barcode='4600000000888'), format='json').data['id']

        response = self.client.patch(f'{PRODUCTS}{two}/', {'barcode': '4600000000777'}, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Product.objects.get(pk=two).barcode, '4600000000888')

    def test_editing_other_fields_of_a_legacy_duplicate_still_works(self):
        a = Product.objects.create(
            name='Дубль 1', barcode='4600000000900', company=self.company, warehouse=self.warehouse,
            created_by=self.manager,
        )
        Product.objects.create(
            name='Дубль 2', barcode='4600000000900', company=self.company, warehouse=self.warehouse,
            created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.patch(
            f'{PRODUCTS}{a.id}/', {'selling_price': '999', 'barcode': '4600000000900'}, format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)

    def test_saving_own_barcode_again_is_fine(self):
        self.auth(self.manager)
        created = self.client.post(PRODUCTS, self.payload(barcode='4600000000321'), format='json').data

        response = self.client.patch(f"{PRODUCTS}{created['id']}/", {'barcode': '4600000000321'}, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_garbage_barcodes_never_500(self):
        self.auth(self.manager)

        for value in (None, 123, [], {}, 'x' * 300, '\x00', "1' OR '1'='1"):
            response = self.client.post(PRODUCTS, self.payload(name=f'Мусор {value!r}'[:40], barcode=value), format='json')
            self.assertLess(response.status_code, 500, (value, response.status_code))
