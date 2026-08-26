from unittest.mock import patch

from django.test import RequestFactory, override_settings
from django.urls import path

from logs.middleware import ErrorLoggingMiddleware
from logs.models import SystemErrorLog
from utils.testing import TenantApiTestCase


def boom(request):
    raise ValueError('взрыв в проде')


urlpatterns = [path('boom/', boom)]


class ErrorLoggingMiddlewareTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.middleware = ErrorLoggingMiddleware(lambda request: None)

    def _record(self, request):
        self.middleware.process_exception(request, ValueError('bang'))
        return SystemErrorLog.objects.latest('id')

    def test_exception_from_authenticated_request_is_stored_with_company(self):
        request = self.factory.post('/api/v1/sales/', data={'x': 1}, content_type='application/json')
        request.user = self.manager

        entry = self._record(request)

        self.assertEqual(entry.company_id, self.company.id)
        self.assertEqual(entry.user_id, self.manager.id)
        self.assertEqual(entry.endpoint, '/api/v1/sales/')
        self.assertEqual(entry.method, 'POST')
        self.assertEqual(entry.level, 'error')
        self.assertIn('ValueError: bang', entry.message)
        self.assertIn('"x": 1', entry.request_payload)

    def test_anonymous_request_is_stored_without_user(self):
        request = self.factory.get('/api/v1/sales/')
        request.user = None

        entry = self._record(request)

        self.assertIsNone(entry.user_id)
        self.assertIsNone(entry.company_id)

    def test_client_ip_prefers_forwarded_header(self):
        request = self.factory.get('/api/v1/sales/', HTTP_X_FORWARDED_FOR='203.0.113.7, 10.0.0.1')
        request.user = self.manager

        self.assertEqual(self._record(request).ip_address, '203.0.113.7')

    def test_client_ip_falls_back_to_remote_addr(self):
        request = self.factory.get('/api/v1/sales/', REMOTE_ADDR='198.51.100.4')
        request.user = self.manager

        self.assertEqual(self._record(request).ip_address, '198.51.100.4')

    def test_logging_failure_never_masks_original_error(self):
        request = self.factory.get('/api/v1/sales/')
        request.user = self.manager

        with patch.object(ErrorLoggingMiddleware, '_record', side_effect=RuntimeError('БД лежит')):
            self.assertIsNone(self.middleware.process_exception(request, ValueError('bang')))

        self.assertEqual(SystemErrorLog.objects.count(), 0)

    def test_middleware_passes_normal_requests_through(self):
        middleware = ErrorLoggingMiddleware(lambda request: 'ok')

        self.assertEqual(middleware(self.factory.get('/')), 'ok')

    @override_settings(ROOT_URLCONF=__name__)
    def test_unhandled_view_error_is_recorded_end_to_end(self):
        with self.assertRaises(ValueError):
            self.client.get('/boom/')

        entry = SystemErrorLog.objects.latest('id')
        self.assertEqual(entry.endpoint, '/boom/')
        self.assertIn('взрыв в проде', entry.message)


class SystemErrorLogApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.own_error = SystemErrorLog.objects.create(
            company=self.company, user=self.manager, level='critical',
            endpoint='/api/v1/sales/', method='POST', message='ValueError: mine',
        )
        other_company, _ = self.other_tenant()
        self.foreign_error = SystemErrorLog.objects.create(
            company=other_company, level='error',
            endpoint='/api/v1/purchases/', method='GET', message='ValueError: theirs',
        )

    def test_cashier_cannot_read_error_log(self):
        # В журнале лежат трейсбеки и тела чужих запросов — рядовому сотруднику
        # там делать нечего.
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/system-errors/').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/system-errors/stats/').status_code, 403)
        self.assertEqual(
            self.client.get(f'/api/v1/system-errors/{self.own_error.id}/').status_code, 403
        )

    def test_manager_cannot_read_error_log(self):
        self.auth(self.manager)

        self.assertEqual(self.client.get('/api/v1/system-errors/').status_code, 403)

    def test_company_admin_sees_only_own_company_errors(self):
        self.auth(self.company_admin)

        response = self.client.get('/api/v1/system-errors/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [self.own_error.id])

    def test_super_admin_sees_every_company_error(self):
        self.auth(self.super_admin)

        response = self.client.get('/api/v1/system-errors/')

        self.assertEqual(response.data['count'], 2)

    def test_list_supports_search_and_filters(self):
        self.auth(self.super_admin)

        by_level = self.client.get('/api/v1/system-errors/?level=critical')
        self.assertEqual(by_level.data['count'], 1)

        by_search = self.client.get('/api/v1/system-errors/?search=theirs')
        self.assertEqual(by_search.data['count'], 1)

    def test_retrieve_returns_full_card(self):
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/system-errors/{self.own_error.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['company_name'], self.company.name)
        self.assertEqual(response.data['user_email'], self.manager.email)
        self.assertEqual(response.data['user_full_name'], self.manager.get_full_name())

    def test_retrieve_foreign_error_returns_404(self):
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/system-errors/{self.foreign_error.id}/')

        self.assertEqual(response.status_code, 404)

    def test_stats_counts_unresolved_and_critical(self):
        self.auth(self.company_admin)

        response = self.client.get('/api/v1/system-errors/stats/')

        self.assertEqual(response.data, {
            'total_errors': 1, 'unresolved_errors': 1, 'critical_unresolved': 1,
        })

    def test_resolve_marks_error_and_stores_note(self):
        self.auth(self.company_admin)

        response = self.client.post(
            f'/api/v1/system-errors/{self.own_error.id}/resolve/',
            {'resolution_note': 'починили'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.own_error.refresh_from_db()
        self.assertTrue(self.own_error.is_resolved)
        self.assertEqual(self.own_error.resolution_note, 'починили')
        self.assertEqual(self.own_error.resolved_by_id, self.company_admin.id)
        self.assertIsNotNone(self.own_error.resolved_at)

    def test_resolve_works_without_note(self):
        self.auth(self.company_admin)

        response = self.client.post(f'/api/v1/system-errors/{self.own_error.id}/resolve/', {}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['resolution_note'], '')

    def test_errors_are_read_only(self):
        self.auth(self.super_admin)

        self.assertEqual(self.client.post('/api/v1/system-errors/', {}, format='json').status_code, 405)
        self.assertEqual(
            self.client.delete(f'/api/v1/system-errors/{self.own_error.id}/').status_code, 405
        )

    def test_anonymous_access_is_rejected(self):
        self.assertEqual(self.client.get('/api/v1/system-errors/').status_code, 401)
