"""Повтор названия склада/категории — понятная ошибка 400, а не 500 из базы."""
from unittest import mock

from companies.models import Company
from products.models import Category
from utils.testing import TenantApiTestCase
from warehouses.models import Warehouse

WAREHOUSES = '/api/v1/warehouses/'
CATEGORIES = '/api/v1/categories/'


class WarehouseUniqueNameTests(TenantApiTestCase):
    def test_duplicate_name_on_create_is_400_with_message(self):
        self.auth(self.manager)

        response = self.client.post(WAREHOUSES, {'name': self.warehouse.name}, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('уже существует', str(response.data))
        self.assertEqual(Warehouse.objects.filter(company=self.company, name=self.warehouse.name).count(), 1)

    def test_race_past_validation_is_400_not_500(self):
        # Второй из двух одновременных запросов проходит validate() до вставки первого.
        self.auth(self.manager)

        with mock.patch('warehouses.serializers.name_taken', return_value=False):
            response = self.client.post(WAREHOUSES, {'name': self.warehouse.name}, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('уже существует', str(response.data))

    def test_duplicate_is_case_and_space_insensitive(self):
        self.auth(self.manager)

        response = self.client.post(
            WAREHOUSES, {'name': f'  {self.warehouse.name.upper()}  '}, format='json',
        )

        self.assertEqual(response.status_code, 400, response.data)

    def test_rename_to_existing_name_is_400(self):
        second = Warehouse.objects.create(name='Второй', company=self.company, created_by=self.manager)
        self.auth(self.manager)

        response = self.client.patch(
            f'{WAREHOUSES}{second.id}/', {'name': self.warehouse.name}, format='json',
        )

        self.assertEqual(response.status_code, 400, response.data)
        second.refresh_from_db()
        self.assertEqual(second.name, 'Второй')

    def test_saving_own_name_again_is_fine(self):
        self.auth(self.manager)

        response = self.client.patch(
            f'{WAREHOUSES}{self.warehouse.id}/',
            {'name': self.warehouse.name, 'address': 'Новый адрес'}, format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)

    def test_same_name_in_another_company_is_allowed(self):
        other = Company.objects.create(name='Другая')
        Warehouse.objects.create(name='Общий', company=other, created_by=self.manager)
        self.auth(self.manager)

        response = self.client.post(WAREHOUSES, {'name': 'Общий'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_blank_and_garbage_names_never_500(self):
        self.auth(self.manager)

        for body in ({'name': ''}, {'name': '   '}, {'name': None}, {}, {'name': 'x' * 300}, {'name': ['a']}):
            response = self.client.post(WAREHOUSES, body, format='json')
            self.assertLess(response.status_code, 500, (body, response.data))
            self.assertGreaterEqual(response.status_code, 400)


class CategoryUniqueNameTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.category = Category.objects.create(name='Футболки', company=self.company)

    def test_duplicate_name_is_400(self):
        self.auth(self.manager)

        response = self.client.post(CATEGORIES, {'name': 'футболки'}, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Category.objects.filter(company=self.company).count(), 1)

    def test_rename_to_existing_name_is_400(self):
        other = Category.objects.create(name='Обувь', company=self.company)
        self.auth(self.manager)

        response = self.client.patch(f'{CATEGORIES}{other.id}/', {'name': 'Футболки'}, format='json')

        self.assertEqual(response.status_code, 400, response.data)

    def test_foreign_company_parent_is_rejected(self):
        other_company = Company.objects.create(name='Чужая')
        foreign = Category.objects.create(name='Чужая кат', company=other_company)
        self.auth(self.manager)

        response = self.client.post(CATEGORIES, {'name': 'Новая', 'parent': foreign.id}, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Category.objects.filter(name='Новая').exists())

    def test_category_cannot_be_its_own_ancestor(self):
        child = Category.objects.create(name='Дочерняя', company=self.company, parent=self.category)
        self.auth(self.manager)

        self_parent = self.client.patch(
            f'{CATEGORIES}{self.category.id}/', {'parent': self.category.id}, format='json',
        )
        cycle = self.client.patch(
            f'{CATEGORIES}{self.category.id}/', {'parent': child.id}, format='json',
        )

        self.assertEqual(self_parent.status_code, 400, self_parent.data)
        self.assertEqual(cycle.status_code, 400, cycle.data)

    def test_valid_parent_is_accepted(self):
        self.auth(self.manager)

        response = self.client.post(
            CATEGORIES, {'name': 'Джинсы', 'parent': self.category.id}, format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)

    def test_garbage_never_500(self):
        self.auth(self.manager)

        for body in ({'name': ''}, {'name': '  '}, {'name': None}, {}, {'name': 'a', 'parent': 'abc'},
                     {'name': 'a', 'parent': -1}, {'name': 'x' * 300}):
            response = self.client.post(CATEGORIES, body, format='json')
            self.assertLess(response.status_code, 500, (body, response.data))
