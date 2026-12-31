import io
import mimetypes
from decimal import Decimal, InvalidOperation

from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, HttpResponse
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.shortcuts import get_object_or_404
from utils.api import apply_ordering, apply_search, paginate_response
from utils.money import MAX_MONEY

from .models import Company, CompanyMember
from .serializers import (
    CompanySerializer,
    CompanyDetailSerializer,
    CompanyListSerializer,
    CompanyMemberSerializer,
    AddMemberSerializer
)
from accounts.permissions import IsSuperAdmin, IsCompanyAdmin
from accounts.models import User

#: Кто вправе заводить компанию. Раньше это мог сделать любой аутентифицированный
#: пользователь — кассир создавал компанию и уходил из своей вместе с доступом.
COMPANY_CREATOR_ROLES = {'super_admin', 'company_admin', 'manager'}


class CompanyViewSet(viewsets.ModelViewSet):
    """ViewSet for Company model"""
    queryset = Company.objects.all()
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'list':
            return CompanyListSerializer
        elif self.action == 'retrieve':
            return CompanyDetailSerializer
        return CompanySerializer

    def create(self, request, *args, **kwargs):
        role = getattr(request.user, 'role', None)
        if role not in COMPANY_CREATOR_ROLES:
            return Response(
                {'detail': 'Создавать компании может только администратор.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().create(request, *args, **kwargs)

    def get_queryset(self):
        user = self.request.user

        # Super admin can see all companies
        if user.is_super_admin:
            return Company.objects.all()

        # Администратор работает со своей компанией и без строки CompanyMember:
        # у давних аккаунтов её нет, и настройки компании (в том числе QR) были
        # им недоступны. Удалить компанию по-прежнему может только её участник.
        if user.is_company_admin and user.company_id and self.action != 'destroy':
            return Company.objects.filter(
                Q(pk=user.company_id) | Q(pk__in=user.companies.values('pk'))
            )

        # Others can only see companies they belong to
        return user.companies.all()

    def perform_create(self, serializer):
        # Save company with current user as creator
        company = serializer.save(created_by=self.request.user)

        # Add creator as owner of the company
        CompanyMember.objects.create(
            company=company,
            user=self.request.user,
            role='owner'
        )

    def destroy(self, request, *args, **kwargs):
        """Удалить компанию, у которой ещё есть склады/товары, нельзя.

        Без этого PROTECT-связь всплывала наружу как 500 с текстом исключения БД.
        """
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {'detail': 'Компанию нельзя удалить, пока к ней привязаны склады и документы.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @action(detail=True, methods=['get'])
    def members(self, request, pk=None):
        """Get company members"""
        company = self.get_object()
        members = company.members.filter(is_active=True)
        role = request.query_params.get('role')
        if role:
            members = members.filter(role=role)
        members = apply_search(members, request, ['user__first_name', 'user__last_name', 'user__email'])
        # У CompanyMember дата называется joined_at: с 'created_at' сортировка
        # роняла эндпоинт в 500 (FieldError), а не просто игнорировалась.
        members = apply_ordering(members, request, ['joined_at', 'role', 'user__first_name', 'user__email'], ['-joined_at'])
        return paginate_response(request, members, CompanyMemberSerializer)

    @action(detail=True, methods=['post'], permission_classes=[IsCompanyAdmin])
    def add_member(self, request, pk=None):
        """Add member to company"""
        company = self.get_object()
        serializer = AddMemberSerializer(data=request.data)

        if serializer.is_valid():
            user = get_object_or_404(User, id=serializer.validated_data['user_id'])

            # Чужого сотрудника в свою компанию не забирают: раньше администратор
            # компании добавлял пользователя другого арендатора и тот терял
            # доступ к своим данным (а следом ему меняли пароль).
            if (
                user.company_id is not None
                and user.company_id != company.id
                and not request.user.is_super_admin
            ):
                return Response(
                    {'detail': 'Пользователь уже работает в другой компании.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Check if user is already a member
            if CompanyMember.objects.filter(company=company, user=user).exists():
                return Response(
                    {'detail': 'Пользователь уже является участником компании'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Add user as member
            member = CompanyMember.objects.create(
                company=company,
                user=user,
                role=serializer.validated_data['role']
            )

            return Response(
                CompanyMemberSerializer(member).data,
                status=status.HTTP_201_CREATED
            )

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'], permission_classes=[IsCompanyAdmin])
    def remove_member(self, request, pk=None):
        """Remove member from company"""
        company = self.get_object()
        user_id = request.data.get('user_id')

        if not user_id:
            return Response(
                {'detail': 'user_id обязателен'},
                status=status.HTTP_400_BAD_REQUEST
            )

        member = get_object_or_404(CompanyMember, company=company, user_id=user_id)

        # Don't allow removing owner
        if member.role == 'owner':
            return Response(
                {'detail': 'Нельзя удалить владельца компании'},
                status=status.HTTP_400_BAD_REQUEST
            )

        member.delete()
        return Response({'detail': 'Участник удален'}, status=status.HTTP_204_NO_CONTENT)

    @action(
        detail=True,
        methods=['get'],
        url_path='mbank-qr',
        url_name='mbank_qr',
    )
    def mbank_qr(self, request, pk=None):
        """Generate and return a static MBank QR-code PNG for the company.

        The QR encodes a ``tel:`` URI with the owner's MBank phone number so
        that any MBank / Elsom / OДО compatible app opens the transfer form
        pre-filled with the recipient's number.

        Optional query param ``amount`` pre-fills the amount on supporting apps.
        """
        import qrcode
        from qrcode.image.pure import PyPNGImage

        # QR отдаём только по своей компании: под AllowAny аноним перебором id
        # вытягивал платёжные реквизиты (номер MBank) любой компании в системе.
        # Проверяем по User.company, а не по членству: изоляция данных держится
        # именно на нём, а строки CompanyMember есть не у всех сотрудников.
        company = get_object_or_404(Company, pk=pk)
        if (
            not request.user.is_super_admin
            and company.id != getattr(request.user, 'company_id', None)
        ):
            return Response(
                {'detail': 'QR доступен только для своей компании.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Загруженное фото QR отдаём как есть: сумму в готовый банковский QR
        # подставить нельзя, кассир называет её покупателю голосом/на экране.
        if company.mbank_qr_image:
            try:
                image = company.mbank_qr_image.open('rb')
            except (FileNotFoundError, OSError):
                return Response(
                    {'detail': 'Файл QR-кода не найден. Загрузите фото заново в настройках компании.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            content_type, _ = mimetypes.guess_type(company.mbank_qr_image.name)
            return FileResponse(image, content_type=content_type or 'image/png')

        if not company.mbank_phone:
            return Response(
                {'detail': 'QR-код не настроен. Загрузите фото QR или укажите номер MBank в настройках компании.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        phone = company.mbank_phone.strip()
        # Normalize: ensure it starts with +
        if phone.startswith('0'):
            phone = '+996' + phone[1:]
        elif not phone.startswith('+'):
            phone = '+' + phone

        amount = request.query_params.get('amount', '').strip()
        if amount:
            try:
                parsed_amount = Decimal(amount)
            except InvalidOperation:
                return Response(
                    {'detail': 'Некорректная сумма.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # NaN проходит Decimal(), но любое сравнение с ним бросает InvalidOperation (500).
            if not parsed_amount.is_finite() or parsed_amount <= 0 or parsed_amount > MAX_MONEY:
                return Response(
                    {'detail': 'Сумма должна быть больше нуля и не превышать допустимую.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            amount = f'{parsed_amount:f}'

        # Build QR content
        # tel: URI is universally recognized by MBank, Elsom, OДО and other
        # Kyrgyz banking apps — opens transfer form with recipient pre-filled.
        if amount:
            qr_content = f'tel:{phone}?amount={amount}'
        else:
            qr_content = f'tel:{phone}'

        qr = qrcode.QRCode(
            version=None,            # auto-size
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=4,
        )
        qr.add_data(qr_content)
        qr.make(fit=True)

        img = qr.make_image(fill_color='black', back_color='white')
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        buf.seek(0)

        return HttpResponse(buf.getvalue(), content_type='image/png')
