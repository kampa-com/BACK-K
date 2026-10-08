"""Мусор в query-параметрах и теле запроса — всегда 4xx, никогда 500."""
from utils.testing import TenantApiTestCase

#: Эндпоинты, читающие ?warehouse=
WAREHOUSE_ENDPOINTS = [
    '/api/v1/products/',
    '/api/v1/products/low_stock/',
    '/api/v1/stock-movements/',
    '/api/v1/warehouse-worker/dashboard/',
    '/api/v1/warehouse-worker/receipts/',
    '/api/v1/reports/dashboard/',
    '/api/v1/reports/sales/',
    '/api/v1/reports/purchases/',
    '/api/v1/reports/stock/',
    '/api/v1/reports/profit/',
]

#: Эндпоинты с фильтром по датам
DATE_ENDPOINTS = ['/api/v1/sales/', '/api/v1/purchases/']


class BadQueryParamsTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.auth(self.manager)

    def test_garbage_warehouse_id_is_400_everywhere(self):
        for url in WAREHOUSE_ENDPOINTS:
            for value in ('abc', '-1', '0', '1e5', '99999999999999999999999', '1;DROP'):
                response = self.client.get(url, {'warehouse': value})
                self.assertEqual(response.status_code, 400, (url, value, response.status_code))

    def test_valid_warehouse_id_still_works(self):
        for url in WAREHOUSE_ENDPOINTS:
            response = self.client.get(url, {'warehouse': self.warehouse.id})
            self.assertEqual(response.status_code, 200, (url, response.status_code))

    def test_empty_warehouse_param_means_no_filter(self):
        for url in WAREHOUSE_ENDPOINTS:
            self.assertEqual(self.client.get(url, {'warehouse': ''}).status_code, 200, url)

    def test_garbage_dates_are_400(self):
        for url in DATE_ENDPOINTS:
            for name in ('date', 'date_from', 'date_to'):
                for value in ('garbage', '2020-13-45', '2020-02-30', '31.12.2026', "1' OR '1'='1"):
                    response = self.client.get(url, {name: value})
                    self.assertEqual(response.status_code, 400, (url, name, value))

    def test_valid_dates_still_work(self):
        for url in DATE_ENDPOINTS:
            response = self.client.get(url, {'date_from': '2026-01-01', 'date_to': '2026-12-31'})
            self.assertEqual(response.status_code, 200, url)

    def test_reversed_date_range_is_empty_not_error(self):
        response = self.client.get('/api/v1/sales/', {'date_from': '2026-12-31', 'date_to': '2026-01-01'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 0)


class MbankQrAmountTests(TenantApiTestCase):
    def test_nan_infinity_and_overflow_amounts_are_400(self):
        self.auth(self.manager)
        url = f'/api/v1/companies/{self.company.id}/mbank-qr/'

        for value in ('NaN', 'nan', 'sNaN', 'Infinity', '-Infinity', '1e999', '0', '-5', 'abc'):
            response = self.client.get(url, {'amount': value})
            self.assertEqual(response.status_code, 400, value)

    def test_valid_amount_returns_png(self):
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/', {'amount': '150.50'})

        self.assertEqual(response.status_code, 200)


class PaymentBodyShapeTests(TenantApiTestCase):
    def test_non_object_bodies_are_400_for_every_role(self):
        for user in (self.manager, self.agent, self.cashier, self.company_admin):
            self.auth(user)
            for body in ([], [1, 2], 'text', 5, None):
                response = self.client.post('/api/v1/payments/', body, format='json')
                self.assertLess(response.status_code, 500, (user.role, body))
                self.assertGreaterEqual(response.status_code, 400, (user.role, body))
