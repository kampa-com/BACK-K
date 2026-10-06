from django.db import models
from django.conf import settings


class Company(models.Model):
    """Company model"""
    name = models.CharField('Название', max_length=255)
    legal_name = models.CharField('Юридическое название', max_length=255, blank=True)
    inn = models.CharField('ИНН', max_length=50, blank=True)
    address = models.TextField('Адрес', blank=True)
    phone = models.CharField('Телефон', max_length=20, blank=True)
    email = models.EmailField('Email', blank=True)
    website = models.URLField('Веб-сайт', blank=True)
    logo = models.ImageField('Логотип', upload_to='companies/logos/', blank=True, null=True)

    # MBank / Юмоны QR-оплата
    mbank_phone = models.CharField(
        'Номер MBank для QR-оплаты',
        max_length=20,
        blank=True,
        help_text='Номер телефона владельца в формате +996XXXXXXXXX — на этот номер будет генерироваться QR-код для оплаты.',
    )
    # Готовый QR из приложения банка. Сгенерированный по tel:-номеру QR открывает
    # форму перевода не во всех приложениях, поэтому кассе нужен именно снимок
    # банковского QR — если он загружен, он и отдаётся вместо генерации.
    mbank_qr_image = models.ImageField(
        'Фото QR-кода для оплаты',
        upload_to='companies/mbank_qr/',
        blank=True,
        null=True,
        help_text='Скриншот QR-кода из приложения банка. Имеет приоритет над генерацией по номеру.',
    )
    # Metadata
    description = models.TextField('Описание', blank=True)
    support_notes = models.TextField('Заметки техподдержки', blank=True)
    is_active = models.BooleanField('Активна', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_companies',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Компания'
        verbose_name_plural = 'Компании'
        ordering = ['-created_at']

    def __str__(self):
        return self.name


class CompanyMember(models.Model):
    """Company member (through model for User <-> Company)"""

    ROLE_CHOICES = [
        ('owner', 'Владелец'),
        ('admin', 'Администратор'),
        ('manager', 'Менеджер'),
        ('accountant', 'Бухгалтер'),
        ('employee', 'Сотрудник'),
    ]

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name='members',
        verbose_name='Компания'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='company_memberships',
        verbose_name='Пользователь'
    )
    role = models.CharField('Роль в компании', max_length=20, choices=ROLE_CHOICES, default='employee')

    is_active = models.BooleanField('Активен', default=True)
    joined_at = models.DateTimeField('Дата присоединения', auto_now_add=True)

    class Meta:
        verbose_name = 'Участник компании'
        verbose_name_plural = 'Участники компании'
        unique_together = ['company', 'user']
        ordering = ['-joined_at']

    def __str__(self):
        return f'{self.user.get_full_name()} - {self.company.name} ({self.get_role_display()})'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        # Источник правды для изоляции данных — User.company, а членство обязано ему
        # соответствовать: попал в компанию — значит в ней и работаешь. Иначе человек
        # числился бы участником, но не видел ни одного документа компании.
        # super_admin (владелец сервиса) не привязывается к арендатору.
        #
        # Привязываем только тех, у кого компании ещё нет. Безусловная перезапись
        # была способом угона аккаунта: администратор чужой компании добавлял
        # сотрудника к себе, тот вылетал из своей компании вместе с доступом к
        # её данным. Перевод между арендаторами — отдельная операция владельца
        # сервиса, а не побочный эффект членства.
        if self.user.role != 'super_admin' and self.user.company_id is None:
            self.user.company_id = self.company_id
            self.user.save(update_fields=['company'])
