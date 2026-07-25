from django.conf import settings
from django.db import models, transaction
from django.db.models import Sum


class Cashbox(models.Model):
    """Cashbox or bank account."""
    TYPE_CHOICES = [
        ('cash', 'Наличные'),
        ('bank', 'Банк'),
    ]

    name = models.CharField('Название', max_length=255)
    type = models.CharField('Тип', max_length=20, choices=TYPE_CHOICES, default='cash')
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='cashboxes',
        verbose_name='Компания'
    )
    currency = models.CharField('Валюта', max_length=10, default='KGS')
    balance = models.DecimalField('Баланс', max_digits=12, decimal_places=2, default=0)
    is_active = models.BooleanField('Активен', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_cashboxes',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Касса'
        verbose_name_plural = 'Кассы'
        ordering = ['name']

    def __str__(self):
        return self.name

    def recalculate_balance(self):
        total_in = self.transactions.filter(direction='in').aggregate(total=Sum('amount'))['total'] or 0
        total_out = self.transactions.filter(direction='out').aggregate(total=Sum('amount'))['total'] or 0
        self.balance = total_in - total_out
        self.save(update_fields=['balance'])
        return self.balance


class CashShift(models.Model):
    """Кассовая смена (POS Shift)."""

    STATUS_CHOICES = [
        ('open', 'Открыта'),
        ('closed', 'Закрыта'),
    ]

    cashbox = models.ForeignKey(
        Cashbox,
        on_delete=models.PROTECT,
        related_name='shifts',
        verbose_name='Касса'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='cash_shifts',
        verbose_name='Компания'
    )
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='cash_shifts',
        verbose_name='Кассир'
    )
    status = models.CharField('Статус', max_length=10, choices=STATUS_CHOICES, default='open')

    # Деньги при открытии
    opening_amount = models.DecimalField(
        'Начальная сумма (разменный фонд)', max_digits=12, decimal_places=2, default=0
    )
    opening_note = models.TextField('Заметка при открытии', blank=True)

    # Деньги при закрытии
    closing_amount_expected = models.DecimalField(
        'Ожидаемая сумма в ящике', max_digits=12, decimal_places=2, default=0
    )
    closing_amount_actual = models.DecimalField(
        'Фактическая сумма в ящике', max_digits=12, decimal_places=2, null=True, blank=True
    )
    discrepancy = models.DecimalField(
        'Расхождение (actual - expected)', max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_note = models.TextField('Заметка при закрытии', blank=True)

    opened_at = models.DateTimeField('Дата открытия', auto_now_add=True)
    closed_at = models.DateTimeField('Дата закрытия', null=True, blank=True)

    class Meta:
        verbose_name = 'Кассовая смена'
        verbose_name_plural = 'Кассовые смены'
        ordering = ['-opened_at']

    def __str__(self):
        return f'Смена #{self.pk} — {self.cashier.get_full_name()} ({self.cashbox.name})'

    def calculate_expected_closing(self):
        """Рассчитать ожидаемую сумму наличности в ящике на конец смены."""
        # Начальный остаток
        expected = self.opening_amount

        # Наличные продажи в рамках смены
        cash_sales_total = (
            self.payments.filter(method='cash', direction='in')
            .aggregate(total=Sum('amount'))['total'] or 0
        )
        expected += cash_sales_total

        # Внесения (deposit) в этой смене
        deposits = (
            self.cash_operations.filter(operation_type='deposit')
            .aggregate(total=Sum('amount'))['total'] or 0
        )
        expected += deposits

        # Выемки (withdrawal) из этой смены
        withdrawals = (
            self.cash_operations.filter(operation_type='withdrawal')
            .aggregate(total=Sum('amount'))['total'] or 0
        )
        expected -= withdrawals

        self.closing_amount_expected = expected
        self.save(update_fields=['closing_amount_expected'])
        return expected

    def close(self, actual_amount, closing_note='', user=None):
        """Закрыть смену и записать результаты сверки."""
        from django.utils import timezone
        from django.core.exceptions import ValidationError

        if self.status == 'closed':
            raise ValidationError('Смена уже закрыта.')

        self.calculate_expected_closing()
        self.closing_amount_actual = actual_amount
        self.discrepancy = actual_amount - self.closing_amount_expected
        self.closing_note = closing_note
        self.status = 'closed'
        self.closed_at = timezone.now()
        self.save(update_fields=[
            'closing_amount_actual', 'closing_amount_expected',
            'discrepancy', 'closing_note', 'status', 'closed_at',
        ])


class CashOperation(models.Model):
    """Внесение или Выемка (инкассация) наличных в течение смены."""

    OPERATION_TYPE_CHOICES = [
        ('deposit', 'Внесение (разменная монета)'),
        ('withdrawal', 'Выемка / Инкассация'),
    ]

    shift = models.ForeignKey(
        CashShift,
        on_delete=models.PROTECT,
        related_name='cash_operations',
        verbose_name='Кассовая смена'
    )
    cashbox = models.ForeignKey(
        Cashbox,
        on_delete=models.PROTECT,
        related_name='cash_operations',
        verbose_name='Касса'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='cash_operations',
        verbose_name='Компания'
    )
    operation_type = models.CharField(
        'Тип операции', max_length=20, choices=OPERATION_TYPE_CHOICES
    )
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    note = models.TextField('Комментарий', blank=True)
    created_at = models.DateTimeField('Дата операции', auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='cash_operations',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Кассовая операция'
        verbose_name_plural = 'Кассовые операции'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_operation_type_display()} {self.amount} — {self.cashbox.name}'

    def save(self, *args, **kwargs):
        with transaction.atomic():
            super().save(*args, **kwargs)
            # Внесение увеличивает баланс (direction=in), выемка уменьшает (direction=out)
            direction = 'in' if self.operation_type == 'deposit' else 'out'
            FinanceTransaction.objects.update_or_create(
                source_type='cash_operation',
                source_id=self.id,
                defaults={
                    'cashbox': self.cashbox,
                    'company': self.company,
                    'date': self.created_at.date() if self.created_at else __import__('django.utils.timezone', fromlist=['timezone']).timezone.now().date(),
                    'direction': direction,
                    'amount': self.amount,
                    'note': self.note or self.get_operation_type_display(),
                    'created_by': self.created_by,
                }
            )
            self.cashbox.recalculate_balance()

    def delete(self, *args, **kwargs):
        cashbox = self.cashbox
        with transaction.atomic():
            FinanceTransaction.objects.filter(source_type='cash_operation', source_id=self.id).delete()
            super().delete(*args, **kwargs)
            cashbox.recalculate_balance()


class Payment(models.Model):
    """Payment against sale or purchase."""
    DIRECTION_CHOICES = [
        ('in', 'Приход'),
        ('out', 'Расход'),
    ]
    METHOD_CHOICES = [
        ('cash', 'Наличные'),
        ('qr_kaspi', 'QR Kaspi'),
        ('qr_mbank', 'QR MBank'),
        ('card_visa', 'Карта Visa/MC'),
        ('elcart', 'Элкарт'),
        ('bank_transfer', 'Банковский перевод'),
        ('card', 'Карта (общий)'),
        ('other', 'Другое'),
    ]

    date = models.DateField('Дата')
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='payments',
        verbose_name='Компания'
    )
    cashbox = models.ForeignKey(
        Cashbox,
        on_delete=models.PROTECT,
        related_name='payments',
        verbose_name='Касса'
    )
    direction = models.CharField('Направление', max_length=10, choices=DIRECTION_CHOICES)
    method = models.CharField('Способ оплаты', max_length=20, choices=METHOD_CHOICES, default='cash')
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    sale = models.ForeignKey(
        'sales.Sale',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='payments',
        verbose_name='Продажа'
    )
    purchase = models.ForeignKey(
        'purchases.Purchase',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='payments',
        verbose_name='Закупка'
    )
    # Привязка к кассовой смене (заполняется при розничной оплате через POS)
    shift = models.ForeignKey(
        CashShift,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payments',
        verbose_name='Кассовая смена'
    )
    note = models.TextField('Примечание', blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_payments',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Платеж'
        verbose_name_plural = 'Платежи'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.get_direction_display()} {self.amount} от {self.date}'

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.sale and self.purchase:
            raise ValidationError('Платеж нельзя одновременно привязывать и к продаже, и к закупке')

        if self.amount <= 0:
            raise ValidationError({'amount': 'Сумма платежа должна быть больше нуля'})

        if self.sale and self.direction != 'in':
            raise ValidationError({'direction': 'Для продажи допустим только приход'})

        if self.purchase and self.direction != 'out':
            raise ValidationError({'direction': 'Для закупки допустим только расход'})

        if not self.sale and not self.purchase and not self.note.strip():
            raise ValidationError({'note': 'Для прочего дохода или расхода укажите комментарий.'})

    def save(self, *args, **kwargs):
        self.full_clean()

        # Компания платежа — компания его кассы
        if not self.company_id and self.cashbox_id:
            self.company_id = self.cashbox.company_id

        old_cashbox = None
        old_sale = None
        old_purchase = None
        if self.pk:
            previous = Payment.objects.select_related('cashbox', 'sale', 'purchase').get(pk=self.pk)
            old_cashbox = previous.cashbox
            old_sale = previous.sale
            old_purchase = previous.purchase

        with transaction.atomic():
            super().save(*args, **kwargs)
            FinanceTransaction.sync_from_payment(self)
            self.cashbox.recalculate_balance()
            if old_cashbox and old_cashbox != self.cashbox:
                old_cashbox.recalculate_balance()
            self._recalculate_document_paid_amount()
            if old_sale and old_sale != self.sale:
                old_sale.recalculate_paid_amount()
            if old_purchase and old_purchase != self.purchase:
                old_purchase.recalculate_paid_amount()
            from counterparties.models import DebtEntry
            DebtEntry.sync_from_payment(self)

    def delete(self, *args, **kwargs):
        cashbox = self.cashbox
        sale = self.sale
        purchase = self.purchase
        payment_id = self.id

        with transaction.atomic():
            super().delete(*args, **kwargs)
            cashbox.recalculate_balance()
            if sale:
                sale.recalculate_paid_amount()
            if purchase:
                purchase.recalculate_paid_amount()
            from counterparties.models import DebtEntry
            DebtEntry.delete_for_source('payment', payment_id)

    def _recalculate_document_paid_amount(self):
        if self.sale:
            self.sale.recalculate_paid_amount()
        if self.purchase:
            self.purchase.recalculate_paid_amount()

    @property
    def payment_scope(self):
        if self.sale_id:
            return 'sale'
        if self.purchase_id:
            return 'purchase'
        return 'manual'


class FinanceTransaction(models.Model):
    """Cashflow movement created from payments."""
    DIRECTION_CHOICES = [
        ('in', 'Приход'),
        ('out', 'Расход'),
    ]

    cashbox = models.ForeignKey(
        Cashbox,
        on_delete=models.CASCADE,
        related_name='transactions',
        verbose_name='Касса'
    )
    payment = models.OneToOneField(
        Payment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='transaction',
        verbose_name='Платеж'
    )
    source_type = models.CharField('Тип источника', max_length=50, blank=True)
    source_id = models.IntegerField('ID источника', null=True, blank=True)
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='finance_transactions',
        verbose_name='Компания'
    )
    date = models.DateField('Дата')
    direction = models.CharField('Направление', max_length=10, choices=DIRECTION_CHOICES)
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    note = models.TextField('Примечание', blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_finance_transactions',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Финансовая операция'
        verbose_name_plural = 'Финансовые операции'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.get_direction_display()} {self.amount} ({self.cashbox.name})'

    @classmethod
    def sync_from_payment(cls, payment):
        defaults = {
            'cashbox': payment.cashbox,
            'company': payment.company,
            'date': payment.date,
            'source_type': 'payment',
            'source_id': payment.id,
            'direction': payment.direction,
            'amount': payment.amount,
            'note': payment.note,
            'created_by': payment.created_by,
        }
        cls.objects.update_or_create(payment=payment, defaults=defaults)

    @classmethod
    def sync_from_salary(cls, salary):
        defaults = {
            'cashbox': salary.cashbox,
            'company': salary.company,
            'date': salary.date,
            'direction': 'out',
            'amount': salary.amount,
            'note': salary.note or f'Зарплата: {salary.employee.get_full_name()}',
            'created_by': salary.created_by,
        }
        cls.objects.update_or_create(
            source_type='employee_salary',
            source_id=salary.id,
            defaults=defaults
        )

    @classmethod
    def sync_from_sale_expense(cls, expense):
        defaults = {
            'cashbox': expense.cashbox,
            'company': expense.company,
            'date': expense.date,
            'direction': 'out',
            'amount': expense.amount,
            'note': expense.note or f'Расход по продаже {expense.sale.number}',
            'created_by': expense.created_by,
        }
        cls.objects.update_or_create(
            source_type='sale_expense',
            source_id=expense.id,
            defaults=defaults
        )


class EmployeeSalary(models.Model):
    """Salary accrual/payment for an employee."""
    STATUS_CHOICES = [
        ('pending', 'Начислена'),
        ('paid', 'Оплачена'),
        ('cancelled', 'Отменена'),
    ]

    date = models.DateField('Дата')
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='employee_salaries',
        verbose_name='Компания'
    )
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='salaries',
        verbose_name='Сотрудник'
    )
    cashbox = models.ForeignKey(
        Cashbox,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='salary_payments',
        verbose_name='Касса'
    )
    period_start = models.DateField('Начало периода', null=True, blank=True)
    period_end = models.DateField('Конец периода', null=True, blank=True)
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='pending')
    note = models.TextField('Примечание', blank=True)
    paid_at = models.DateTimeField('Дата оплаты', null=True, blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_salaries',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Зарплата сотрудника'
        verbose_name_plural = 'Зарплаты сотрудников'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.employee.get_full_name()} - {self.amount}'

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.amount <= 0:
            raise ValidationError({'amount': 'Сумма зарплаты должна быть больше нуля.'})

        if self.status == 'paid' and not self.cashbox:
            raise ValidationError({'cashbox': 'Для оплаченной зарплаты нужно выбрать кассу.'})

    def save(self, *args, **kwargs):
        self.full_clean()

        if not self.company_id and self.cashbox_id:
            self.company_id = self.cashbox.company_id

        old_cashbox = None
        if self.pk:
            previous = EmployeeSalary.objects.select_related('cashbox').get(pk=self.pk)
            old_cashbox = previous.cashbox

        from django.utils import timezone

        with transaction.atomic():
            if self.status == 'paid' and not self.paid_at:
                self.paid_at = timezone.now()
            if self.status != 'paid':
                self.paid_at = None

            super().save(*args, **kwargs)

            if self.status == 'paid':
                FinanceTransaction.sync_from_salary(self)
                self.cashbox.recalculate_balance()
                if old_cashbox and old_cashbox != self.cashbox:
                    old_cashbox.recalculate_balance()
            else:
                transaction_qs = FinanceTransaction.objects.filter(
                    source_type='employee_salary',
                    source_id=self.id
                )
                cashboxes = [item.cashbox for item in transaction_qs.select_related('cashbox')]
                transaction_qs.delete()
                for cashbox in cashboxes:
                    cashbox.recalculate_balance()

    def delete(self, *args, **kwargs):
        cashbox = self.cashbox
        with transaction.atomic():
            FinanceTransaction.objects.filter(source_type='employee_salary', source_id=self.id).delete()
            super().delete(*args, **kwargs)
            if cashbox:
                cashbox.recalculate_balance()
