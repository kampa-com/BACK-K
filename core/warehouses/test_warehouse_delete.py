"""Удаление склада: пустой удаляется, склад с товарами уходит в архив."""
from companies.models import Company
from products.models import Product
from utils.testing import TenantApiTestCase
from warehouses.models import Warehouse


class WarehouseDeleteTests(TenantApiTestCase):
    def make_empty_warehouse(self, name='Пустой'):
        return Warehouse.objects.create(name=name, company=self.company, created_by=self.manager)

    def test_empty_warehouse_is_deleted(self):
        empty = self.make_empty_warehouse()
        self.auth(self.manager)

        response = self.client.delete(f'/api/v1/warehouses/{empty.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Warehouse.objects.filter(pk=empty.pk).exists())

    def test_warehouse_with_products_is_archived_not_deleted(self):
        self.auth(self.manager)
        self.assertTrue(Product.objects.filter(warehouse=self.warehouse).exists())

        response = self.client.delete(f'/api/v1/warehouses/{self.warehouse.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['archived'])
        self.assertIn('нельзя удалить', response.data['detail'])
        self.warehouse.refresh_from_db()
        self.assertFalse(self.warehouse.is_active)
        self.assertTrue(Product.objects.filter(warehouse=self.warehouse).exists())

    def test_foreign_warehouse_cannot_be_deleted(self):
        other = Company.objects.create(name='Чужая')
        foreign = Warehouse.objects.create(name='Чужой', company=other, created_by=self.manager)
        self.auth(self.manager)

        response = self.client.delete(f'/api/v1/warehouses/{foreign.id}/')

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Warehouse.objects.filter(pk=foreign.pk).exists())

    def test_cashier_and_agent_cannot_delete(self):
        empty = self.make_empty_warehouse()
        for user in (self.cashier, self.agent, self.warehouse_worker):
            self.auth(user)
            self.assertEqual(self.client.delete(f'/api/v1/warehouses/{empty.id}/').status_code, 403, user.role)
        self.assertTrue(Warehouse.objects.filter(pk=empty.pk).exists())

    def test_anonymous_cannot_delete(self):
        empty = self.make_empty_warehouse()
        self.client.force_authenticate(None)

        self.assertEqual(self.client.delete(f'/api/v1/warehouses/{empty.id}/').status_code, 401)

    def test_garbage_ids_never_500(self):
        self.auth(self.manager)

        for value in ('abc', '-1', '99999999999999999999', '0'):
            response = self.client.delete(f'/api/v1/warehouses/{value}/')
            self.assertLess(response.status_code, 500, value)
