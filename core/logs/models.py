from django.db import models
from django.conf import settings


class SystemErrorLog(models.Model):
    """Модель записи системных ошибок и сбоев для поддержки клиентов SuperAdmin."""

    LEVEL_CHOICES = [
        ('warning', 'Предупреждение'),
        ('error', 'Ошибка'),
        ('critical', 'Критическая ошибка'),
    ]

    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='error_logs',
        verbose_name='Компания'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='error_logs',
        verbose_name='Пользователь'
    )
    level = models.CharField('Уровень', max_length=20, choices=LEVEL_CHOICES, default='error')
    endpoint = models.CharField('Эндпоинт/URL', max_length=255, blank=True)
    method = models.CharField('HTTP Метод', max_length=10, blank=True)
    message = models.TextField('Сообщение об ошибке')
    traceback = models.TextField('Стек-трейс', blank=True)
    request_payload = models.TextField('Данные запроса', blank=True)
    user_agent = models.CharField('User-Agent', max_length=500, blank=True)
    ip_address = models.CharField('IP-адрес', max_length=50, blank=True)

    is_resolved = models.BooleanField('Решено', default=False)
    resolution_note = models.TextField('Заметка о решении', blank=True)
    resolved_at = models.DateTimeField('Дата решения', null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resolved_error_logs',
        verbose_name='Кто разрешил'
    )

    created_at = models.DateTimeField('Дата возникновения', auto_now_add=True)

    class Meta:
        verbose_name = 'Системный лог ошибки'
        verbose_name_plural = 'Системные логи ошибок'
        ordering = ['-created_at']

    def __str__(self):
        comp = self.company.name if self.company else 'Система'
        return f'[{self.level.upper()}] {comp} - {self.endpoint} ({self.created_at.strftime("%Y-%m-%d %H:%M")})'
