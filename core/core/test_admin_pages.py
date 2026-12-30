"""Админка /admin/: с темой Jazzmin открываются вход, списки и формы всех моделей."""
from django.contrib import admin
from django.test import override_settings
from django.urls import reverse

from utils.testing import TenantApiTestCase


# В тестах collectstatic не запускается — берём хранилище без манифеста.
@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class AdminPagesTests(TenantApiTestCase):
    def test_login_page_uses_theme(self):
        self.assertContains(self.client.get(reverse('admin:login')), 'КАМПА')

    def test_every_model_page_opens(self):
        from accounts.models import User

        root = User.objects.create_superuser('root@example.com', 'x', first_name='R', last_name='R')
        self.client.force_login(root)
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 200)

        for model, model_admin in admin.site._registry.items():
            name = f'admin:{model._meta.app_label}_{model._meta.model_name}'
            with self.subTest(model=name):
                self.assertEqual(self.client.get(reverse(f'{name}_changelist')).status_code, 200)
                if model_admin.has_add_permission(self._request(root)):
                    self.assertEqual(self.client.get(reverse(f'{name}_add')).status_code, 200)
                obj = model._default_manager.first()
                if obj:
                    self.assertEqual(self.client.get(reverse(f'{name}_change', args=[obj.pk])).status_code, 200)

    def _request(self, user):
        from django.test import RequestFactory

        request = RequestFactory().get('/admin/')
        request.user = user
        return request
