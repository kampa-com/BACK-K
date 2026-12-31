import io
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from accounts.models import User
from companies.models import Company, CompanyMember
from utils.testing import TenantApiTestCase


def make_png_bytes():
    """Минимальный валидный PNG — ImageField в DRF проверяет содержимое файла."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new('RGB', (8, 8), 'white').save(buf, format='PNG')
    return buf.getvalue()


class CompanyCrudApiTests(TenantApiTestCase):
    def test_list_returns_only_own_company_for_employee(self):
        other_company, _ = self.other_tenant()
        CompanyMember.objects.create(company=self.company, user=self.manager, role='manager')
        self.auth(self.manager)

        response = self.client.get('/api/v1/companies/')

        self.assertEqual(response.status_code, 200)
        names = [row['name'] for row in response.data['results']]
        self.assertIn(self.company.name, names)
        self.assertNotIn(other_company.name, names)

    def test_super_admin_sees_every_company(self):
        other_company, _ = self.other_tenant()
        self.auth(self.super_admin)

        response = self.client.get('/api/v1/companies/')

        self.assertEqual(response.status_code, 200)
        names = [row['name'] for row in response.data['results']]
        self.assertIn(self.company.name, names)
        self.assertIn(other_company.name, names)

    def test_anonymous_request_is_rejected(self):
        response = self.client.get('/api/v1/companies/')
        self.assertEqual(response.status_code, 401)

    def test_create_registers_author_as_owner(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/companies/', {
            'name': 'Fresh Co',
            'inn': '1122334455',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        membership = CompanyMember.objects.get(company_id=response.data['id'], user=self.manager)
        self.assertEqual(membership.role, 'owner')

    def test_create_without_name_returns_400(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/companies/', {'inn': '1122334455'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.data)

    def test_retrieve_returns_members_and_qr_url(self):
        CompanyMember.objects.create(company=self.company, user=self.manager, role='manager')
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['members_count'], 1)
        self.assertEqual(len(response.data['members']), 1)
        self.assertTrue(response.data['mbank_qr_url'].endswith(f'/api/v1/companies/{self.company.id}/mbank-qr/'))

    def test_qr_url_is_null_without_mbank_phone(self):
        self.company.mbank_phone = ''
        self.company.save(update_fields=['mbank_phone'])
        CompanyMember.objects.create(company=self.company, user=self.manager, role='manager')
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/')

        self.assertIsNone(response.data['mbank_qr_url'])

    def test_retrieve_foreign_company_returns_404(self):
        other_company, _ = self.other_tenant()
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/companies/{other_company.id}/')

        self.assertEqual(response.status_code, 404)

    def test_partial_update_changes_company(self):
        CompanyMember.objects.create(company=self.company, user=self.manager, role='manager')
        self.auth(self.manager)

        response = self.client.patch(
            f'/api/v1/companies/{self.company.id}/', {'address': 'Osh'}, format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, 'Osh')

    def test_destroy_removes_empty_company(self):
        self.auth(self.super_admin)
        empty = Company.objects.create(name='Empty Co')

        response = self.client.delete(f'/api/v1/companies/{empty.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Company.objects.filter(id=empty.id).exists())

    def test_destroy_company_with_warehouses_returns_400(self):
        CompanyMember.objects.create(company=self.company, user=self.company_admin, role='owner')
        self.auth(self.company_admin)

        response = self.client.delete(f'/api/v1/companies/{self.company.id}/')

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Company.objects.filter(id=self.company.id).exists())


class CompanyMembersApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.owner_membership = CompanyMember.objects.create(
            company=self.company, user=self.company_admin, role='owner',
        )
        CompanyMember.objects.create(company=self.company, user=self.manager, role='manager')

    def test_members_endpoint_lists_active_members(self):
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/members/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 2)

    def test_members_can_be_filtered_by_role_and_searched(self):
        self.auth(self.company_admin)

        by_role = self.client.get(f'/api/v1/companies/{self.company.id}/members/?role=owner')
        self.assertEqual(by_role.data['count'], 1)

        by_search = self.client.get(
            f'/api/v1/companies/{self.company.id}/members/?search={self.manager.email}'
        )
        self.assertEqual(by_search.data['count'], 1)

    def test_members_accept_ordering_param(self):
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/members/?ordering=role')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['role'] for row in response.data['results']], ['manager', 'owner'])

    def test_add_member_creates_membership_and_binds_company(self):
        newcomer = User.objects.create_user(
            email='newcomer@example.com', password='testpass123',
            first_name='New', last_name='Comer', role='employee',
        )
        self.auth(self.company_admin)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': newcomer.id,
            'role': 'employee',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        newcomer.refresh_from_db()
        self.assertEqual(newcomer.company_id, self.company.id)

    def test_add_member_rejects_duplicate(self):
        self.auth(self.company_admin)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': self.manager.id,
            'role': 'manager',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_add_member_validates_payload(self):
        self.auth(self.company_admin)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': self.manager.id,
            'role': 'not-a-role',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('role', response.data)

    def test_add_member_with_unknown_user_returns_404(self):
        self.auth(self.company_admin)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': 10 ** 6,
            'role': 'employee',
        }, format='json')

        self.assertEqual(response.status_code, 404)

    def test_add_member_is_forbidden_for_plain_employee(self):
        self.auth(self.employee)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': self.manager.id,
            'role': 'manager',
        }, format='json')

        self.assertEqual(response.status_code, 403)

    def test_remove_member_deletes_membership(self):
        self.auth(self.company_admin)

        response = self.client.delete(
            f'/api/v1/companies/{self.company.id}/remove_member/',
            {'user_id': self.manager.id},
            format='json',
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(CompanyMember.objects.filter(user=self.manager).exists())

    def test_remove_member_requires_user_id(self):
        self.auth(self.company_admin)

        response = self.client.delete(
            f'/api/v1/companies/{self.company.id}/remove_member/', {}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_remove_member_refuses_to_drop_owner(self):
        self.auth(self.company_admin)

        response = self.client.delete(
            f'/api/v1/companies/{self.company.id}/remove_member/',
            {'user_id': self.company_admin.id},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(CompanyMember.objects.filter(id=self.owner_membership.id).exists())

    def test_remove_unknown_member_returns_404(self):
        self.auth(self.company_admin)

        response = self.client.delete(
            f'/api/v1/companies/{self.company.id}/remove_member/',
            {'user_id': self.agent.id},
            format='json',
        )

        self.assertEqual(response.status_code, 404)


class CompanyMbankQrApiTests(TenantApiTestCase):
    def test_qr_returns_png_for_own_company(self):
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))

    def test_qr_is_closed_for_anonymous(self):
        # Раньше эндпоинт был под AllowAny: аноним перебором id вытягивал
        # платёжные реквизиты (номер MBank) любой компании.
        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 401)

    def test_qr_of_foreign_company_is_forbidden(self):
        other_company, _ = self.other_tenant()
        other_company.mbank_phone = '0777000000'
        other_company.save(update_fields=['mbank_phone'])
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/companies/{other_company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 403)

    def test_qr_accepts_amount_param(self):
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/?amount=150')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'\x89PNG'))

    def test_qr_rejects_garbage_amount(self):
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/?amount=abc')

        self.assertEqual(response.status_code, 400)

    def test_qr_requires_configured_phone(self):
        self.company.mbank_phone = ''
        self.company.save(update_fields=['mbank_phone'])
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 400)

    def test_qr_for_missing_company_returns_404(self):
        self.auth(self.cashier)

        response = self.client.get('/api/v1/companies/999999/mbank-qr/')

        self.assertEqual(response.status_code, 404)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class CompanyMbankQrUploadTests(TenantApiTestCase):
    """Загруженное фото QR важнее генерации по номеру: банковские приложения
    открывают перевод не по любому tel:-коду, поэтому касса должна показывать
    именно тот QR, который админ выгрузил из банка."""

    def setUp(self):
        super().setUp()
        # Детальные ручки компании доступны только участникам: без строки
        # CompanyMember queryset вьюсета отдаёт 404 даже своему админу.
        CompanyMember.objects.create(company=self.company, user=self.company_admin, role='owner')

    def upload_qr(self):
        self.company.mbank_qr_image.save('qr.png', SimpleUploadedFile('qr.png', make_png_bytes()), save=True)

    def test_uploaded_photo_is_returned_instead_of_generated_qr(self):
        self.upload_qr()
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), self.company.mbank_qr_image.read())

    def test_uploaded_photo_wins_even_without_mbank_phone(self):
        self.company.mbank_phone = ''
        self.company.save(update_fields=['mbank_phone'])
        self.upload_qr()
        self.auth(self.cashier)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/mbank-qr/')

        self.assertEqual(response.status_code, 200)

    def test_admin_uploads_photo_through_api(self):
        self.auth(self.company_admin)

        response = self.client.patch(
            f'/api/v1/companies/{self.company.id}/',
            {'mbank_qr_image': SimpleUploadedFile('qr.png', make_png_bytes(), content_type='image/png')},
            format='multipart',
        )

        self.assertEqual(response.status_code, 200)
        self.company.refresh_from_db()
        self.assertTrue(self.company.mbank_qr_image)
        self.assertIn('/media/companies/mbank_qr/', response.data['mbank_qr_image'])

    def test_admin_clears_photo(self):
        self.upload_qr()
        self.auth(self.company_admin)

        response = self.client.patch(
            f'/api/v1/companies/{self.company.id}/',
            {'mbank_qr_image': None},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.company.refresh_from_db()
        self.assertFalse(self.company.mbank_qr_image)

    def test_qr_url_points_to_endpoint_without_mbank_phone(self):
        self.company.mbank_phone = ''
        self.company.save(update_fields=['mbank_phone'])
        self.upload_qr()
        self.auth(self.company_admin)

        response = self.client.get(f'/api/v1/companies/{self.company.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['mbank_qr_url'].endswith(f'/api/v1/companies/{self.company.id}/mbank-qr/'))

    def test_admin_without_membership_row_manages_his_company_qr(self):
        CompanyMember.objects.all().delete()
        other_company, _ = self.other_tenant()
        self.auth(self.company_admin)
        url = f'/api/v1/companies/{self.company.id}/'

        uploaded = self.client.patch(
            url, {'mbank_qr_image': SimpleUploadedFile('qr.png', make_png_bytes(), content_type='image/png')},
            format='multipart',
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.data)

        # Страница настроек берёт компанию из списка — фото должно быть и там.
        rows = self.client.get('/api/v1/companies/').data['results']
        self.assertEqual([row['id'] for row in rows], [self.company.id])
        self.assertIn('/media/companies/mbank_qr/', rows[0]['mbank_qr_image'])

        self.assertEqual(self.client.get(f'/api/v1/companies/{other_company.id}/').status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.auth(self.cashier)
        self.assertEqual(self.client.patch(url, {'name': 'x'}, format='json').status_code, 404)


class CompanyMemberModelTests(TenantApiTestCase):
    def test_membership_never_moves_user_out_of_his_company(self):
        # Безусловная перезапись User.company была способом угона аккаунта:
        # сотрудник чужой компании оказывался в компании атакующего.
        other_company, other_manager = self.other_tenant()

        CompanyMember.objects.create(company=self.company, user=other_manager, role='manager')

        other_manager.refresh_from_db()
        self.assertEqual(other_manager.company_id, other_company.id)

    def test_membership_binds_user_without_company(self):
        outsider = User.objects.create_user(
            email='outsider@example.com', password='testpass123',
            first_name='Out', last_name='Sider', role='employee',
        )

        CompanyMember.objects.create(company=self.company, user=outsider, role='employee')

        outsider.refresh_from_db()
        self.assertEqual(outsider.company_id, self.company.id)

    def test_super_admin_is_never_bound_to_a_tenant(self):
        CompanyMember.objects.create(company=self.company, user=self.super_admin, role='owner')

        self.super_admin.refresh_from_db()
        self.assertIsNone(self.super_admin.company_id)

    def test_str_representations(self):
        membership = CompanyMember.objects.create(
            company=self.company, user=self.manager, role='manager',
        )

        self.assertEqual(str(self.company), self.company.name)
        self.assertIn(self.company.name, str(membership))
